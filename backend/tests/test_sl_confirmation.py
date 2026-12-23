import socket
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text

from backend.app import db, notifications, paper, runner
from backend.app.db import ExnessDeal, PaperNotification, RunnerEvaluation, RunnerPosition
from backend.app.exness import ExnessError
from backend.app.futures_symbols import symbol_scope
from backend.app.runner_broker import ExnessDemoBroker, MexcPaperBroker
from backend.tests.test_paper import Market

NOW = 1796925000


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("network forbidden")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "create_connection", deny)


def _assert_valid_telegram_html(msg: str):
    ET.fromstring(f"<root>{msg}</root>")


def _position(venue="exness", account="acc-ex", symbol="XAUUSD", side="long", stop=90.0, plan=None,
              broker_order_id="p1", order_id="sl-test", entry=100.0, size=2.0):
    with db.Session.begin() as session:
        session.add(
            RunnerPosition(
                id="sl-test",
                venue=venue,
                account=account,
                symbol=symbol,
                strategy="donchian_ts_momentum",
                side=side,
                status="open",
                size=size,
                entry=entry,
                stop=stop,
                risk=10.0,
                notional=1000.0,
                stop_on_broker=True,
                order_id=order_id,
                broker_order_id=broker_order_id,
                opened_at=NOW - 3600,
                execution_plan=plan or {"current_stop": stop},
            )
        )
    with db.engine.connect() as conn:
        return dict(conn.execute(select(runner.POS).where(runner.POS.c.id == "sl-test")).mappings().one())


def _state():
    with db.Session() as session:
        pos = session.get(RunnerPosition, "sl-test")
        msgs = [n.message for n in session.scalars(select(PaperNotification).order_by(PaperNotification.id)).all()]
        for m in msgs:
            _assert_valid_telegram_html(m)
        return pos.stop, dict(pos.execution_plan or {}), msgs


class ExnessTransport:
    def __init__(self, stops, *, point_digits=2, symbol="XAUUSD", side="long", history_items=None):
        self.stops = dict(stops)
        self.point_digits = point_digits
        self.symbol = symbol
        self.direction = "buy" if side == "long" else "sell"
        self.patches = []
        self.history_items = list(history_items or [])
        self.api = SimpleNamespace(account_id="acc-ex", get=lambda path: {
            "operation_id": path.split("/")[-1], "status": "confirmed",
        })
        self.fail_on_pids: set[str] = set()
        self.stale_on_pids: set[str] = set()
        self.missing_positions: set[str] = set()
        self.wrong_symbol_pids: set[str] = set()

    def prepare(self, symbol, require_flat=False):
        return {
            "instrument": symbol,
            "volume_step": "0.01",
            "volume_min": "0.01",
            "volume_max": "50.0",
            "contract_size": "100",
            "point_digits": self.point_digits,
        }

    def snapshot(self):
        positions = []
        orders = []
        for pid, stop in self.stops.items():
            if pid in self.missing_positions:
                continue
            positions.append({
                "position_id": pid,
                "instrument": "EURUSD" if pid in self.wrong_symbol_pids else self.symbol,
                "direction": self.direction,
            })
            if stop is not None:
                orders.append({
                    "position_id": pid,
                    "order_type": "sltp",
                    "stop_loss_price": stop,
                    "order_id": f"ord-{pid}",
                })
        return {"positions": positions, "orders": orders}

    def mutate(self, method, key, **kwargs):
        if method == "PATCH":
            kwargs["on_submit"]({"key": key})
        self.patches.append((method, key, kwargs))
        if method == "PATCH":
            order_id = str(kwargs["order_id"])
            pid = order_id.removeprefix("ord-")
            if pid in self.fail_on_pids:
                raise ExnessError("simulated leg patch error")
            if pid not in self.stale_on_pids:
                self.stops[pid] = float(kwargs["body"]["stop_loss_price"])
            return {"status": "accepted", "operation_id": str(len(self.patches))}
        return {"ok": True}


def _exness(stops, *, point_digits=2, symbol="XAUUSD", side="long", history_items=None, tp1_pid=None):
    transport = ExnessTransport(stops, point_digits=point_digits, symbol=symbol, side=side, history_items=history_items)

    def _history(api, kind, start, end):
        key = kind.rstrip("s")
        for item in transport.history_items:
            if key in item:
                yield item

    broker = ExnessDemoBroker(transport, lambda *_: {"bid": 100.0, "ask": 100.1, "time": NOW}, _history)
    if tp1_pid is not None:
        broker.find_order = lambda key: {"broker_order_id": "p1", "tp1_broker_order_id": tp1_pid}
    return broker, transport


