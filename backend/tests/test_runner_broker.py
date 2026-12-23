from types import SimpleNamespace

import pytest
from sqlalchemy import select, text

from backend.app import db, runner
from backend.app.db import PaperNotification, PaperTrade, RunnerPosition
from backend.app.futures_symbols import symbol_scope
from backend.app.paper import sync_paper_quote
from backend.app.runner_broker import ExnessDemoBroker, MexcPaperBroker, _net_pnl_from_deals
from backend.tests.test_paper import Market


@pytest.mark.parametrize("index,field,value", [
    (1, "commission", "NaN"), (0, "commission", "NaN"),
    (1, "swap", "Infinity"), (1, "profit", "NaN"),
    (1, "swap", "-Infinity"), (1, "commission", "1e999"),
])
def test_exness_nonfinite_deal_amount(index, field, value):
    deals = [{"type": "open", "commission": "-1"},
             {"type": "close", "profit": "10", "commission": "-2"}]
    deals[index][field] = {"amount": value}
    assert _net_pnl_from_deals(deals) is None


def test_exness_missing_and_finite_fees():
    deals = [{"type": "open", "commission": "-1"},
             {"type": "close", "profit": "10", "commission": "-2"}]
    assert _net_pnl_from_deals(deals) == 7.0
    deals[1]["swap"] = {"amount": "0"}
    assert _net_pnl_from_deals(deals) == 7.0
    deals[1]["swap"] = None
    assert _net_pnl_from_deals(deals) == 7.0


def test_mexc_paper_broker_idempotent_submit_find_close():
    with db.Session.begin() as s:
        s.execute(text("DELETE FROM paper_commands"))
        s.execute(text("DELETE FROM paper_trades"))
        s.execute(text("UPDATE risk_halt_state SET halted = false, reason = NULL"))
    with symbol_scope("BTC_USDT"):
        sync_paper_quote(Market(100))
    b = MexcPaperBroker()
    assert b.find_order("k1") is None
    r = b.submit("k1", "BTC_USDT", "long", 1.0, 90, 120)
    assert r["status"] == "accepted" and r["stop_attached"]
    assert b.submit("k1", "BTC_USDT", "long", 1.0, 90, 120)["broker_order_id"] == r["broker_order_id"]  # replay
    with db.Session() as s:
        assert len(s.execute(select(PaperTrade)).all()) == 1
    assert b.find_order("k1")["broker_order_id"] == r["broker_order_id"] and "closed" not in b.find_order("k1")
    out = b.close("k1:close", "BTC_USDT", "long", 1.0)
    assert out["source"] == "mexc_paper" and out["net_pnl"] is not None
    with db.Session() as s:
        trade = s.get(PaperTrade, int(r["broker_order_id"]))
        assert r["open_fee"] == trade.entry_fee
        assert (out["exit_price"], out["close_fee"], out["funding"]) == (trade.exit, trade.exit_fee, trade.funding_cost)
    assert b.close("k1:close", "BTC_USDT", "long", 1.0)["net_pnl"] == out["net_pnl"]  # idempotent
    assert b.find_order("k1")["closed"] is True


