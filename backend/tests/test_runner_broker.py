from types import SimpleNamespace

import pytest
from sqlalchemy import select, text

from backend.app import db, runner
from backend.app.db import PaperNotification, PaperTrade, RunnerPosition
from backend.app.futures_symbols import symbol_scope
from backend.app.paper import sync_paper_quote
from backend.app.runner_broker import ExnessDemoBroker, MexcPaperBroker
from backend.tests.test_paper import Market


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
        assert "channel_exit" in message and "Thủ công" not in message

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
                broker_order_id="pending:k-eurusd-1",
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
                {"deal": {"deal_id": "d1", "position_id": "26731139", "type": "open", "commission": {"amount": "-0.07"}, "swap": {"amount": "0"}}},
                {"deal": {"deal_id": "d2", "position_id": "26731139", "type": "close", "profit": {"amount": "12.50"}, "commission": {"amount": "-0.07"}, "swap": {"amount": "-0.20"}}},
            ])
        return iter([])

    broker = ExnessDemoBroker(_exness_client(positions=[]), lambda *_: None, history)
    found = broker.find_order("k-eurusd-1")
    assert found is not None
    assert found["broker_order_id"] == "26731139"
    assert found["closed"] is True
    assert found["net_pnl"] == pytest.approx(12.16)

    with db.Session() as s:
        pos = s.get(RunnerPosition, "rp-ex-1")
        assert pos.broker_order_id == "26731139"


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


def test_runner_recover_calls_notify_runner_close_on_exness_closed_deal(monkeypatch):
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
                broker_order_id="pending:k-recover-1",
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
                {"deal": {"deal_id": "d1", "position_id": "26731139", "type": "open", "commission": {"amount": "-0.07"}, "swap": {"amount": "0"}}},
                {"deal": {"deal_id": "d2", "position_id": "26731139", "type": "close", "profit": {"amount": "10.00"}, "commission": {"amount": "-0.07"}, "swap": {"amount": "0"}}},
            ])
        return iter([])

    broker = ExnessDemoBroker(_exness_client(positions=[]), lambda *_: None, history)
    runner.recover("30000149831", broker, now=1796901000)

    with db.Session() as s:
        pos = s.get(RunnerPosition, "rp-recover-ex")
        assert pos.status == "closed"
        assert pos.broker_order_id == "26731139"
        assert pos.net_pnl == pytest.approx(9.86)
        notif = s.get(PaperNotification, "runner:rp-recover-ex:close")
        assert notif is not None
        assert "EURUSD" in notif.message
        assert "ĐÓNG LỆNH" in notif.message
    notifications.deliver(now=2000000000)
    assert len(sent) == 1 and "EURUSD" in sent[0] and "[DEMO · EXNESS]" in sent[0]