def test_exness_confirmed_update_records_and_notifies():
    pos = _position()
    broker, transport = _exness({"p1": 90.0})
    assert runner._apply_trailing_stop(pos, 95.0, broker, now=NOW)
    stop, plan, messages = _state()
    assert stop == 95.0 and plan["current_stop"] == 95.0
    assert len(transport.patches) == 1
    assert len(messages) == 1 and "DỜI SL" in messages[0] and "95" in messages[0]


@pytest.mark.parametrize("case", ["missing_sltp", "not_open", "pending_id", "mutate_error", "stale_snapshot"])
def test_exness_single_leg_unconfirmed_preserves_state_and_does_not_notify(case):
    if case == "pending_id":
        pos = _position(broker_order_id="pending:sl-test")
        broker, _ = _exness({"p1": 90.0})
    else:
        pos = _position()
        broker, transport = _exness({"p1": None if case == "missing_sltp" else 90.0})
        if case == "not_open":
            broker.find_order = lambda key: None
        elif case == "mutate_error":
            transport.fail_on_pids.add("p1")
        elif case == "stale_snapshot":
            transport.stale_on_pids.add("p1")

    assert not runner._apply_trailing_stop(pos, 95.0, broker, now=NOW)
    stop, plan, messages = _state()
    assert stop == 90.0 and plan["current_stop"] == 90.0
    assert messages == []
    with db.engine.connect() as conn:
        current = conn.execute(select(runner.POS).where(runner.POS.c.id == "sl-test")).mappings().one()
        assert not runner._is_be_locked(current)


def test_exness_delayed_202_snapshot_confirms_and_notifies_on_next_tick():
    pos = _position()
    broker, transport = _exness({"p1": 90.0})
    transport.stale_on_pids.add("p1")

    # Tick 1: PATCH returns 202, but snapshot is stale -> stop stays 90, pending_stop=95, no notification
    assert not runner._apply_trailing_stop(pos, 95.0, broker, now=NOW)
    stop, plan, messages = _state()
    assert stop == 90.0 and plan["pending_stop"] == 95.0 and messages == []

    # Tick 2: broker snapshot now reflects 95 -> confirms with 0 new PATCHes, clears pending_stop, notifies once!
    transport.stale_on_pids.clear()
    transport.stops["p1"] = 95.0
    patches_before = len(transport.patches)
    with db.engine.connect() as conn:
        pos_latest = dict(conn.execute(select(runner.POS).where(runner.POS.c.id == "sl-test")).mappings().one())
    assert runner._apply_trailing_stop(pos_latest, 95.0, broker, now=NOW + 5)
    stop, plan, messages = _state()
    assert len(transport.patches) == patches_before
    assert stop == 95.0 and "pending_stop" not in plan
    assert len(messages) == 1 and "DỜI SL" in messages[0] and "95" in messages[0]


@pytest.mark.parametrize("side,old_stop,actual,requested", [
    ("long", 90.0, 95.0, 95.0),
    ("long", 90.0, 96.0, 95.0),
    ("short", 110.0, 105.0, 105.0),
    ("short", 110.0, 104.0, 105.0),
])
def test_exness_already_protected_syncs_silently_without_notification(side, old_stop, actual, requested):
    pos = _position(side=side, stop=old_stop)
    broker, transport = _exness({"p1": actual}, side=side)
    assert runner._apply_trailing_stop(pos, requested, broker, now=NOW)
    stop, plan, messages = _state()
    assert stop == actual and plan["current_stop"] == actual
    assert transport.patches == []
    assert messages == []


@pytest.mark.parametrize("side,old,requested,expected", [
    ("long", 90.0, 95.004, 95.00),
    ("short", 110.0, 104.996, 105.00),
    ("long", 90.0, 95.006, 95.01),
    ("short", 110.0, 104.994, 104.99),
])
def test_exness_off_tick_confirmed_stop_and_process_close_refresh(side, old, requested, expected):
    pos = _position(side=side, stop=old)
    broker, transport = _exness({"p1": old}, side=side)
    assert runner._apply_trailing_stop(pos, requested, broker, now=NOW)
    stop, plan, messages = _state()
    assert float(transport.patches[0][2]["body"]["stop_loss_price"]) == expected
    assert stop == expected and plan["current_stop"] == expected
    assert len(messages) == 1 and "DỜI SL" in messages[0]


