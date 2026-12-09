import pytest
from fastapi.testclient import TestClient

from backend.app.db import BotState, Session
from backend.app.main import app
from backend.app.market import DemoAdapter
from bot.worker import tick


def test_default_stopped_heartbeat_and_persistent_control():
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        before = client.get("/api/dashboard").json()
        assert not before["bot"]["enabled"]
        tick()
        assert client.post("/api/bot/control", json={"enabled": True}).status_code == 200
        tick()
        after = client.get("/api/dashboard").json()
        assert after["bot"]["enabled"] and after["bot"]["online"]
        client.post("/api/bot/control", json={"enabled": False})
        with Session() as session:
            assert not session.get(BotState, 1).enabled


def test_live_mode_is_rejected(monkeypatch):
    from backend.app import settings

    monkeypatch.setattr(settings, "TRADING_MODE", "live")
    with pytest.raises(RuntimeError, match="Live trading is disabled"):
        settings.validate_mode()


def test_invalid_control_and_stable_replay():
    with TestClient(app) as client:
        assert (
            client.post("/api/bot/control", json={"enabled": True, "mode": "live"}).status_code == 422
        )
    assert DemoAdapter().candles(end=80)[-1] == DemoAdapter().candles(end=81)[-2]
