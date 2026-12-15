import pytest
from fastapi.testclient import TestClient

from backend.app.app_auth import COOKIE, auth_token
from backend.app.db import RiskCapEpoch, RuntimeControl, Session
from backend.app.main import app
from bot.runner_worker import load_epoch


@pytest.fixture
def auth_client(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "pw")
    c = TestClient(app)
    c.cookies.set(COOKIE, auth_token())
    return c


def test_migration_seeds_per_environment_defaults():
    c = TestClient(app)
    demo = c.get("/api/controls/forex_demo/caps")
    live = c.get("/api/controls/forex_live/caps")
    paper = c.get("/api/controls/futures_paper/caps")
    assert demo.status_code == 200 and live.status_code == 200 and paper.status_code == 200
    assert demo.json()["current"]["caps"]["gross_max"] == 6.0
    assert live.json()["current"]["caps"]["gross_max"] == 4.0
    assert live.json()["current"]["caps"]["daily_loss_mode"] == "halt"
    assert paper.json()["current"]["caps"]["gross_max"] == 2.0


def test_forex_demo_caps_edit_independent_of_futures_paper(auth_client):
    with Session.begin() as session:
        session.get(RuntimeControl, "futures_paper").enabled = True
        session.get(RuntimeControl, "forex_demo").enabled = False

    # futures_paper is running (locked), forex_demo is stopped (unlocked)
    assert auth_client.get("/api/controls/futures_paper/caps").json()["locked"] is True
    assert auth_client.get("/api/controls/forex_demo/caps").json()["locked"] is False

    payload = {
        "risk_per_trade": 0.005,
        "risk_per_pair": 0.02,
        "risk_total": 0.04,
        "beta_max": 3,
        "gross_max": 8.0,
        "daily_loss": 0.05,
        "daily_loss_mode": "would_halt",
        "reason": "Allow 6-8 concurrent H4 forex trades",
    }
    step1 = auth_client.post("/api/controls/forex_demo/caps", json=payload)
    assert step1.status_code == 200
    body1 = step1.json()
    assert body1["confirmation_required"] is True
    assert body1["requires_typed_environment"] is True  # 8.0 > 6.0 default

    step2 = auth_client.post(
        "/api/controls/forex_demo/caps",
        json={
            **payload,
            "confirmation_token": body1["confirmation_token"],
            "idempotency_key": "fx-demo-cap-1",
            "confirm_above_default": True,
            "confirm_environment": "forex_demo",
        },
    )
    assert step2.status_code == 200
    assert step2.json()["epoch"]["caps"]["gross_max"] == 8.0

    # Runner loaders stay isolated by environment
    fx_caps, _ = load_epoch(environment="forex_demo")
    fut_caps, _ = load_epoch(environment="futures_paper")
    assert fx_caps.gross_max == 8.0
    assert fut_caps.gross_max == 2.0


def test_forex_live_always_requires_typed_environment(auth_client):
    with Session.begin() as session:
        session.get(RuntimeControl, "forex_live").enabled = False

    tighter = {
        "risk_per_trade": 0.0025,
        "risk_per_pair": 0.01,
        "risk_total": 0.02,
        "beta_max": 1,
        "gross_max": 2.5,
        "daily_loss": 0.02,
        "daily_loss_mode": "halt",
        "reason": "Extra tight live caps",
    }
    assert auth_client.post("/api/controls/forex_live/caps", json={**tighter, "daily_loss_mode": "would_halt"}).status_code == 422
    step1 = auth_client.post("/api/controls/forex_live/caps", json=tighter)
    assert step1.status_code == 200
    assert step1.json()["requires_typed_environment"] is True

    # Missing typed confirmation fails with 422 even when tighter than default
    bad = auth_client.post(
        "/api/controls/forex_live/caps",
        json={
            **tighter,
            "confirmation_token": step1.json()["confirmation_token"],
            "idempotency_key": "fx-live-tight-1",
        },
    )
    assert bad.status_code == 422

    ok = auth_client.post(
        "/api/controls/forex_live/caps",
        json={
            **tighter,
            "confirmation_token": step1.json()["confirmation_token"],
            "idempotency_key": "fx-live-tight-1",
            "confirm_environment": "forex_live",
        },
    )
    assert ok.status_code == 200
    with Session() as session:
        latest_live = (
            session.query(RiskCapEpoch)
            .filter(RiskCapEpoch.environment == "forex_live")
            .order_by(RiskCapEpoch.id.desc())
            .first()
        )
        assert latest_live is not None and latest_live.risk_total == 0.02
