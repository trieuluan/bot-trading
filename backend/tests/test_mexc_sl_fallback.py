import socket

import pytest
from sqlalchemy import select

from backend.app import db, runner
from backend.app.db import PaperNotification, RunnerPosition
from backend.app.runner_broker import MexcPaperBroker

NOW = 1700000000


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("network forbidden")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "create_connection", deny)


def position(venue="mexc", side="long", stop=90, plan=None):
    with db.Session.begin() as session:
        session.add(RunnerPosition(
            id="sl-test", venue=venue, account="sl-test", symbol="BTC_USDT",
            strategy="fixture", side=side, status="open", size=10, entry=100,
            stop=stop, risk=10, notional=1000, order_id="sl-test",
            execution_plan=plan or {"current_stop": stop},
        ))
    with db.engine.connect() as conn:
        return dict(conn.execute(select(runner.POS).where(runner.POS.c.id == "sl-test")).mappings().one())


def state():
    with db.Session() as session:
        pos = session.get(RunnerPosition, "sl-test")
        return pos.stop, dict(pos.execution_plan), [n.message for n in session.scalars(select(PaperNotification)).all()]


@pytest.mark.parametrize("response", [{"updated": False}, {"updated": True}, None])
def test_mexc_requires_confirmed_stop(response):
    pos = position()
    class Broker:
        def update_stop(self, *args):
            return response
    assert not runner._apply_trailing_stop(pos, 95, Broker(), now=NOW)
    assert state()[0] == 90 and state()[2] == []


def test_exness_unconfirmed_updated_false_does_not_record_or_notify():
    pos = position("exness")
    class Broker:
        def update_stop(self, *args):
            return {"updated": False}
    assert not runner._apply_trailing_stop(pos, 95, Broker(), now=NOW)
    assert state()[0] == 90 and state()[2] == []


def test_mexc_not_found_does_not_record_or_notify():
    pos = position()
    broker = MexcPaperBroker()
    assert broker.update_stop("sl-test", "BTC_USDT", "long", 95) == {"updated": False, "reason": "not_found"}
    assert not runner._apply_trailing_stop(pos, 95, broker, now=NOW)
    stop, plan, messages = state()
    assert stop == 90 and plan["current_stop"] == 90
    assert messages == []


def test_tp1_partial_stop_exception_keeps_partial_notification_without_sl_claim():
    position(stop=98, plan={"current_stop": 98, "partial_enabled": True, "partial_fraction": 0.5,
                            "tp1": 103, "risk_dist": 2, "tp1_done": False})

    class Broker:
        def partial_close(self, *args):
            return {"status": "partial_closed", "remaining_size": 5, "realized_net": 15, "exit_price": 103}

        def update_stop(self, *args):
            raise RuntimeError("stop rejected")

    result = runner.advance_execution(account="sl-test", symbol="BTC_USDT", sub_candles=[],
                                      quote={"bid": 103.1, "ask": 103.1}, quote_at=NOW,
                                      broker=Broker(), now=NOW)
    assert result[0]["status"] == "partial_closed"
    stop, plan, messages = state()
    with db.Session() as session:
        assert session.get(RunnerPosition, "sl-test").size == 5
    assert stop == 98 and plan["tp1_done"] is True
    assert len(messages) == 1 and "TP1" in messages[0]
    assert "Dời SL bảo vệ về" not in messages[0]


@pytest.mark.parametrize("response", [
    {"updated": False, "reason": "crosses_market", "stop": 90},
    {"updated": False, "reason": "not_found"},
    RuntimeError("offline"),
])
def test_stop_rejection_preserves_local_state(response):
    pos = position()
    class Broker:
        def update_stop(self, *args):
            if isinstance(response, Exception):
                raise response
            return response
    assert not runner._apply_trailing_stop(pos, 95, Broker(), now=NOW)
    stop, plan, messages = state()
    assert stop == 90 and plan["current_stop"] == 90 and messages == []


