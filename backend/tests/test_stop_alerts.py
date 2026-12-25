import socket

import pytest
from sqlalchemy import select

from backend.app import db, runner
from backend.app.db import PaperNotification, RunnerPosition, WorkspaceCandle
from backend.app.runner_stop import StopChanges
from backend.tests.test_sl_confirmation import _position, _state


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("network forbidden")
    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "create_connection", deny)


class Broker:
    def find_order(self, key):
        return {"closed": False, "unprotected": False, "stop_attached": True}

    def update_stop(self, *args):
        return {"confirmed": False}


def candle(t, symbol="XAUUSD", price_type="bid", workspace_id="exness_forex"):
    with db.Session.begin() as session:
        session.add(WorkspaceCandle(workspace_id=workspace_id, symbol=symbol, timeframe="4h",
                                    price_type=price_type, time=t, open=100, high=100, low=100, close=100))


def test_recover_attached_stop_alerts_only_after_real_closed_h4(monkeypatch):
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "acc-ex")
    start = 14400 * 100 + 100
    _position(plan={"pending_stop": 95, "exness_stop_intents": {
        "p1": {"token": "one", "target": 95},
        "p2": {"token": "two", "target": 95, "operation_id": "2"},
    }})
    broker = Broker()
    runner.recover("acc-ex", broker, start)
    assert _state()[1]["exness_stop_seen"]["p1"]["first_seen_at"] == start
    runner.recover("acc-ex", broker, start + 899)
    assert not _state()[2]
    runner.recover("acc-ex", broker, start + 900)
    stop, plan, messages = _state()
    assert stop == 90 and plan["pending_stop"] == 95
    assert set(plan["exness_stop_alerts"]["p1"]) == {"no_opid"}
    assert len(messages) == 1
    # Wall time and candles for another symbol/side do not count.
    t = 14400 * 101
    candle(t, symbol="EURUSD")
    candle(t, price_type="ask")
    runner.recover("acc-ex", broker, t + 14400)
    assert len(_state()[2]) == 1
    candle(t)
    runner.recover("acc-ex", broker, t + 14399)
    assert len(_state()[2]) == 1
    runner.recover("acc-ex", broker, t + 14400)
    runner.recover("acc-ex", broker, t + 14401)
    stop, plan, messages = _state()
    assert stop == 90 and plan["pending_stop"] == 95
    assert set(plan["exness_stop_alerts"]["p1"]) == {"no_opid", "trail_stall"}
    assert set(plan["exness_stop_alerts"]["p2"]) == {"trail_stall"}
    assert len(messages) == 3
    with db.Session() as session:
        assert len(session.scalars(select(PaperNotification)).all()) == 3

def test_live_stop_alert_ignores_demo_candles(monkeypatch):
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", "other")
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", "acc-ex")
    start = 14400 * 100 + 100
    _position(plan={"exness_stop_intents": {"p1": {"token": "one", "target": 95, "operation_id": "2"}}})
    broker = Broker()
    runner.recover("acc-ex", broker, start)
    stamp = 14400 * 101
    candle(stamp)
    runner.recover("acc-ex", broker, stamp + 14400)
    assert not _state()[2]
    candle(stamp, workspace_id="exness_forex_live")
    runner.recover("acc-ex", broker, stamp + 14400)
    assert "trail_stall" in _state()[1]["exness_stop_alerts"]["p1"]


@pytest.mark.parametrize("symbol,pid,order,target", [("AUDUSD", "26722532", "54320378", 0.64682), ("GBPUSD", "26836003", "54560297", 1.28706)])
def test_attached_aud_gbp_seen_once_and_no_opid_alert_once(symbol, pid, order, target):
    _position(symbol=symbol, plan={"exness_stop_intents": {pid: {"token": "secret-token", "order": order, "target": target, "key": "secret-key"}}})
    broker = Broker()
    runner.recover("acc-ex", broker, 1000)
    assert _state()[1]["exness_stop_seen"][pid]["first_seen_at"] == 1000
    runner.recover("acc-ex", broker, 1899)
    assert not _state()[2]
    runner.recover("acc-ex", broker, 1900)
    runner.recover("acc-ex", broker, 2000)
    assert _state()[1]["exness_stop_alerts"][pid]["no_opid"]["at"] == 1900
    assert len(_state()[2]) == 1


def test_claimed_at_triggers_without_seen():
    _position(plan={"exness_stop_intents": {"p1": {"token": "one", "target": 95, "claimed_at": 1000}}})
    runner.recover("acc-ex", Broker(), 1900)
    assert _state()[1]["exness_stop_alerts"]["p1"]["no_opid"]["at"] == 1900


def test_recover_observes_even_when_broker_unavailable():
    _position(plan={"exness_stop_intents": {"p1": {"token": "one", "target": 95}}})
    class Broken:
        def find_order(self, key):
            raise OSError("offline")
    runner.recover("acc-ex", Broken(), 1000)
    runner.recover("acc-ex", Broken(), 1900)
    _, plan, messages = _state()
    assert plan["exness_stop_alerts"]["p1"]["no_opid"]["at"] == 1900
    assert len(messages) == 1