def test_exness_submit_stores_quantized_stop_in_db_and_open_notification():
    with db.Session.begin() as s:
        s.add(
            RunnerEvaluation(
                id="ev-quant-1",
                venue="exness",
                account="acc-ex",
                symbol="EURUSD",
                strategy="donchian_ts_momentum",
                strategy_version="1.0.0",
                timeframe=14400,
                candle_close=NOW - 10,
                idempotency_key="k-quant-1",
                status="claimed",
                phase="claimed",
                lease_until=NOW + 60,
            )
        )
        s.add(
            RunnerPosition(
                id="sl-test",
                venue="exness",
                account="acc-ex",
                symbol="EURUSD",
                strategy="donchian_ts_momentum",
                side="short",
                status="pending",
                size=9000.0,
                entry=1.07942,
                stop=1.084544285714286,
                risk=46.12,
                notional=9714.78,
                order_id="k-quant-1",
                execution_plan={"strategy": "donchian_ts_momentum", "current_stop": 1.084544285714286},
            )
        )

    class Client:
        api = SimpleNamespace(account_id="acc-ex")
        is_live = False

        def prepare(self, symbol, require_flat=False):
            return {
                "instrument": symbol,
                "volume_step": "0.01",
                "volume_min": "0.01",
                "volume_max": "50.0",
                "contract_size": "100000",
                "point_digits": 5,
            }

        submitted = False

        def snapshot(self):
            return {"positions": [{"position_id": "267999", "instrument": "EURUSD", "direction": "sell",
                                   "volume": "0.09", "create_time": datetime.fromtimestamp(NOW, timezone.utc).isoformat()}] if self.submitted else [],
                    "orders": [{"position_id": "267999", "order_id": "42", "order_type": "sltp",
                                "stop_loss_price": "1.08454"}] if self.submitted else []}

        def mutate(self, method, key, body=None, **kwargs):
            kwargs["on_submit"]({})
            self.submitted = True
            return {"position_id": "267999"}

    broker = ExnessDemoBroker(Client(), lambda *_: {"bid": 1.07942, "ask": 1.07950, "time": NOW}, lambda *_: iter([]))
    ev = {"id": "ev-quant-1", "position_id": "sl-test", "candle_close": NOW - 10, "timeframe": 14400}
    res = runner._submit(ev, broker, NOW)
    assert res["status"] == "opened"
    stop, plan, messages = _state()
    assert stop == 1.08454 and plan["current_stop"] == 1.08454
    assert len(messages) == 1 and "1.08454" in messages[0] and "1.084544" not in messages[0]


@pytest.mark.parametrize("side,old,target", [("long", 90.0, 95.004), ("short", 110.0, 104.996)])
def test_split_both_legs_confirmed(side, old, target):
    pos = _position(side=side, stop=old, plan={"current_stop": old, "split_legs": True})
    broker, transport = _exness({"p1": old, "p2": old}, side=side, tp1_pid="p2")
    assert runner._apply_trailing_stop(pos, target, broker, now=NOW)
    assert len(transport.patches) == 2 and _state()[0] == round(target, 2)
    assert len(_state()[2]) == 1 and "DỜI SL" in _state()[2][0]