def test_mexc_close_notifications_and_recovery(monkeypatch):
    from backend.app import notifications, paper

    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "mock")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "mock")
    monkeypatch.setattr(notifications, "send_alert", lambda msg: sent.append(msg) or True)
    with symbol_scope("BTC_USDT"):
        sync_paper_quote(Market(100))
    broker = MexcPaperBroker()

    def opened(key):
        result = broker.submit(key, "BTC_USDT", "short", 1.0, 110, 80)
        with db.Session.begin() as s:
            s.add(RunnerPosition(id=key, venue="mexc", account="paper", symbol="BTC_USDT",
                strategy="donchian_ts_momentum", side="short", status="open", size=1,
                entry=100, stop=110, risk=10, notional=100, order_id=key,
                broker_order_id=result["broker_order_id"], opened_at=1700000000))
        return result["broker_order_id"]

    first = opened("close-first")
    runner.close_position("close-first", "channel_exit", broker, 1700000100)
    second = opened("close-second")
    original_close = broker.close
    def lost_response(*args):
        original_close(*args)
        raise TimeoutError()
    monkeypatch.setattr(broker, "close", lost_response)
    assert runner.close_position("close-second", "channel_exit", broker, 1700000200)["status"] == "closing"
    monkeypatch.setattr(broker, "close", original_close)
    runner.recover("paper", broker, now=1700000300)
    notifications.deliver(now=2000000000)
    assert len(sent) == 2
    print("FIXTURE_MEXC_MESSAGE_BEGIN\n" + sent[0] + "\nFIXTURE_MEXC_MESSAGE_END")
    for message, trade_id in zip(sent, (first, second)):
        assert f"#{trade_id}" in message and "[PAPER · MEXC]" in message
        assert "Thoát kênh" in message and "Thủ công" not in message

    third = opened("close-manual")
    with symbol_scope("BTC_USDT"), db.Session.begin() as s:
        trade = s.get(PaperTrade, int(third))
        paper.close_position(s, paper.lock_wallet(s), trade, "manual", 1700000400, price=100)
    runner.recover("paper", broker, now=1700000500)
    notifications.deliver(now=2000000000)
    assert len(sent) == 3 and f"#{third}" in sent[-1] and "Đóng thủ công" in sent[-1]


def _exness_client(positions=None, mutate_resp=None):
    class Client:
        api = SimpleNamespace(account_id="30000149831")

        def prepare(self, symbol, require_flat=False):
            return {
                "instrument": symbol,
                "volume_step": "0.01",
                "volume_min": "0.01",
                "volume_max": "50.0",
                "contract_size": "100000",
                "point_digits": 5,
            }

        def snapshot(self):
            return {"positions": list(positions or []), "orders": []}

        def mutate(self, method, key, body=None, position_id=None, order_id=None, quote_source=None, build=None):
            return mutate_resp if mutate_resp is not None else {"position_id": "26731139"}

    return Client()


def test_exness_demo_broker_submit_stores_real_position_id():
    broker = ExnessDemoBroker(_exness_client(mutate_resp={"position_id": "26731139"}), lambda *_: None, lambda *_: iter([]))
    res = broker.submit("order-key-eurusd", "EURUSD", "long", 1000.0, 1.0800, 1.1000)
    assert res["status"] == "accepted"
    assert res["broker_order_id"] == "26731139"


def test_exness_leg_keys_comments_and_split_submit(monkeypatch):
    import re

    key = "a" * 64
    names = ("main", "tp1", "tp2", "tp3")
    keys = [ExnessDemoBroker._leg_key(key, name) for name in names]
    comments = [ExnessDemoBroker._leg_comment(key, name) for name in names]
    assert keys[0] == key and len(set(keys)) == len(names)
    assert all(re.fullmatch(r"[0-9a-f]{32}", value) for value in keys[1:])
    assert keys == [ExnessDemoBroker._leg_key(key, name) for name in names]
    assert len(set(comments)) == len(names) and all(len(value) <= 32 for value in comments)
    assert comments[1] == f"{key[:28]}:tp1"

    broker = ExnessDemoBroker(_exness_client(), None, None)
    sent = []
    monkeypatch.setattr(broker, "_submit_leg", lambda name, post_key, body, *args: sent.append((name, post_key, body["comment"])) or "101")
    broker.submit_dynamic(key, "EURUSD", "long", 4000, 1.08, 1.12, 1.13, split=True)
    assert sent == [("tp1", keys[1], comments[1]), ("main", key, comments[0])]


def test_exness_find_order_recognizes_each_leg_comment():
    key = "b" * 64
    names = ("main", "tp1", "tp2", "tp3")
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="comment-legs", venue="exness", account="30000149831",
                    symbol="EURUSD", strategy="x", side="long", status="open", size=4000,
                    entry=1.08, stop=1.07, risk=10, notional=1080, order_id=key,
                    execution_plan={"exness_legs": {name: {"state": "accepted"} for name in names}}))
    positions = [{"position_id": str(101 + index), "instrument": "EURUSD", "direction": "buy",
                  "comment": ExnessDemoBroker._leg_comment(key, name)} for index, name in enumerate(names)]
    broker = ExnessDemoBroker(_exness_client(positions), None, None)
    assert broker.find_order(key)["leg_ids"] == {name: str(101 + index) for index, name in enumerate(names)}