def test_tp1_success_reports_partial_and_confirmed_stop():
    position(stop=98, plan={"current_stop": 98, "partial_enabled": True, "partial_fraction": 0.5,
                            "tp1": 103, "risk_dist": 2, "tp1_done": False})
    class Broker:
        def partial_close(self, *args):
            return {"status": "partial_closed", "remaining_size": 5, "realized_net": 15, "exit_price": 103}
        def update_stop(self, *args):
            return {"updated": True, "stop": args[-1]}
    runner.advance_execution(account="sl-test", symbol="BTC_USDT", sub_candles=[],
                             quote={"bid": 103.1, "ask": 103.1}, quote_at=NOW, broker=Broker(), now=NOW)
    stop, plan, messages = state()
    assert stop == 100.2 and plan["tp1_done"]
    assert len(messages) == 2
    assert sum("CHỐT TP1" in message for message in messages) == 1
    assert sum("DỜI SL" in message for message in messages) == 1


def test_tp1_partial_stop_retries_be_on_next_tick_when_initial_stop_update_failed():
    position(
        stop=98,
        plan={
            "current_stop": 98,
            "partial_enabled": True,
            "partial_fraction": 0.5,
            "tp1": 103,
            "risk_dist": 2,
            "tp1_done": False,
        },
    )
    attempts = {"count": 0}

    class Broker:
        def partial_close(self, *args):
            return {"status": "partial_closed", "remaining_size": 5, "realized_net": 15, "exit_price": 103}

        def update_stop(self, *args):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("transient stop error")
            return {"updated": True, "stop": args[-1]}

    broker = Broker()
    res1 = runner.advance_execution(
        account="sl-test",
        symbol="BTC_USDT",
        sub_candles=[],
        quote={"bid": 103.1, "ask": 103.1},
        quote_at=NOW,
        broker=broker,
        now=NOW,
    )
    assert res1[0]["status"] == "partial_closed"
    stop, plan, messages = state()
    assert stop == 98 and plan["tp1_done"] is True and plan["tp1_be_stop"] == 100.2
    assert len(messages) == 1 and "CHỐT TP1" in messages[0]

    # Next tick retries tp1_be_stop and confirms SL update
    runner.advance_execution(
        account="sl-test",
        symbol="BTC_USDT",
        sub_candles=[],
        quote={"bid": 103.1, "ask": 103.1},
        quote_at=NOW + 5,
        broker=broker,
        now=NOW + 5,
    )
    stop, plan, messages = state()
    assert attempts["count"] == 2
    assert stop == 100.2 and "tp1_be_stop" not in plan
    assert len(messages) == 2 and sum("DỜI SL" in m for m in messages) == 1