@pytest.mark.parametrize("source", ["cache", "history_single_close", "history_multi_close"])
@pytest.mark.parametrize("side,old,target", [("long", 90.0, 101.0), ("short", 110.0, 99.0)])
def test_split_tp1_leg_confirmed_closed_allows_main_leg_sl_update(source, side, old, target):
    pos = _position(
        side=side,
        stop=old,
        plan={"current_stop": old, "split_legs": True, "tp1_broker_order_id": "p2"},
    )
    deal_dir = "buy" if side == "long" else "sell"
    close_dir = "sell" if side == "long" else "buy"
    if source == "cache":
        with db.Session.begin() as s:
            s.add(ExnessDeal(
                account="acc-ex", deal_id="d-open-p2", position_id="p2", event_time=NOW - 1000,
                snapshot={"deal_id": "d-open-p2", "position_id": "p2", "instrument": "XAUUSD",
                          "type": "open", "direction": deal_dir, "volume": "0.02"},
            ))
            s.add(ExnessDeal(
                account="acc-ex", deal_id="d-close-p2", position_id="p2", event_time=NOW - 100,
                snapshot={"deal_id": "d-close-p2", "position_id": "p2", "instrument": "XAUUSD",
                          "type": "close", "direction": close_dir, "volume": "0.02"},
            ))
        history_items = []
    elif source == "history_single_close":
        history_items = [
            {"deal": {"deal_id": "d-open-p2", "position_id": "p2", "instrument": "XAUUSD",
                      "type": "open", "direction": deal_dir, "volume": "0.02"}},
            {"deal": {"deal_id": "d-close-p2", "position_id": "p2", "instrument": "XAUUSD",
                      "type": "close", "direction": close_dir, "volume": "0.02"}},
        ]
    else:
        history_items = [
            {"deal": {"deal_id": "d-open-p2", "position_id": "p2", "instrument": "XAUUSD",
                      "type": "open", "direction": deal_dir, "volume": "0.02"}},
            {"deal": {"deal_id": "d-close-1", "position_id": "p2", "instrument": "XAUUSD",
                      "type": "close", "direction": close_dir, "volume": "0.01"}},
            {"deal": {"deal_id": "d-close-2", "position_id": "p2", "instrument": "XAUUSD",
                      "type": "close", "direction": close_dir, "volume": "0.01"}},
        ]

    # Only p1 is in snapshot (p2 closed at TP1)
    broker, transport = _exness({"p1": old}, side=side, history_items=history_items)
    assert runner._apply_trailing_stop(pos, target, broker, now=NOW)
    stop, plan, messages = _state()
    assert stop == target and plan["current_stop"] == target
    assert len(transport.patches) == 1
    assert len(messages) == 1 and "DỜI SL" in messages[0] and str(int(target)) in messages[0]
    with db.engine.connect() as conn:
        current = conn.execute(select(runner.POS).where(runner.POS.c.id == "sl-test")).mappings().one()
        assert runner._is_be_locked(current)


def test_split_tp1_broker_order_id_persisted_when_order_history_unavailable():
    pos = _position(
        side="long",
        stop=90.0,
        plan={"current_stop": 90.0, "split_legs": True},
    )
    history_items = [
        {"order": {"order_id": "o2", "position_id": "p2", "comment": "sl-test:tp1", "state": "filled"}},
    ]
    broker, transport = _exness({"p1": 90.0, "p2": 90.0}, history_items=history_items)
    found = broker.find_order("sl-test")
    assert found["tp1_broker_order_id"] == "p2"
    assert _state()[1]["tp1_broker_order_id"] == "p2"

    # Now order history returns empty and p2 is closed without deal proof -> MUST NOT confirm!
    transport.history_items.clear()
    transport.missing_positions.add("p2")
    with db.engine.connect() as conn:
        pos = dict(conn.execute(select(runner.POS).where(runner.POS.c.id == "sl-test")).mappings().one())
    assert not runner._apply_trailing_stop(pos, 101.0, broker, now=NOW)
    stop, _, messages = _state()
    assert stop == 90.0
    assert len(messages) == 1 and "DỜI SL MỘT PHẦN" in messages[0]