def test_exness_pending_alert_survives_recovery_and_snapshot_errors():
    with db.Session.begin() as session:
        session.add(RunnerPosition(
            id="pending-alert", venue="exness", account="30000149831", symbol="EURUSD",
            strategy="test", side="long", status="pending", size=1000, entry=1.1, stop=1.0,
            risk=100, notional=1100, order_id="pending-alert-order",
            execution_plan={"exness_legs": {"main": {"state": "accepted", "at": 1000.0, "pid": None}}},
        ))

    class Broker:
        def find_order(self, key):
            raise RuntimeError("snapshot unavailable")

    runner.recover("30000149831", Broker(), now=1299)
    with db.Session() as session:
        assert session.get(PaperNotification, "runner:pending-alert:pending-alert") is None
    runner.recover("30000149831", Broker(), now=1300)
    runner.recover("30000149831", Broker(), now=1400)
    with db.Session() as session:
        alerts = session.scalars(select(PaperNotification).where(PaperNotification.id == "runner:pending-alert:pending-alert")).all()
        assert len(alerts) == 1
        assert "chưa xác nhận được vị thế" in alerts[0].message
        assert session.get(RunnerPosition, "pending-alert").status == "pending"


def test_exness_demo_broker_find_order_matches_position_id_when_comment_is_none():
    with db.Session.begin() as s:
        s.execute(text("DELETE FROM runner_positions"))
        s.add(
            RunnerPosition(
                id="rp-ex-1",
                venue="exness",
                account="30000149831",
                symbol="EURUSD",
                strategy="donchian_ts_momentum",
                side="long",
                status="open",
                size=1000.0,
                entry=1.0850,
                stop=1.0800,
                risk=5.0,
                notional=1085.0,
                order_id="k-eurusd-1",
                broker_order_id="26731139",
                opened_at=1796900000,
            )
        )

    def history(api, kind, start, end):
        if kind == "orders":
            return iter([
                {
                    "order": {
                        "order_id": "9001",
                        "position_id": "26731139",
                        "instrument": "EURUSD",
                        "direction": "buy",
                        "state": "filled",
                        "comment": None,
                        "create_time": "2026-12-10T10:53:30+00:00",
                    },
                    "event_time": 1796900010,
                }
            ])
        if kind == "deals":
            return iter([
                {"deal": {"deal_id": "d1", "position_id": "26731139", "type": "open", "instrument": "EURUSD", "direction": "buy", "volume": "0.01", "commission": {"amount": "-0.07"}, "swap": {"amount": "0"}}},
                {"event_time": 1796900030, "deal": {"deal_id": "d2", "position_id": "26731139", "type": "close", "instrument": "EURUSD", "volume": "0.01", "price": "1.09", "profit": {"amount": "12.50"}, "commission": {"amount": "-0.07"}, "swap": {"amount": "-0.20"}}},
            ])
        return iter([])

    broker = ExnessDemoBroker(_exness_client(positions=[]), lambda *_: None, history)
    found = broker.find_order("k-eurusd-1")
    assert found is not None
    assert found["broker_order_id"] == "26731139"
    assert found["closed"] is True
    assert found["net_pnl"] == pytest.approx(12.16)
    assert found["broker_closed_at"] == 1796900030
    assert (found["exit_price"], found["close_fee"], found["swap"]) == (1.09, -0.07, -0.20)

    with db.Session() as s:
        pos = s.get(RunnerPosition, "rp-ex-1")
        assert pos.broker_order_id == "26731139"

