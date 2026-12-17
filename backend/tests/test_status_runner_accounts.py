"""runner_status counts only heartbeats of the active runner accounts (mexc_paper + active Exness)."""
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.db import RunnerEvaluation, RunnerHeartbeat, RuntimeControl, Session, utcnow
from backend.app.status_api import router

DEMO, LIVE = "30000149831", "28000110257"


def _client():
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _set_env(monkeypatch, mode):
    monkeypatch.setenv("EXNESS_DEMO_API_KEY", "k")
    monkeypatch.setenv("EXNESS_DEMO_PRIVATE_KEY", "p")
    monkeypatch.setenv("EXNESS_DEMO_ACCOUNT_ID", DEMO)
    monkeypatch.setenv("EXNESS_LIVE_API_KEY", "k")
    monkeypatch.setenv("EXNESS_LIVE_PRIVATE_KEY", "p")
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", LIVE)
    with Session.begin() as s:
        demo_open = mode == "demo"
        for env, is_open in (("forex_demo", demo_open), ("forex_live", not demo_open)):
            s.merge(RuntimeControl(environment=env, enabled=is_open, mode="open" if is_open else "manage_only",
                                   changed_by="test", changed_at=utcnow(), reason=None))


def _seed(now):
    rows = [
        ("runner:mexc_paper:BTC_USDT", []),
        ("runner:mexc_paper:ETH_USDT", ["stale_quote"]),
        (f"runner:{DEMO}:EURUSD", []),
        (f"runner:{DEMO}:GBPUSD", ["stale_quote"]),
        (f"runner:{LIVE}:EURUSD", ["stale_quote"]),
        (f"runner:{LIVE}:GBPUSD", ["stale_quote"]),
        (f"runner:{LIVE}:XAUUSD", ["stale_quote"]),
    ]
    with Session.begin() as s:
        for worker, issues in rows:
            s.merge(RunnerHeartbeat(worker=worker, beat_at=now, last_candle_close=now, lag_seconds=3,
                                    stop_capable=True, issues=issues))


def _clear():
    with Session.begin() as s:
        s.query(RunnerHeartbeat).delete()


def test_only_active_accounts_counted(monkeypatch):
    now = int(time.time())
    _clear()
    _seed(now)

    _set_env(monkeypatch, "demo")
    demo = _client().get("/api/system/runner").json()
    assert demo["heartbeat"]["reason"] == "4 targets"  # mexc BTC/ETH + DEMO EURUSD/GBPUSD; LIVE rows excluded
    assert demo["stale_quote"]["value"] == 2  # mexc ETH + DEMO GBPUSD

    _set_env(monkeypatch, "live")
    live = _client().get("/api/system/runner").json()
    assert live["heartbeat"]["reason"] == "5 targets"  # mexc BTC/ETH + LIVE x3
    assert live["stale_quote"]["value"] == 4  # mexc ETH + LIVE EURUSD/GBPUSD/XAUUSD; DEMO rows excluded
    _clear()


def test_switch_changes_result(monkeypatch):
    now = int(time.time())
    _clear()
    _seed(now)
    _set_env(monkeypatch, "demo")
    a = _client().get("/api/system/runner").json()["stale_quote"]["value"]
    _set_env(monkeypatch, "live")
    b = _client().get("/api/system/runner").json()["stale_quote"]["value"]
    _set_env(monkeypatch, "demo")
    c = _client().get("/api/system/runner").json()["stale_quote"]["value"]
    assert a != b and a == c
    _clear()


def test_empty_after_filter_is_unavailable(monkeypatch):
    now = int(time.time())
    _clear()
    with Session.begin() as s:
        s.merge(RunnerHeartbeat(worker=f"runner:{LIVE}:EURUSD", beat_at=now, last_candle_close=now,
                                lag_seconds=0, stop_capable=True, issues=[]))
    _set_env(monkeypatch, "demo")
    body = _client().get("/api/system/runner").json()
    assert body["stop_alerts"] == []
    assert all(item["status"] == "unavailable" for key, item in body.items() if key != "stop_alerts")
    _clear()

def test_missing_candle_details_use_candle_close_window(monkeypatch):
    now = int(time.time())
    _seed(now)
    _set_env(monkeypatch, "demo")
    with Session.begin() as session:
        for identifier, close, outcome in (
            ("recent", now - 60, f"missing_candle:gap gaps=[{now - 900}, {now - 1800}]"),
            ("old", now - 86401, "missing_candle:no_data_yet"),
        ):
            session.add(RunnerEvaluation(id=identifier, venue="exness", account=DEMO, symbol="EURUSD",
                strategy="test", strategy_version="1", timeframe=900, candle_close=close,
                idempotency_key=identifier, status="done", outcome=outcome))
    body = _client().get("/api/system/runner").json()
    details = body["missing_candle_details"]["value"]
    assert len(details) == 1
    assert details[0]["symbol"] == "EURUSD"
    assert details[0]["reason"] == "gap"
    assert details[0]["missing_candles"] == [now - 900, now - 1800]