@pytest.mark.parametrize("bad_case", [
    "partial_close",
    "duplicate_deal_id",
    "missing_open_deal",
    "missing_deal_id",
    "wrong_instrument",
    "wrong_account",
    "wrong_direction",
    "history_error",
])
def test_split_tp1_absent_fails_closed_on_unproven_closure(bad_case):
    pos = _position(
        side="long",
        stop=90.0,
        plan={"current_stop": 90.0, "split_legs": True, "tp1_broker_order_id": "p2"},
    )
    deals = [
        {"deal": {"deal_id": "d-open", "position_id": "p2", "instrument": "XAUUSD",
                  "type": "open", "direction": "buy", "volume": "0.02"}},
    ]
    if bad_case == "partial_close":
        deals.append({"deal": {"deal_id": "d-c1", "position_id": "p2", "instrument": "XAUUSD",
                               "type": "close", "direction": "sell", "volume": "0.01"}})
    elif bad_case == "duplicate_deal_id":
        deals.extend([
            {"deal": {"deal_id": "d-dup", "position_id": "p2", "instrument": "XAUUSD",
                      "type": "close", "direction": "sell", "volume": "0.01"}},
            {"deal": {"deal_id": "d-dup", "position_id": "p2", "instrument": "XAUUSD",
                      "type": "close", "direction": "sell", "volume": "0.01"}},
        ])
    elif bad_case == "missing_open_deal":
        deals = [{"deal": {"deal_id": "d-c1", "position_id": "p2", "instrument": "XAUUSD",
                           "type": "close", "direction": "sell", "volume": "0.02"}}]
    elif bad_case == "missing_deal_id":
        deals.append({"deal": {"position_id": "p2", "instrument": "XAUUSD",
                               "type": "close", "direction": "sell", "volume": "0.02"}})
    elif bad_case == "wrong_instrument":
        deals.append({"deal": {"deal_id": "d-c1", "position_id": "p2", "instrument": "EURUSD",
                               "type": "close", "direction": "sell", "volume": "0.02"}})
    elif bad_case == "wrong_account":
        deals.append({"deal": {"deal_id": "d-c1", "position_id": "p2", "account_id": "other-acc",
                               "instrument": "XAUUSD", "type": "close", "direction": "sell", "volume": "0.02"}})
    elif bad_case == "wrong_direction":
        deals[0]["deal"]["direction"] = "sell"
        deals.append({"deal": {"deal_id": "d-c1", "position_id": "p2", "instrument": "XAUUSD",
                               "type": "close", "direction": "sell", "volume": "0.02"}})

    broker, _ = _exness({"p1": 90.0}, history_items=deals)
    if bad_case == "history_error":
        def broken_history(*args):
            raise ExnessError("Broker history pagination incomplete; no new orders")
        broker.history = broken_history

    assert not runner._apply_trailing_stop(pos, 101.0, broker, now=NOW)
    stop, plan, messages = _state()
    assert stop == 90.0 and plan["current_stop"] == 90.0
    assert len(messages) == 1 and "MỘT PHẦN" in messages[0] and "p1" in messages[0]
    with db.engine.connect() as conn:
        current = conn.execute(select(runner.POS).where(runner.POS.c.id == "sl-test")).mappings().one()
        assert not runner._is_be_locked(current)


@pytest.mark.parametrize("missing", ["position", "sltp", "stale"])
@pytest.mark.parametrize("side,old,target", [("long", 90.0, 95.004), ("short", 110.0, 104.996)])
def test_split_snapshot_incomplete_or_stale_is_not_confirmed(side, old, target, missing):
    pos = _position(side=side, stop=old, plan={"current_stop": old, "split_legs": True, "tp1_broker_order_id": "p2"})
    broker, transport = _exness({"p1": old, "p2": old if missing != "sltp" else None}, side=side)
    if missing == "position":
        transport.missing_positions.add("p2")
    elif missing == "stale":
        transport.stale_on_pids.add("p2")

    assert not runner._apply_trailing_stop(pos, target, broker, now=NOW)
    stop, plan, messages = _state()
    assert stop == old and plan["current_stop"] == old
    assert len(messages) == 1 and "MỘT PHẦN" in messages[0] and "p1" in messages[0]
    assert "chưa xác nhận SL bảo vệ toàn bộ vị thế" in messages[0]


def test_split_leg2_patch_error_notifies_leg1_and_deduplicates_on_retry():
    pos = _position(side="long", stop=90.0, plan={"current_stop": 90.0, "split_legs": True, "tp1_broker_order_id": "p2"})
    broker, transport = _exness({"p1": 90.0, "p2": 90.0}, side="long")
    transport.fail_on_pids.add("p2")

    assert not runner._apply_trailing_stop(pos, 101.0, broker, now=NOW)
    stop, plan, messages = _state()
    assert stop == 90.0 and plan["current_stop"] == 90.0
    assert len(messages) == 1 and "p1" in messages[0] and "101" in messages[0]
    with db.engine.connect() as conn:
        current = conn.execute(select(runner.POS).where(runner.POS.c.id == "sl-test")).mappings().one()
        assert not runner._is_be_locked(current)

    # Retry tick: p1 is already at 101, p2 still fails -> no duplicate leg alert
    assert not runner._apply_trailing_stop(pos, 101.0, broker, now=NOW + 5)
    assert len(_state()[2]) == 1