@pytest.mark.parametrize("jump,crash", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("side,direction", [("long", 1), ("short", -1)])
def test_mexc_three_tp_recovery_and_manual_close(monkeypatch, jump, crash, side, direction):
    from backend.app import paper
    from backend.app.db import PaperWallet
    from backend.app.futures_symbols import symbol_scope
    from backend.tests.test_paper import Market

    with symbol_scope("BTC_USDT"):
        paper.sync_paper_quote(Market(100))
        with db.Session.begin() as session:
            wallet = session.get(PaperWallet, 1)
            wallet.contract = {**wallet.contract, "contractSize": 1, "volUnit": 1, "minVol": 1}
            wallet.fee_bps = wallet.slippage_bps = 0
        broker = MexcPaperBroker(now=NOW)
        opened = broker.submit("three", "BTC_USDT", side, 10, 100 - direction * 10, 100 + direction * 20)
    parts = [{"name": "tp1", "price": 100 + direction * 3, "fraction": 0.4, "stop_r": 0.1},
             {"name": "tp2", "price": 100 + direction * 6, "fraction": 0.3, "stop_r": 0.5},
             {"name": "main", "price": 100 + direction * 20, "fraction": 0.3, "stop_r": None}]
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="three", venue="mexc", account="three", symbol="BTC_USDT",
                    strategy="test", side=side, status="open", size=10, entry=opened["fill_price"],
                    stop=opened["fill_price"] - direction * 10, risk=100, notional=1000, order_id="three", broker_order_id=opened["broker_order_id"],
                    execution_plan={"take_profits": parts, "tp1": parts[0]["price"], "tp2": parts[-1]["price"],
                                    "partial_enabled": True, "initial_stop": opened["fill_price"] - direction * 10}))
    stop_calls = []
    update_stop = broker.update_stop
    def record_stop(*args):
        stop_calls.append(args[-1])
        return update_stop(*args)
    monkeypatch.setattr(broker, "update_stop", record_stop)
    def advance(price):
        with symbol_scope("BTC_USDT"):
            paper.sync_paper_quote(Market(price))
        return runner.advance_execution(account="three", symbol="BTC_USDT", sub_candles=[],
                    quote={"bid": price - 0.1, "ask": price + 0.1}, quote_at=NOW,
                    broker=broker, now=NOW)
    if crash:
        original = broker.partial_close
        def lost(*args, **kwargs):
            original(*args, **kwargs)
            raise TimeoutError("lost response")
        monkeypatch.setattr(broker, "partial_close", lost)
        with pytest.raises(TimeoutError):
            advance(100 + direction * 7)
        monkeypatch.setattr(broker, "partial_close", original)
        runner.recover("three", broker, now=NOW)
    elif not jump:
        advance(100 + direction * 4)
    advance(100 + direction * 7)
    advance(100 + direction * 7)
    assert len(stop_calls) == (1 if jump and not crash else 2)
    with db.Session() as session:
        from backend.app.db import PaperCommand
        from backend.app.runner_broker import _cmd_id

        pos = session.get(RunnerPosition, "three")
        assert pos.size == pytest.approx(3)
        assert pos.stop == pytest.approx(opened["fill_price"] + direction * 5)
        assert pos.execution_plan["tp1_done"] and pos.execution_plan["tp2_done"]
        realized = sum(session.get(PaperCommand, _cmd_id("three", name)).result["realized_net"]
                       for name in ("tp1", "tp2"))
        assert pos.execution_plan["partial_realized_net"] == pytest.approx(realized)
        assert session.get(PaperNotification, "runner:three:tp1")
        assert session.get(PaperNotification, "runner:three:tp2")
        assert len(session.scalars(select(PaperNotification).where(
            PaperNotification.id.in_(["runner:three:tp1", "runner:three:tp2"]))).all()) == 2
    assert runner.close_position("three", "manual", broker, NOW)["status"] == "closed"


@pytest.mark.parametrize("fractions", [["0.4", "0.3", "0.3"], ["0.5", "0.5"],
                                      ["0.1", "0.2", "0.3", "0.4"], ["1"]])
def test_split_volume_conserves_and_obeys_minimum(fractions):
    from decimal import Decimal

    from backend.app.runner_broker import split_volume

    fractions = [Decimal(value) for value in fractions]
    for units in range(1, 100):
        for step in (Decimal("0.01"), Decimal("0.1"), Decimal("1")):
            for minimum_units in (1, 2, 3):
                if units < minimum_units:
                    continue
                parts = split_volume(step * units, step, step * minimum_units, fractions)
                assert sum(parts) == step * units
                assert all(part == 0 or (part >= step * minimum_units and part % step == 0) for part in parts)
    if len(fractions) == 3:
        assert split_volume("0.02", "0.01", "0.01", fractions) == [Decimal(0), Decimal("0.01"), Decimal("0.01")]


def test_mexc_small_lot_skips_tp1_and_closes_tp2():
    from backend.app import paper
    from backend.app.db import PaperWallet
    from backend.app.futures_symbols import symbol_scope
    from backend.tests.test_paper import Market

    with symbol_scope("BTC_USDT"):
        paper.sync_paper_quote(Market(100))
        with db.Session.begin() as session:
            wallet = session.get(PaperWallet, 1)
            wallet.contract = {**wallet.contract, "contractSize": 1, "volUnit": 1, "minVol": 1}
        broker = MexcPaperBroker()
        broker.submit("small", "BTC_USDT", "long", 2, 90, 120)
        parts = [{"name": "tp1", "fraction": 0.4}, {"name": "tp2", "fraction": 0.3},
                 {"name": "main", "fraction": 0.3}]
        assert broker.partial_close("small", "BTC_USDT", "long", 0.4, name="tp1", parts=parts)["status"] == "skipped"
        result = broker.partial_close("small", "BTC_USDT", "long", 0.3, name="tp2", parts=parts)
        assert result["closed_size"] == 1 and result["remaining_size"] == 1
        assert broker.find_partial("small", "tp2") == result


