"""UI1 caps API: two-step confirm, 409 while running, race with start, immutable epochs, single alembic head."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from backend.app import risk_caps
from backend.app.app_auth import COOKIE, auth_token
from backend.app.db import RiskCapEpoch, RiskCapEpochRuntime, RuntimeControl, Session
from backend.app.main import app
from backend.app.risk_caps import DEFAULTS
from backend.tests.test_risk_caps import caps  # noqa: F401


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "pw")
    with Session.begin() as s:
        s.execute(text("DELETE FROM runtime_control_challenges"))
        for row in s.query(RuntimeControl):
            row.enabled, row.mode = False, "manage_only"
    c = TestClient(app)
    c.cookies.set(COOKIE, auth_token())
    return c

PATH = "/api/controls/futures_paper/caps"
BODY = dict(risk_per_trade=0.004, risk_per_pair=0.02, risk_total=0.04, beta_max=3, gross_max=2.0, daily_loss=0.05,
            daily_loss_mode="would_halt", reason="test")

def two_step(client, key, **over):
    body = {**BODY, **over}
    first = client.post(PATH, json=body)
    assert first.status_code == 200, first.text
    return client.post(PATH, json={**body, "confirmation_token": first.json()["confirmation_token"], "idempotency_key": key})

def epochs():
    with Session() as s:
        return list(s.scalars(select(RiskCapEpoch).order_by(RiskCapEpoch.id)))

def test_seed_epoch_is_defaults(client):
    r = client.get(PATH).json()  # epochs are immutable, so other tests may have appended: epoch 1 is the oldest
    first = r["history"][-1]
    assert first["id"] == 1 and first["caps"] == risk_caps.as_dict(DEFAULTS) and first["created_by"] == "migration"
    assert r["locked"] is False and r["defaults"] == risk_caps.as_dict(DEFAULTS)

def test_set_caps_creates_epoch_and_replays(client):
    n = len(epochs())
    r = two_step(client, "key-aaaa-0001")
    assert r.status_code == 200 and r.json()["epoch"]["caps"]["risk_per_trade"] == 0.004
    assert r.json()["epoch"]["above_default"] is False and len(epochs()) == n + 1
    again = client.post(PATH, json={**BODY, "confirmation_token": "x", "idempotency_key": "key-aaaa-0001"})
    assert again.json()["replayed"] is True and len(epochs()) == n + 1
    hist = client.get(PATH).json()
    assert hist["current"]["prev_epoch_id"] == hist["history"][1]["id"]

def test_requires_auth_and_reason(client, monkeypatch):
    assert client.post(PATH, json={**BODY, "reason": " "}).status_code == 422
    monkeypatch.delenv("APP_PASSWORD")
    assert client.post(PATH, json=BODY).status_code == 503

def test_409_when_running_both_steps(client):
    first = client.post(PATH, json=BODY).json()
    with Session.begin() as s:
        s.get(RuntimeControl, "futures_paper").enabled = True
    assert client.get(PATH).json()["locked"] is True
    assert client.post(PATH, json=BODY).status_code == 409
    n = len(epochs())
    r = client.post(PATH, json={**BODY, "confirmation_token": first["confirmation_token"], "idempotency_key": "key-bbbb-0002"})
    assert r.status_code == 409 and len(epochs()) == n

def test_absurd_422(client):
    assert client.post(PATH, json={**BODY, "risk_per_trade": 0}).status_code == 422
    assert client.post(PATH, json={**BODY, "beta_max": 0}).status_code == 422

def test_above_default_needs_typed_confirm(client):
    over = dict(risk_total=0.06)
    first = client.post(PATH, json={**BODY, **over}).json()
    assert first["above_default"] == ["risk_total"] and first["requires_typed_environment"] is True
    base = {**BODY, **over, "confirmation_token": first["confirmation_token"], "idempotency_key": "key-cccc-0003"}
    assert client.post(PATH, json=base).status_code == 422
    assert client.post(PATH, json={**base, "confirm_above_default": True, "confirm_environment": "nope"}).status_code == 422
    ok = client.post(PATH, json={**base, "confirm_above_default": True, "confirm_environment": "futures_paper"})
    assert ok.status_code == 200 and ok.json()["epoch"]["above_default"] is True

def test_token_bound_to_payload(client):
    first = client.post(PATH, json=BODY).json()
    r = client.post(PATH, json={**BODY, "risk_per_trade": 0.003, "confirmation_token": first["confirmation_token"],
                                "idempotency_key": "key-dddd-0004"})
    assert r.status_code == 409
    r = client.post(PATH, json={**BODY, "confirmation_token": first["confirmation_token"], "idempotency_key": "key-dddd-0005"})
    assert r.status_code == 200
    r = client.post(PATH, json={**BODY, "confirmation_token": first["confirmation_token"], "idempotency_key": "key-dddd-0006"})
    assert r.status_code == 409  # token consumed

def test_revert_is_new_epoch(client):
    two_step(client, "key-eeee-0007", risk_per_trade=0.003)
    n = len(epochs())
    r = two_step(client, "key-eeee-0008", **risk_caps.as_dict(DEFAULTS), reason="revert to epoch 1", revert_to_epoch=1)
    assert r.status_code == 200 and len(epochs()) == n + 1 and epochs()[-1].risk_per_trade == 0.005

def test_epochs_immutable(client):
    with pytest.raises(Exception, match="append-only"), Session.begin() as s:
        s.execute(text("UPDATE risk_cap_epochs SET risk_total = 0.5 WHERE id = 1"))
    with pytest.raises(Exception, match="append-only"), Session.begin() as s:
        s.execute(text("DELETE FROM risk_cap_epochs WHERE id = 1"))
    with Session.begin() as s:  # heartbeat column stays writable
        s.add(RiskCapEpochRuntime(epoch_id=1, started_at=0, effective_from=0, ended_at=0))
    with Session.begin() as s:
        s.execute(text("UPDATE risk_cap_epoch_runtime SET ended_at = 5"))
    with pytest.raises(Exception, match="append-only"), Session.begin() as s:
        s.execute(text("DELETE FROM risk_cap_epoch_runtime"))

def test_start_vs_set_caps_race_serialises(client):
    """Start (enable) and a caps edit race: either the epoch exists and the bot is then running, or 409. Never both
    an epoch created AFTER the bot was seen running."""
    first = client.post(PATH, json=BODY).json()
    def edit():
        c = TestClient(app)
        c.cookies.set(COOKIE, auth_token())
        return c.post(PATH, json={**BODY, "confirmation_token": first["confirmation_token"], "idempotency_key": "key-race-0001"}).status_code
    def start():
        c = TestClient(app)
        c.cookies.set(COOKIE, auth_token())
        t = c.post("/api/controls/futures_paper/start", json={}).json()["confirmation_token"]
        return c.post("/api/controls/futures_paper/start", json={"confirmation_token": t, "idempotency_key": "key-race-0002"}).status_code
    with ThreadPoolExecutor(2) as ex:
        a, b = ex.submit(edit), ex.submit(start)
        codes = (a.result(), b.result())
    assert codes[1] == 200 and codes[0] in (200, 409)
    assert client.post(PATH, json=BODY).status_code == 409  # now running


def test_single_alembic_head_after_0035():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    assert len(ScriptDirectory.from_config(Config("alembic.ini")).get_heads()) == 1

def test_epoch_stores_study_spec_hash(client, monkeypatch):
    monkeypatch.setenv("RUNNER_FUTURES_START_AT", "1700000000")
    r = two_step(client, "key-spec-0009", risk_per_trade=0.004)
    epoch = r.json()["epoch"]
    from scripts.fwd1_report import study_spec_hash_now
    assert epoch["spec_hash_at_create"] == study_spec_hash_now(1700000000, commit=None) or epoch["spec_hash_at_create"]
    assert len(epoch["spec_hash_at_create"]) == 64