def test_split_no_snapshot_confirmation_does_not_notify():
    pos = _position(side="long", stop=90.0, plan={"current_stop": 90.0, "split_legs": True, "tp1_broker_order_id": "p2"})
    broker, transport = _exness({"p1": 90.0, "p2": None})
    transport.stale_on_pids.add("p1")
    assert not runner._apply_trailing_stop(pos, 95.0, broker, now=NOW)
    assert _state()[0] == 90.0 and _state()[2] == []


def test_mexc_runner_stop_loss_notification_shows_strategy_and_r_not_manual():
    with db.Session.begin() as s:
        s.execute(text("DELETE FROM paper_commands"))
        s.execute(text("DELETE FROM paper_trades"))
        s.execute(text("DELETE FROM runner_positions"))
        s.execute(text("DELETE FROM paper_notifications"))
        s.execute(text("UPDATE risk_halt_state SET halted = false, reason = NULL"))

    with symbol_scope("BTC_USDT"):
        paper.sync_paper_quote(Market(100.0))

    broker = MexcPaperBroker(now=NOW)
    res = broker.submit("k-mexc-1", "BTC_USDT", "long", 1.0, 90.0, 120.0)
    with db.Session.begin() as s:
        s.add(
            RunnerPosition(
                id="rp-mexc-1",
                venue="mexc",
                account="mexc_paper",
                symbol="BTC_USDT",
                strategy="donchian_ts_momentum",
                side="long",
                status="open",
                size=1.0,
                entry=float(res["fill_price"]),
                stop=90.0,
                risk=10.0,
                notional=100.0,
                order_id="k-mexc-1",
                broker_order_id=res["broker_order_id"],
                opened_at=NOW,
            )
        )

    # Price drops to 89 -> paper.apply_stops closes trade with stop_loss and queues notify_close
    with symbol_scope("BTC_USDT"), db.Session.begin() as s:
        wallet = paper.lock_wallet(s)
        paper.apply_stops(
            s,
            wallet,
            NOW + 60,
            reconcile=False,
            quote={"bid1": 89.0, "ask1": 89.2, "fairPrice": 89.1, "time": NOW + 60, "received_at": NOW + 60},
        )

    with db.Session() as s:
        notif = s.scalars(select(PaperNotification)).all()
        assert len(notif) == 1
        msg = notif[0].message
        _assert_valid_telegram_html(msg)
        assert "Donchian TS Momentum · [PAPER · MEXC]" in msg
        assert "Thủ công" not in msg
        assert "R" in msg

    # recover() finalizes RunnerPosition without sending a duplicate close notification
    runner.recover("mexc_paper", broker, now=NOW + 120)
    with db.Session() as s:
        assert len(s.scalars(select(PaperNotification)).all()) == 1
        assert s.get(RunnerPosition, "rp-mexc-1").status == "closed"


def test_notify_runner_close_zero_pnl_renders_breakeven_not_loss():
    pos = {
        "id": "rp-zero-1",
        "venue": "exness",
        "account": "acc-ex",
        "symbol": "EURUSD",
        "side": "long",
        "risk": 50.0,
    }
    with db.Session.begin() as s:
        notifications.notify_runner_close(s, pos, 0.0, "broker_exit", NOW)
        s.flush()
        msg = s.get(PaperNotification, "runner:rp-zero-1:close").message
        _assert_valid_telegram_html(msg)
        assert "➖" in msg and "HÒA" in msg
        assert "LỖ" not in msg and "❌" not in msg


def test_trailing_snapshot_exception_recovers_notification(monkeypatch):
    pos = _position()
    broker, transport = _exness({"p1": 90.0})
    original = transport.snapshot
    raised = False
    def snapshot():
        nonlocal raised
        if transport.patches and not raised:
            raised = True
            raise TimeoutError("post-PATCH snapshot")
        return original()
    monkeypatch.setattr(transport, "snapshot", snapshot)
    assert not runner._apply_trailing_stop(pos, 95, broker, now=NOW)
    assert _state()[1]["pending_stop"] == 95
    runner.recover("acc-ex", broker, now=NOW + 5)
    runner.recover("acc-ex", broker, now=NOW + 6)
    assert len(transport.patches) == 1
    assert _state()[0] == 95 and len(_state()[2]) == 1


