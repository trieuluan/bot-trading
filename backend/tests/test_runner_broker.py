from sqlalchemy import select, text

from backend.app import db
from backend.app.db import PaperTrade
from backend.app.futures_symbols import symbol_scope
from backend.app.paper import sync_paper_quote
from backend.app.runner_broker import MexcPaperBroker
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