def test_exness_broker_close_time_requires_every_leg(monkeypatch):
    with db.Session.begin() as session:
        session.execute(text("DELETE FROM runner_positions"))
        session.add(RunnerPosition(id="horizon-split", venue="exness", account="30000149831",
                    symbol="EURUSD", strategy="donchian_ts_momentum", side="long", status="open",
                    size=1000, entry=1.08, stop=1.07, risk=10, notional=1080, order_id="horizon-key",
                    opened_at=1796900000, execution_plan={"exness_legs": {
                        "main": {"pid": "101", "state": "accepted"},
                        "tp1": {"pid": "102", "state": "accepted"}}}))
    broker = ExnessDemoBroker(_exness_client(), lambda *_: None, lambda *_: iter([]))
    monkeypatch.setattr(broker, "_is_leg_confirmed_closed", lambda *args, **kwargs: True)
    def deals(pid, start, end):
        return [{"deal_id": pid + "-open", "position_id": pid, "type": "open", "instrument": "EURUSD",
                 "direction": "buy", "volume": "0.01"},
                {"deal_id": pid + "-close", "position_id": pid, "type": "close", "instrument": "EURUSD",
                 "volume": "0.01", "price": "1.08" if pid == "101" else "1.09",
                 "commission": "-1", "swap": "0", "event_time": 1796900030 if pid == "101" else 1796900040}]
    monkeypatch.setattr(broker, "_position_deals", deals)
    assert broker.find_order("horizon-key")["broker_closed_at"] == 1796900040
    assert "exit_price" not in broker.find_order("horizon-key")
    assert broker.find_order("horizon-key")["close_fee"] == -2
    monkeypatch.setattr(broker, "_position_deals", lambda pid, start, end: deals(pid, start, end) if pid == "101" else [])
    assert "broker_closed_at" not in broker.find_order("horizon-key")


@pytest.mark.parametrize("commission,expected", [("NaN", None), ("-1", 18.0)])
def test_exness_split_leg_pnl_and_close(monkeypatch, commission, expected):
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="split-pnl", venue="exness", account="30000149831",
                    symbol="EURUSD", strategy="x", side="long", status="open", size=1000,
                    entry=1.08, stop=1.07, risk=10, notional=1080, order_id="split-pnl-key",
                    opened_at=1796900000, execution_plan={"exness_legs": {
                        "main": {"pid": "101", "state": "accepted"},
                        "tp1": {"pid": "102", "state": "accepted"}}}))
    broker = ExnessDemoBroker(_exness_client(), lambda *_: None, lambda *_: iter([]))
    monkeypatch.setattr(broker, "_is_leg_confirmed_closed", lambda *args, **kwargs: True)
    monkeypatch.setattr(broker, "_position_deals", lambda pid, start, end: [
        {"type": "close", "profit": "10", "commission": commission if pid == "101" else "-1"}])
    assert broker.find_order("split-pnl-key")["net_pnl"] == expected
    assert broker.close("split-pnl-key:close", "EURUSD", "long", 1000)["net_pnl"] == expected


def test_exness_demo_broker_find_order_does_not_adopt_uncommented_when_pending():
    with db.Session.begin() as s:
        s.execute(text("DELETE FROM runner_positions"))
        s.add(
            RunnerPosition(
                id="rp-ex-pending",
                venue="exness",
                account="30000149831",
                symbol="EURUSD",
                strategy="donchian_ts_momentum",
                side="long",
                status="pending",
                size=1000.0,
                entry=1.0850,
                stop=1.0800,
                risk=5.0,
                notional=1085.0,
                order_id="k-pending-1",
                broker_order_id=None,
                opened_at=None,
            )
        )

    def history(api, kind, start, end):
        if kind == "orders":
            return iter([
                {"order": {"order_id": "9001", "position_id": "26731139", "instrument": "EURUSD", "direction": "buy", "state": "filled", "comment": None}}
            ])
        return iter([])

    broker = ExnessDemoBroker(_exness_client(positions=[]), lambda *_: None, history)
    assert broker.find_order("k-pending-1") is None