def test_pending_patch_unknown_recovery_never_resends_same_leg(monkeypatch):
    pos = _position()
    broker, transport = _exness({"p1": 90.0})
    original_snapshot = transport.snapshot
    original_mutate = transport.mutate
    snapshot_failed = False

    def snapshot():
        nonlocal snapshot_failed
        if transport.patches and not snapshot_failed:
            snapshot_failed = True
            raise TimeoutError("snapshot outcome unknown")
        return original_snapshot()

    def mutate(method, key, **kwargs):
        if transport.patches:
            transport.patches.append((method, key, kwargs))
            raise TimeoutError("PATCH outcome unknown")
        transport.stale_on_pids.add("p1")
        return original_mutate(method, key, **kwargs)

    monkeypatch.setattr(transport, "snapshot", snapshot)
    monkeypatch.setattr(transport, "mutate", mutate)
    assert not runner._apply_trailing_stop(pos, 95, broker, now=NOW)
    assert _state()[1]["pending_stop"] == 95
    # New adapter, persisted runner row and unchanged broker state model a restart.
    broker = ExnessDemoBroker(transport, broker.quote_source, broker.history)
    runner.recover("acc-ex", broker, now=NOW + 5)
    runner.recover("acc-ex", broker, now=NOW + 6)
    assert len(transport.patches) == 1
    assert all(patch[2]["order_id"] == "ord-p1" for patch in transport.patches)
    assert _state()[1]["pending_stop"] == 95


def test_trailing_single_tp1_manifest_confirms():
    pos = _position(broker_order_id=None, plan={"current_stop": 90.0, "split_legs": True,
                    "exness_legs": {"tp1": {"pid": "101", "state": "accepted", "at": NOW, "stop": 90.0}}})
    broker, transport = _exness({"101": 90.0})
    assert runner._apply_trailing_stop(pos, 95.0, broker, now=NOW)
    assert transport.stops["101"] == 95.0
    assert _state()[0] == 95.0


def test_concurrent_trailing_can_loosen_broker_stop(monkeypatch):
    from threading import Event, Thread
    pos = _position()
    broker, transport = _exness({"p1": 90.0})
    weak_waiting, release = Event(), Event()
    original = transport.mutate
    def mutate(method, key, **kwargs):
        if method == "PATCH" and float(kwargs["body"]["stop_loss_price"]) == 95.0:
            weak_waiting.set()
            assert release.wait(5)
        return original(method, key, **kwargs)
    monkeypatch.setattr(transport, "mutate", mutate)
    weak = Thread(target=runner._apply_trailing_stop, args=(pos, 95.0, broker), kwargs={"now": NOW})
    weak.start()
    try:
        assert weak_waiting.wait(3)
        runner._apply_trailing_stop(pos, 97.0, broker, now=NOW)
    finally:
        release.set()
        weak.join(5)
    assert transport.stops["p1"] == 97.0


@pytest.mark.parametrize("reply", [
    {"status": "pending", "operation_id": "1"},
    {"status": "confirmed", "operation_id": "2"},
    {"status": "confirmed", "operation_id": "1", "client_request_id": "other"},
    {"status": "confirmed", "operation_id": "1", "operation_type": "close_position"},
    {"status": "failed", "operation_id": "1"},
    {"status": "rejected", "operation_id": "1"},
])
def test_snapshot_alone_never_unlocks_stop(reply):
    pos = _position()
    broker, transport = _exness({"p1": 90.0})
    transport.api.get = lambda path: reply
    assert not runner._apply_trailing_stop(pos, 95, broker, now=NOW)
    assert transport.stops["p1"] == 95
    assert not runner._apply_trailing_stop(pos, 97, broker, now=NOW)
    assert len(transport.patches) == 1
    assert _state()[0] == 90 and not _state()[2]


def test_ack_lost_after_transport_does_not_retry(monkeypatch):
    pos = _position()
    broker, transport = _exness({"p1": 90.0})
    original = transport.mutate

    def lost(*args, **kwargs):
        original(*args, **kwargs)
        raise TimeoutError("lost ACK")

    monkeypatch.setattr(transport, "mutate", lost)
    assert not runner._apply_trailing_stop(pos, 95, broker, now=NOW)
    restarted = ExnessDemoBroker(transport, broker.quote_source, broker.history)
    transport.stops["p1"] = 90
    runner.recover("acc-ex", restarted, now=NOW + 86401)
    assert len(transport.patches) == 1
    assert _state()[1]["exness_stop_intents"]["p1"]["target"] == 95
    assert _state()[0] == 90 and not _state()[2]


