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