@pytest.mark.parametrize("commission,expected", [("-0.07", 9.86), ("NaN", None)])
def test_runner_recover_calls_notify_runner_close_on_exness_closed_deal(monkeypatch, commission, expected):
    from backend.app import notifications
    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "mock")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "mock")
    monkeypatch.setattr(notifications, "send_alert", lambda msg: sent.append(msg) or True)
    with db.Session.begin() as s:
        s.execute(text("DELETE FROM runner_positions"))
        s.execute(text("DELETE FROM paper_notifications"))
        s.add(
            RunnerPosition(
                id="rp-recover-ex",
                venue="exness",
                account="30000149831",
                symbol="EURUSD",
                strategy="donchian_ts_momentum",
                side="long",
                status="open",
                size=1000.0,
                entry=1.0850,
                stop=1.0800,
                risk=5.0,
                notional=1085.0,
                order_id="k-recover-1",
                broker_order_id="26731139",
                opened_at=1796900000,
            )
        )

    def history(api, kind, start, end):
        if kind == "orders":
            return iter([
                {
                    "order": {
                        "order_id": "9002",
                        "position_id": "26731139",
                        "instrument": "EURUSD",
                        "direction": "buy",
                        "state": "filled",
                        "comment": None,
                    },
                    "event_time": 1796900015,
                }
            ])
        if kind == "deals":
            return iter([
                {"deal": {"deal_id": "d1", "position_id": "26731139", "type": "open", "instrument": "EURUSD", "direction": "buy", "volume": "0.01", "commission": {"amount": "-0.07"}, "swap": {"amount": "0"}}},
                {"deal": {"deal_id": "d2", "position_id": "26731139", "type": "close", "instrument": "EURUSD", "volume": "0.01", "price": "1.09", "profit": {"amount": "10.00"}, "commission": {"amount": commission}, "swap": {"amount": "0"}}},
            ])
        return iter([])

    broker = ExnessDemoBroker(_exness_client(positions=[]), lambda *_: None, history)
    runner.recover("30000149831", broker, now=1796901000)

    with db.Session() as s:
        pos = s.get(RunnerPosition, "rp-recover-ex")
        assert pos.status == "closed"
        assert pos.broker_order_id == "26731139"
        assert pos.net_pnl == (pytest.approx(expected) if expected is not None else None)
        notif = s.get(PaperNotification, "runner:rp-recover-ex:close")
        assert notif is not None
        assert "EURUSD" in notif.message
        assert "ĐÓNG LỆNH" in notif.message
        assert "1.085 → 1.09" in notif.message
        assert "Swap: <code>+0.00 USD</code>" in notif.message
        assert ("Phí đóng:" in notif.message) == (commission != "NaN")
    notifications.deliver(now=2000000000)
    assert len(sent) == 1 and "EURUSD" in sent[0] and "[DEMO · EXNESS]" in sent[0]


def test_exness_closed_missing_swap_finalizes_unchanged():
    with db.Session.begin() as session:
        session.add(db.EvaluationTrace(id="trace-missing-swap", as_of=1796900000, market="exness",
            mode="demo", symbol="EURUSD", strategy="donchian_ts_momentum", snapshot={},
            order_id="missing-swap-order"))
        session.add(RunnerPosition(id="missing-swap", venue="exness", account="30000149831",
            symbol="EURUSD", strategy="donchian_ts_momentum", side="long", status="open",
            size=1000, entry=1.085, stop=1.08, risk=5, notional=1085,
            order_id="missing-swap-order", broker_order_id="26731139", opened_at=1796900000,
            trace_id="trace-missing-swap"))

    def history(api, kind, start, end):
        if kind == "orders":
            return iter([{"order": {"order_id": "9002", "position_id": "26731139",
                "instrument": "EURUSD", "direction": "buy", "state": "filled", "comment": None},
                "event_time": 1796900015}])
        if kind == "deals":
            return iter([{"deal": {"deal_id": "d1", "position_id": "26731139", "type": "open",
                "instrument": "EURUSD", "direction": "buy", "volume": "0.01", "commission": "-1"}},
                {"deal": {"deal_id": "d2", "position_id": "26731139", "type": "close",
                "instrument": "EURUSD", "volume": "0.01", "profit": "10", "commission": "-2", "swap": "0"}}])
        return iter([])

    broker = ExnessDemoBroker(_exness_client(positions=[]), lambda *_: None, history)
    assert broker.find_order("missing-swap-order")["net_pnl"] == 7.0
    runner.recover("30000149831", broker, now=1796901000)
    with db.Session() as session:
        position = session.get(RunnerPosition, "missing-swap")
        assert position.status == "closed"
        assert position.net_pnl == 7.0
        assert session.get(db.EvaluationTrace, "trace-missing-swap").label["r_multiple"] == 7 / 5
        assert "+7.00" in session.get(PaperNotification, "runner:missing-swap:close").message