def test_definitely_unsent_releases_claim(monkeypatch):
    pos = _position()
    broker, transport = _exness({"p1": 90.0})

    def signing_error(method, key, **kwargs):
        kwargs["on_submit"]({"key": key})
        kwargs["on_not_sent"]()
        raise ValueError("signing failed")

    with monkeypatch.context() as m:
        m.setattr(transport, "mutate", signing_error)
        assert not runner._apply_trailing_stop(pos, 95, broker, now=NOW)
    assert "pending_stop" not in _state()[1]
    assert runner._apply_trailing_stop(pos, 95, broker, now=NOW)
    assert len(transport.patches) == 1


def test_inflight_claim_blocks_second_worker_until_confirmed(monkeypatch):
    from threading import Event, Thread

    pos = _position()
    broker, transport = _exness({"p1": 90.0})
    original = transport.mutate
    claimed, release = Event(), Event()

    def delayed(method, key, **kwargs):
        claim = kwargs["on_submit"]

        def wait_after_claim(submission):
            claim(submission)
            claimed.set()
            assert release.wait(5)

        kwargs["on_submit"] = wait_after_claim
        return original(method, key, **kwargs)

    monkeypatch.setattr(transport, "mutate", delayed)
    worker = Thread(target=runner._apply_trailing_stop, args=(pos, 95, broker), kwargs={"now": NOW})
    worker.start()
    try:
        assert claimed.wait(3)
        assert _state()[1]["pending_stop"] == 95
        assert not runner._apply_trailing_stop(pos, 97, broker, now=NOW)
        assert not transport.patches
    finally:
        release.set()
        worker.join(5)
    assert _state()[0] == 95
    assert runner._apply_trailing_stop(pos, 97, broker, now=NOW + 1)
    assert transport.stops["p1"] == 97 and len(transport.patches) == 2


def test_demo_client_signed_patch_then_status_and_snapshot(monkeypatch):
    import time

    import httpx
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from backend.app.exness_demo_client import ExnessDemoClient

    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "123")
    pos = _position(account="123", broker_order_id="456")
    sent = []
    confirmed = False

    def handle(request):
        assert request.method == "PATCH"
        assert request.url.path == "/v1/trading/accounts/123/orders/789"
        assert request.headers["EXN-SIGN"]
        item = _state()[1]["exness_stop_intents"]["456"]
        assert item["key"] == request.headers["EXN-IDEMPOTENCY-KEY"]
        sent.append(item["key"])
        return httpx.Response(202, json={"operation_id": "999", "status": "accepted",
                                         "client_request_id": sent[0]})

    def get(path):
        if path == "/v1/trading/accounts/123/operations/999":
            return {"operation_id": "999", "status": "confirmed" if confirmed else "pending",
                    "client_request_id": sent[0]}
        assert path == "/v1/trading/accounts/123/snapshot"
        return {"account_state": {}, "positions": [{"position_id": "456", "direction": "buy",
                "instrument": "XAUUSD"}], "orders": [{"order_type": "sltp", "order_id": "789",
                "position_id": "456", "stop_loss_price": "95.00" if sent else "90.00"}]}

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        api = SimpleNamespace(account_id="123", client=http, get=get, api_key="test",
                              account=lambda: {"account_id": "123", "is_demo": True, "settings": {"currency": "USD"}},
                              key=Ed25519PrivateKey.generate(), base_url="https://example.invalid",
                              next_request=0, request_interval=0)
        client = ExnessDemoClient(api, manage_only=True)
        monkeypatch.setattr(client, "prepare", lambda *a, **kw: {"point_digits": 2})
        broker = ExnessDemoBroker(client, lambda _: {"bid": 100, "ask": 100.1,
                                  "time": time.time(), "received_at": time.time()}, None)
        assert not runner._apply_trailing_stop(pos, 95, broker, now=NOW)
        assert len(sent) == 1 and _state()[0] == 90
        confirmed = True
        runner.recover("123", broker, now=NOW + 5)
        assert len(sent) == 1 and _state()[0] == 95
        assert not _state()[1]["exness_stop_intents"]