def test_small_lot_runner_skips_tp1_and_executes_tp2():
    from backend.app import paper
    from backend.app.db import PaperWallet
    from backend.app.futures_symbols import symbol_scope
    from backend.tests.test_paper import Market

    with symbol_scope("BTC_USDT"):
        paper.sync_paper_quote(Market(100))
        with db.Session.begin() as session:
            wallet = session.get(PaperWallet, 1)
            wallet.contract = {**wallet.contract, "contractSize": 1, "volUnit": 1, "minVol": 1}
        broker = MexcPaperBroker(now=NOW)
        opened = broker.submit("small-runner", "BTC_USDT", "long", 2, 90, 120)
    parts = [{"name": "tp1", "price": 103, "fraction": 0.4, "stop_r": 0.1},
             {"name": "tp2", "price": 106, "fraction": 0.3, "stop_r": 0.5},
             {"name": "main", "price": 120, "fraction": 0.3, "stop_r": None}]
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="small-runner", venue="mexc", account="small-runner", symbol="BTC_USDT",
                    strategy="test", side="long", status="open", size=2, entry=opened["fill_price"],
                    stop=90, risk=20, notional=200, order_id="small-runner", broker_order_id=opened["broker_order_id"],
                    execution_plan={"take_profits": parts, "partial_enabled": True, "risk_dist": 10}))
    with symbol_scope("BTC_USDT"):
        paper.sync_paper_quote(Market(107))
    runner.advance_execution(account="small-runner", symbol="BTC_USDT", sub_candles=[],
                             quote={"bid": 106.9, "ask": 107.1}, quote_at=NOW, broker=broker, now=NOW)
    with db.Session() as session:
        pos = session.get(RunnerPosition, "small-runner")
        assert pos.execution_plan["tp1_skipped"] and pos.execution_plan["tp2_done"]
        assert pos.size == pytest.approx(1)
        assert pos.stop == pytest.approx(opened["fill_price"] + 5)


def test_manual_close_immediately_after_tp1_includes_partial_pnl():
    from backend.app import paper
    from backend.app.db import PaperTrade, PaperWallet
    from backend.app.futures_symbols import symbol_scope
    from backend.tests.test_paper import Market

    with symbol_scope("BTC_USDT"):
        paper.sync_paper_quote(Market(100))
        with db.Session.begin() as session:
            wallet = session.get(PaperWallet, 1)
            wallet.contract = {**wallet.contract, "contractSize": 1, "volUnit": 1, "minVol": 1}
            wallet.fee_bps = wallet.slippage_bps = 0
        broker = MexcPaperBroker(now=NOW)
        opened = broker.submit("manual-one", "BTC_USDT", "long", 10, 90, 120)
    parts = [{"name": "tp1", "price": 103, "fraction": 0.4, "stop_r": 0.1},
             {"name": "tp2", "price": 106, "fraction": 0.3, "stop_r": 0.5},
             {"name": "main", "price": 120, "fraction": 0.3, "stop_r": None}]
    with db.Session.begin() as session:
        session.add(RunnerPosition(id="manual-one", venue="mexc", account="manual-one", symbol="BTC_USDT",
                    strategy="test", side="long", status="open", size=10, entry=opened["fill_price"],
                    stop=90, risk=100, notional=1000, order_id="manual-one", broker_order_id=opened["broker_order_id"],
                    execution_plan={"take_profits": parts, "partial_enabled": True, "risk_dist": 10}))
    with symbol_scope("BTC_USDT"):
        paper.sync_paper_quote(Market(104))
    runner.advance_execution(account="manual-one", symbol="BTC_USDT", sub_candles=[],
                             quote={"bid": 103.9, "ask": 104.1}, quote_at=NOW, broker=broker, now=NOW)
    result = runner.close_position("manual-one", "manual", broker, NOW)
    assert result["status"] == "closed"
    with db.Session() as session:
        trade = session.get(PaperTrade, int(opened["broker_order_id"]))
        assert trade.net_pnl == pytest.approx(10 * (103.9 - opened["fill_price"]))
        assert session.get(RunnerPosition, "manual-one").execution_plan["tp1_done"]


def test_tp1_stop_uses_initial_stop_when_risk_missing():
    assert runner._tp1_be_stop({"side": "long", "entry": 100, "stop": 101}, {"initial_stop": 90}) == 101