def test_exness_split_stop_after_first_intent_keeps_leg_managed(monkeypatch):
    import threading

    at = 1800000000
    with db.Session.begin() as s:
        s.add(RunnerPosition(id="split-intent", venue="exness", account="30000149831", symbol="EURUSD",
              strategy="ema_pullback", side="long", status="pending", size=4000, entry=1.1, stop=1.08,
              risk=80, notional=4400, order_id="split-intent",
              execution_plan={"partial_enabled": True, "tp1": 1.12, "tp2": 1.13, "entry_environment": "forex_demo"}))
    client = _exness_client()
    sent = []
    stop_committed = threading.Event()

    def mutate(method, key, body=None, **kwargs):
        kwargs["on_submit"]({})
        sent.append(key)
        def stop():
            with db.Session.begin() as s:
                s.execute(text("UPDATE runtime_controls SET enabled = false WHERE environment = 'forex_demo'"))
            stop_committed.set()
        t = threading.Thread(target=stop)
        t.start()
        t.join(3)
        return {"position_id": "101"}

    monkeypatch.setattr(client, "mutate", mutate)
    monkeypatch.setattr(client, "snapshot", lambda: {
        "positions": [{"position_id": "101", "instrument": "EURUSD", "direction": "buy", "volume": "0.02",
                       "create_time": "2027-01-15T08:00:00Z"}] if sent else [],
        "orders": [{"order_id": "201", "position_id": "101", "order_type": "sltp",
                    "stop_loss_price": "1.08", "take_profit_price": "1.12"}] if sent else [],
    })
    broker = ExnessDemoBroker(client, None, lambda *_: iter(()))
    event = {"id": None, "position_id": "split-intent", "candle_close": at - 10, "timeframe": 14400}
    runner._submit(event, broker, at)
    assert stop_committed.is_set()
    assert sent == [broker._leg_key("split-intent", "tp1")]
    runner.recover("30000149831", broker, at + 5)
    assert sent == [broker._leg_key("split-intent", "tp1")]
    with db.Session() as s:
        pos = s.get(RunnerPosition, "split-intent")
        assert pos.status == "open" and pos.stop_on_broker
        assert pos.execution_plan["exness_legs"]["tp1"]["pid"] == "101"


def test_exness_legacy_close_awaits_each_deal_and_never_duplicates_delete(monkeypatch):
    at = 1800000000
    with db.Session.begin() as s:
        s.add(RunnerPosition(id="legacy-split", venue="exness", account="30000149831", symbol="EURUSD",
              strategy="ema_pullback", side="long", status="open", size=4000, entry=1.1, stop=1.08,
              risk=80, notional=4400, order_id="legacy-split", broker_order_id="101", opened_at=at,
              execution_plan={"split_legs": True, "tp1_broker_order_id": "102"}))
    client = _exness_client()
    opened, sent, deals = {"101", "102"}, [], []
    def mutate(method, key, body=None, **kwargs):
        kwargs["on_submit"]({})
        sent.append(kwargs["position_id"])
    monkeypatch.setattr(client, "mutate", mutate)
    monkeypatch.setattr(client, "snapshot", lambda: {"positions": [{"position_id": p} for p in opened], "orders": []})
    broker = ExnessDemoBroker(client, None, lambda _a, kind, *_: iter(deals if kind == "deals" else ()))
    assert runner.close_position("legacy-split", "stop", broker, at)["status"] == "closing"
    for pid in ("101", "102"):
        opened.remove(pid)
        runner.recover("30000149831", broker, at + 1)
        with db.Session() as s:
            assert s.get(RunnerPosition, "legacy-split").status == "closing"
        for kind in ("open", "close"):
            deals.append({"deal": dict(deal_id=f"{pid}-{kind}", position_id=pid, type=kind, instrument="EURUSD",
                                       volume="0.02", direction="buy", profit="1")})
    runner.recover("30000149831", broker, at + 2)
    with db.Session() as s:
        assert s.get(RunnerPosition, "legacy-split").status == "closed"
    assert sorted(sent) == ["101", "102"]


