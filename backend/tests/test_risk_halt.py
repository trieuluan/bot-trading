import pytest
from fastapi.testclient import TestClient

from backend.app.app_auth import COOKIE, auth_token
from backend.app.db import RiskHaltChallenge, RiskHaltState, Session
from backend.app.main import app
from backend.app.risk_halt import latch_halt, require_entries_allowed


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "test-password")
    with Session.begin() as session:
        session.query(RiskHaltChallenge).delete()
        state = session.get(RiskHaltState, 1)
        state.halted = True
        state.version = 0
    client = TestClient(app)
    client.cookies.set(COOKIE, auth_token())
    return client


def confirm(client, path, **kwargs):
    prepare = client.post(path, json={})
    assert prepare.status_code == 200
    token = prepare.json()["confirmation_token"]
    return token, client.post(path, json={"confirmation_token": token, **kwargs})


def test_auth_and_rearm_requires_reconciliation(client):
    assert TestClient(app).post("/api/risk/halt-all", json={}).status_code == 401
    token, denied = confirm(client, "/api/risk/rearm")
    assert denied.status_code == 422
    success = client.post("/api/risk/rearm", json={"confirmation_token": token, "reconciled": True})
    assert success.status_code == 200 and not success.json()["halted"]
    assert client.post("/api/risk/rearm", json={"confirmation_token": token, "reconciled": True}).status_code == 200
    with Session.begin() as session:
        require_entries_allowed(session)


def test_halt_idempotence_stale_token_and_persistence(client):
    _, result = confirm(client, "/api/risk/rearm", reconciled=True)
    assert result.status_code == 200
    stale = client.post("/api/risk/rearm", json={}).json()["confirmation_token"]
    token, result = confirm(client, "/api/risk/halt-all")
    assert result.json()["halted"]
    assert set(result.json()["adapters"].values()) == {"unverified"}
    assert client.post("/api/risk/halt-all", json={"confirmation_token": token}).status_code == 200
    assert client.post("/api/risk/rearm", json={"confirmation_token": stale, "reconciled": True}).status_code == 409
    with Session.begin() as session:
        with pytest.raises(RuntimeError):
            require_entries_allowed(session)
    _, result = confirm(client, "/api/risk/rearm", reconciled=True)
    assert result.status_code == 200
    assert client.post("/api/risk/halt-all", json={"confirmation_token": token}).status_code == 409
    with Session.begin() as session:
        latch_halt(session, "daily loss")
    with Session.begin() as session:
        assert session.get(RiskHaltState, 1).reason == "daily loss"
        with pytest.raises(RuntimeError):
            require_entries_allowed(session)


def test_missing_state_and_unconfigured_auth_fail_closed(client, monkeypatch):
    with Session.begin() as session:
        session.delete(session.get(RiskHaltState, 1))
    assert client.post("/api/risk/halt-all", json={}).status_code == 503
    with Session.begin() as session:
        with pytest.raises(RuntimeError):
            require_entries_allowed(session)
    monkeypatch.delenv("APP_PASSWORD")
    assert client.post("/api/risk/rearm", json={}).status_code == 503