def test_mexc_fractional_tp1_replays_command():
    with symbol_scope("BTC_USDT"):
        sync_paper_quote(Market(100))
        from backend.app.db import PaperWallet
        with db.Session.begin() as s:
            wallet = s.get(PaperWallet, 1)
            wallet.contract = {**wallet.contract, "contractSize": 1, "volUnit": 0.1, "minVol": 0.1}
        broker = MexcPaperBroker()
        broker.submit("fractional", "BTC_USDT", "long", 0.5, 90, 120)
        result = broker.partial_close("fractional", "BTC_USDT", "long")
        assert result["closed_size"] == pytest.approx(0.2)
        assert result["remaining_size"] == pytest.approx(0.3)
        assert broker.find_partial("fractional") == result
        assert broker.partial_close("fractional", "BTC_USDT", "long") == result


@pytest.mark.parametrize("attaches", [True, False])
def test_initial_exness_sl_grace_survives_restart(monkeypatch, attaches):
    at = 1800000000
    with db.Session.begin() as s:
        s.add(RunnerPosition(id="initial-sl", venue="exness", account="30000149831", symbol="EURUSD",
                             strategy="ema_pullback", side="long", status="pending", size=1000,
                             entry=1.1, stop=1.08, risk=20, notional=1100, order_id="initial-sl"))
    client = _exness_client()
    calls = []
    orders = []
    def mutate(method, key, body=None, **kwargs):
        kwargs["on_submit"]({})
        calls.append(method)
        return {"position_id": "101"}
    monkeypatch.setattr(client, "mutate", mutate)
    monkeypatch.setattr(client, "snapshot", lambda: {
        "positions": [{"position_id": "101", "instrument": "EURUSD", "direction": "buy", "volume": "0.01",
                       "create_time": "2027-01-15T08:00:00Z"}] if calls else [], "orders": orders,
    })
    broker = ExnessDemoBroker(client, None, lambda *_: iter(()))
    ev = {"id": None, "position_id": "initial-sl", "candle_close": at - 10, "timeframe": 14400}
    assert runner._submit(ev, broker, at)["status"] == "retry"
    runner.recover("30000149831", broker, at + 29)
    assert calls == ["POST"]
    if attaches:
        orders.append(dict(order_id="201", order_type="sltp", position_id="101", stop_loss_price="1.08"))
    restarted = ExnessDemoBroker(client, None, lambda *_: iter(()))
    runner.recover("30000149831", restarted, at + 30)
    with db.Session() as s:
        pos = s.get(RunnerPosition, "initial-sl")
        assert pos.stop_on_broker is attaches
        assert pos.status == ("open" if attaches else "pending")
    assert calls == ["POST"]


def test_close_known_not_sent_can_retry_unknown_never_retries(monkeypatch, caplog):
    at = 1800000000
    with db.Session.begin() as s:
        s.add(RunnerPosition(id="close-proof", venue="exness", account="30000149831", symbol="EURUSD",
              strategy="ema_pullback", side="long", status="open", size=1000, entry=1.1, stop=1.08,
              risk=20, notional=1100, order_id="close-proof", broker_order_id="101", opened_at=at))
    client = _exness_client(positions=[{"position_id": "101"}])
    attempts = []
    def mutate(method, key, body=None, **kw):
        kw["on_submit"]({"submitted_at": at + len(attempts)})
        attempts.append(key)
        if len(attempts) == 1:
            kw["on_not_sent"]()
            raise RuntimeError("known not sent")
        raise TimeoutError("unknown")
    monkeypatch.setattr(client, "mutate", mutate)
    broker = ExnessDemoBroker(client, None, lambda *_: iter(()))
    runner.close_position("close-proof", "stop", broker, at)
    runner.recover("30000149831", broker, at + 1)
    runner.recover("30000149831", ExnessDemoBroker(client, None, lambda *_: iter(())), at + 2)
    assert len(attempts) == 2
    assert "runner_close_reconcile_required position_id=close-proof" in caplog.text
    assert "broker close outcome unknown" in caplog.text
    with db.Session() as s:
        pos = s.get(RunnerPosition, "close-proof")
        assert pos.status == "closing"
        assert pos.execution_plan["close_requested_ids"] == ["101"]
        assert pos.execution_plan["close_attempts"]["101"] == {"submitted_at": at + 1, "outcome": "unknown", "status_code": None}


def test_exness_close_keys_cover_all_legs_and_continue_after_failure(monkeypatch):
    import re

    broker = ExnessDemoBroker(_exness_client(), None, lambda *_: iter(()))
    found = {"leg_ids": {"main": "101", "tp1": "102", "tp2": "103"},
             "open_ids": ["101", "102", "103"], "closed": False}
    lookups, calls = [], []
    monkeypatch.setattr(broker, "find_order", lambda key: lookups.append(key) or found)
    def mutate(method, key, **kwargs):
        calls.append((kwargs["position_id"], key))
        if kwargs["position_id"] == "102":
            raise TimeoutError()
    monkeypatch.setattr(broker.client, "mutate", mutate)
    for _ in range(2):
        assert broker.close("a" * 64 + ":close", "EURUSD", "long", 1000)["closed"] is False
    assert lookups == ["a" * 64] * 4
    assert calls[:3] == calls[3:]
    assert [pid for pid, _ in calls[:3]] == ["101", "102", "103"]
    assert len({key for _, key in calls[:3]}) == 3
    assert all(re.fullmatch(r"[0-9a-f]{32}", key) for _, key in calls)


def test_exness_close_reconciles_two_successful_legs(monkeypatch):
    broker = ExnessDemoBroker(_exness_client(), None, lambda *_: iter(()))
    remaining = {"101", "102"}
    monkeypatch.setattr(broker, "find_order", lambda key: {
        "leg_ids": {"main": "101", "tp1": "102"}, "open_ids": set(remaining), "closed": not remaining})
    monkeypatch.setattr(broker.client, "mutate", lambda method, key, **kwargs: remaining.remove(kwargs["position_id"]))
    assert broker.close("order:close", "EURUSD", "long", 1000)["closed"] is True
    assert not remaining


@pytest.mark.parametrize("status,code", [(400, 3001), (500, None), (202, None), (None, None)])
def test_exness_close_error_recorded_without_retry_after_restart(monkeypatch, status, code):
    from backend.app.exness import ExnessError

    at = 1800000000
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="close-error", venue="exness", account="30000149831", symbol="EURUSD",
            strategy="ema_pullback", side="long", status="open", size=1000, entry=1.1, stop=1.08,
            risk=20, notional=1100, order_id="close-error", broker_order_id="101", opened_at=at))
    client = _exness_client(positions=[{"position_id": "101"}])
    calls = []
    def mutate(method, key, **kwargs):
        kwargs["on_submit"]({"submitted_at": at})
        calls.append(key)
        raise ExnessError("redacted", status_code=status, broker_code=code)
    monkeypatch.setattr(client, "mutate", mutate)
    runner.close_position("close-error", "stop", ExnessDemoBroker(client, None, lambda *_: iter(())), at)
    runner.recover("30000149831", ExnessDemoBroker(client, None, lambda *_: iter(())), at + 1)
    assert len(calls) == 1
    with db.Session() as session:
        position = session.get(RunnerPosition, "close-error")
        attempt = position.execution_plan["close_attempts"]["101"]
        assert position.status == "closing"
        assert attempt == {"submitted_at": at, "outcome": "unknown", "status_code": status,
                           **({"broker_code": code} if code is not None else {})}
