import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.app import exness_mode, runner
from backend.app.app_auth import COOKIE, auth_token
from backend.app.db import RiskHaltState, RuntimeControl, RuntimeControlAudit, Session
from backend.app.main import app
from backend.app.risk_halt import require_entries_allowed
from backend.app.runtime_controls import entries_open, require_entry_switch


def test_runner_discards_connection_when_mode_changes_during_connect(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from backend.app import exness_feed
    from bot import runner_worker

    modes = iter(("demo", "real"))
    api = SimpleNamespace(account_id="demo-id", _mode="demo", client=SimpleNamespace(close=Mock()))
    monkeypatch.delenv("RUNNER_EXNESS_MODE", raising=False)
    monkeypatch.setattr(exness_mode, "active_mode", lambda: next(modes))
    monkeypatch.setattr(exness_mode, "active_credentials", lambda mode: ("key", "private", "demo-id", "url"))
    monkeypatch.setattr(exness_feed, "connect_exness", lambda mode: api)
    monkeypatch.setattr(runner_worker, "load_epoch", lambda **kwargs: (None, None))
    controller = runner_worker.ExnessRuntimeController(["XAUUSD"])
    monkeypatch.setattr(controller, "_management_targets", lambda desired_account: ["manage"])
    targets, c6 = controller.sync_targets()
    assert targets == ["manage"] and not c6()
    assert controller.api is None
    api.client.close.assert_called_once()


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

def go(client, env, action, key, **extra):
    path = f"/api/controls/{env}/{action}"
    token = client.post(path, json={}).json()["confirmation_token"]
    return client.post(path, json={"confirmation_token": token, "idempotency_key": key, **extra})

def test_migration_default_all_off_single_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    assert len(ScriptDirectory.from_config(Config("alembic.ini")).get_heads()) == 1
    fresh = RuntimeControl.__table__
    assert fresh.c.enabled.nullable is False

def test_auth_required(client):
    client.cookies.clear()
    assert client.get("/api/controls").status_code == 401
    assert client.post("/api/controls/forex_demo/start", json={}).status_code == 401

def test_two_step_idempotent_audited(client):
    first = client.post("/api/controls/futures_paper/start", json={}).json()
    assert first["confirmation_required"] and not first["requires_typed_environment"]
    assert client.post("/api/controls/futures_paper/start", json={"confirmation_token": "x", "idempotency_key": "k1234567"}).status_code == 409
    ok = client.post("/api/controls/futures_paper/start", json={"confirmation_token": first["confirmation_token"], "idempotency_key": "k1234567"})
    assert ok.json()["enabled"] is True and entries_open("futures_paper")
    again = client.post("/api/controls/futures_paper/start", json={"confirmation_token": first["confirmation_token"], "idempotency_key": "k1234567"})
    assert again.json()["replayed"] is True
    # one-use token, new key
    assert client.post("/api/controls/futures_paper/start", json={"confirmation_token": first["confirmation_token"], "idempotency_key": "k7654321"}).status_code == 409
    with Session() as s:
        rows = s.query(RuntimeControlAudit).filter_by(idempotency_key="k1234567").all()
        assert len(rows) == 1 and rows[0].was_enabled is False and rows[0].now_enabled is True

def test_token_bound_to_env_and_action(client):
    token = client.post("/api/controls/forex_demo/start", json={}).json()["confirmation_token"]
    for path in ("/api/controls/futures_paper/start", "/api/controls/forex_demo/stop"):
        assert client.post(path, json={"confirmation_token": token, "idempotency_key": "kkkkkkkk"}).status_code == 409

def test_live_start_needs_typed_name(client):
    assert client.post("/api/controls/forex_live/start", json={}).json()["requires_typed_environment"]
    assert go(client, "forex_live", "start", "live-0001").status_code == 422
    assert go(client, "forex_live", "start", "live-0002", confirm_environment="forex_demo").status_code == 422
    assert go(client, "forex_live", "start", "live-0003", confirm_environment="forex_live").json()["enabled"] is True
    assert go(client, "forex_live", "stop", "live-0004").json()["enabled"] is False  # stop needs no typing

def test_audit_is_immutable(client):
    go(client, "forex_demo", "start", "audit-001")
    with pytest.raises(Exception):
        with Session.begin() as s:
            s.execute(text("UPDATE runtime_control_audit SET principal='x'"))
    with pytest.raises(Exception):
        with Session.begin() as s:
            s.execute(text("DELETE FROM runtime_control_audit"))

def test_unknown_env_and_no_password(client, monkeypatch):
    assert client.post("/api/controls/nope/start", json={}).status_code == 404
    monkeypatch.delenv("APP_PASSWORD")
    assert client.post("/api/controls/forex_demo/start", json={}).status_code == 503

def test_fail_closed_missing_row_and_db_error(client):
    with Session.begin() as s:
        s.execute(text("DELETE FROM runtime_controls WHERE environment='forex_demo'"))
    assert not entries_open("forex_demo")
    with Session.begin() as s:
        s.add(RuntimeControl(environment="forex_demo", enabled=True, mode="open", changed_by="t",
                             changed_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc)))
    assert entries_open("forex_demo")
    class Broken:
        def get(self, *_):
            raise RuntimeError("db down")
    assert not entries_open("forex_demo", Broken())

def test_halt_beats_switch(client):
    go(client, "futures_paper", "start", "halt-0001")
    with Session.begin() as s:
        s.get(RiskHaltState, 1).halted = True
    with Session.begin() as s, pytest.raises(RuntimeError, match="HALT"):
        require_entries_allowed(s, "futures_paper")
    assert go(client, "futures_paper", "start", "halt-0002").json()["halted"] is True  # start does not unlatch
    with Session.begin() as s:
        assert s.get(RiskHaltState, 1).halted

def test_switch_off_blocks_entry_but_not_stop_management(client, monkeypatch):
    with Session.begin() as s, pytest.raises(RuntimeError, match="switch"):
        require_entries_allowed(s, "futures_paper")
    monkeypatch.setenv("EXNESS_ENVIRONMENT", "real")
    assert exness_mode.execution_configured()  # live manages SL/TP/reconcile without any env flag
    assert not exness_mode.opening_configured()
    assert runner.entry_environment("mexc") == "futures_paper" and runner.entry_environment("exness") == "forex_live"
    with Session() as s:
        require_entry_switch  # exits never call this: runner.close_position/on_quote have no switch reference
    import inspect
    for fn in (runner.close_position, runner.on_quote, runner.recover):
        assert "entry_environment" not in inspect.getsource(fn) and "require_entries" not in inspect.getsource(fn)


# --- runner/worker integration: DB switch read every close, stop keeps managing open positions ---

from backend.app import db  # noqa: E402
from backend.app.db import RunnerPosition  # noqa: E402
from backend.app.market import Candle  # noqa: E402
from backend.tests.test_runner import CLOSE, H4, Broker, baseline, candles  # noqa: E402
from backend.tests.test_runner import go as run_close  # noqa: E402
from bot import runner_worker as w  # noqa: E402


@pytest.fixture
def runner_clean():
    with db.Session.begin() as s:
        for t in ("runner_evaluations", "runner_positions", "equity_snapshots", "runner_heartbeats", "evaluation_traces"):
            s.execute(text(f"DELETE FROM {t}"))
        s.execute(text("UPDATE risk_halt_state SET halted = false, reason = NULL"))
    yield

def set_switch(env, on):
    with Session.begin() as s:
        row = s.get(RuntimeControl, env)
        row.enabled, row.mode = on, "open" if on else "manage_only"

def test_runner_reads_switch_each_close_and_fails_closed(runner_clean, monkeypatch):
    baseline()
    set_switch("futures_paper", False)
    b = Broker()
    r = run_close(b)
    assert r["status"] == "blocked" and "switch" in r["reason"] and b.submits == 0
    set_switch("futures_paper", True)
    assert run_close(b, candle_close=CLOSE, candles=candles(), now=CLOSE + 11)["status"] in ("opened", "duplicate")

def test_runner_switch_read_error_blocks_entry(runner_clean, monkeypatch):
    baseline()
    monkeypatch.setattr("backend.app.runtime_controls.entries_open", lambda *a, **k: False)
    b = Broker()
    assert run_close(b)["status"] == "blocked" and b.submits == 0

def test_halt_wins_over_enabled_switch_in_runner(runner_clean):
    baseline()
    set_switch("futures_paper", True)
    with db.Session.begin() as s:
        s.execute(text("UPDATE risk_halt_state SET halted = true"))
    b = Broker()
    r = run_close(b)
    assert r["status"] == "blocked" and "HALT" in r["reason"] and b.submits == 0

def test_stop_keeps_sl_and_channel_exit_on_open_position(runner_clean):
    baseline()
    b = Broker()
    assert run_close(b)["status"] == "opened"
    set_switch("futures_paper", False)  # operator presses stop
    with db.Session.begin() as s:  # local-stop path: position without broker-held stop
        s.execute(text("UPDATE runner_positions SET stop_on_broker = false"))
        stop = s.query(RunnerPosition).one().stop
    out = runner.on_quote(account="a", symbol="BTC_USDT", bid=stop - 1, ask=stop, quote_at=CLOSE + H4, broker=b, now=CLOSE + H4)
    assert out and b.closes == 1  # SL still enforced with the switch OFF

def test_stop_keeps_channel_exit_on_open_position(runner_clean):
    baseline()
    b = Broker()
    assert run_close(b)["status"] == "opened"
    set_switch("futures_paper", False)
    nxt = candles() + [Candle(21 * H4, 103, 103, 96.5, 97, 1)]
    assert run_close(b, candle_close=CLOSE + H4, candles=nxt, now=CLOSE + H4 + 5)["status"] == "exit" and b.closes == 1

def test_worker_c6_source_is_real(monkeypatch):
    from backend.app.db import ExnessExecutionState
    now = 10_000
    assert not w.c6_passed("acct", now)  # no row
    with Session.begin() as s:
        s.add(ExnessExecutionState(account="acct", enabled=True, started_at=1, snapshot={
            "stop_management_available": True, "account_mode": "demo", "verified_at": now - 10}))
    assert w.c6_passed("acct", now)
    assert not w.c6_passed("acct", now + 1000)  # stale verification
    with Session.begin() as s:
        s.get(ExnessExecutionState, "acct").snapshot = {"stop_management_available": False, "account_mode": "demo", "verified_at": now}
    assert not w.c6_passed("acct", now)
    with Session.begin() as s:
        s.delete(s.get(ExnessExecutionState, "acct"))

def test_worker_tick_blocked_when_switch_off(runner_clean):
    from backend.tests.test_runner_worker import target
    baseline()
    set_switch("futures_paper", False)
    res = w.tick([target()], now=CLOSE + 10)
    assert res and res[0]["status"] == "blocked"
    with db.Session() as s:
        assert s.query(RunnerPosition).count() == 0


def test_forex_demo_and_live_are_mutually_exclusive_and_switch_active_account(client, monkeypatch):
    monkeypatch.setenv("EXNESS_ACCOUNT_ID", "30000149831")
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", "28000110257")
    monkeypatch.setenv("EXNESS_API_KEY", "demo-key")
    monkeypatch.setenv("EXNESS_PRIVATE_KEY", "00" * 32)
    monkeypatch.setenv("EXNESS_LIVE_API_KEY", "live-key")
    monkeypatch.setenv("EXNESS_LIVE_PRIVATE_KEY", "11" * 32)

    start_demo = go(client, "forex_demo", "start", "fx-mutex-001").json()
    assert start_demo["enabled"] is True
    assert start_demo["active_forex_environment"] == "forex_demo"
    assert exness_mode.active_mode() == "demo"
    assert exness_mode.active_account_id() == "30000149831"
    assert exness_mode.opening_configured() is True

    # Step 1 for Live signals that forex_demo will be auto-stopped
    live_ch = client.post("/api/controls/forex_live/start", json={}).json()
    assert live_ch["requires_typed_environment"] is True
    assert live_ch["will_auto_stop"] == "forex_demo"

    # Step 2 for Live enables Live and auto-stops Demo in one atomic transaction
    start_live = go(client, "forex_live", "start", "fx-mutex-002", confirm_environment="forex_live").json()
    assert start_live["enabled"] is True
    assert start_live["auto_stopped"] == "forex_demo"
    assert start_live["active_forex_environment"] == "forex_live"
    assert entries_open("forex_live") is True
    assert entries_open("forex_demo") is False
    assert exness_mode.active_mode() == "real"
    assert exness_mode.active_account_id() == "28000110257"
    assert exness_mode.opening_configured() is True

    with Session() as s:
        auto_audits = s.query(RuntimeControlAudit).filter_by(environment="forex_demo", action="stop").all()
        assert len(auto_audits) >= 1 and auto_audits[-1].now_enabled is False

    # Stopping Live keeps Exness attached to Live in manage_only mode until Demo is started
    stop_live = go(client, "forex_live", "stop", "fx-mutex-003").json()
    assert stop_live["enabled"] is False
    assert entries_open("forex_live") is False
    assert entries_open("forex_demo") is False
    assert exness_mode.active_mode() == "real"
    assert exness_mode.execution_configured() is True
    assert exness_mode.opening_configured() is False

    # Re-starting Demo switches back to Demo seamlessly
    back_demo = go(client, "forex_demo", "start", "fx-mutex-004").json()
    assert back_demo["enabled"] is True
    assert back_demo["active_forex_environment"] == "forex_demo"
    assert exness_mode.active_mode() == "demo"
    assert exness_mode.active_account_id() == "30000149831"

    controls_payload = client.get("/api/controls").json()
    assert controls_payload["active_forex_environment"] == "forex_demo"
    assert controls_payload["forex_accounts"] == {"forex_demo": "30000149831", "forex_live": "28000110257"}
    assert set(controls_payload["account_capitals"]) == {"futures_paper", "forex_demo", "forex_live"}
    assert controls_payload["account_capitals"]["futures_paper"]["currency"] == "USDT"
    assert controls_payload["account_capitals"]["forex_demo"]["account_id"] == "30000149831"
    assert controls_payload["account_capitals"]["forex_live"]["account_id"] == "28000110257"


def test_runner_controller_hot_swaps_and_c6_checks_expected_mode(runner_clean, monkeypatch):
    import time
    from types import SimpleNamespace

    from backend.app.db import ExnessExecutionState

    monkeypatch.setenv("EXNESS_ACCOUNT_ID", "30000149831")
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", "28000110257")
    monkeypatch.setenv("EXNESS_API_KEY", "demo-key")
    monkeypatch.setenv("EXNESS_PRIVATE_KEY", "00" * 32)
    monkeypatch.setenv("EXNESS_LIVE_API_KEY", "live-key")
    monkeypatch.setenv("EXNESS_LIVE_PRIVATE_KEY", "11" * 32)

    connected = []
    closed = []

    def fake_connect(mode=None):
        acc = "28000110257" if mode == "real" else "30000149831"
        connected.append((mode, acc))
        return SimpleNamespace(
            account_id=acc,
            _mode=mode,
            account=lambda: {"account_id": acc, "is_demo": mode == "demo"},
            client=SimpleNamespace(close=lambda: closed.append(acc)),
        )

    monkeypatch.setattr("backend.app.exness_feed.connect_exness", fake_connect)
    ctrl = w.ExnessRuntimeController(["XAUUSD"])

    set_switch("forex_live", False)
    set_switch("forex_demo", True)
    targets_demo, c6_demo = ctrl.sync_targets()
    assert len(targets_demo) == 4
    assert all(t.account == "30000149831" and t.mode == "demo" for t in targets_demo)

    now = int(time.time())
    with Session.begin() as s:
        s.add(ExnessExecutionState(account="30000149831", enabled=True, started_at=1, snapshot={
            "stop_management_available": True, "account_mode": "demo", "verified_at": now}))
        s.add(ExnessExecutionState(account="28000110257", enabled=True, started_at=1, snapshot={
            "stop_management_available": True, "account_mode": "real", "verified_at": now}))
    assert c6_demo() is True
    assert w.c6_passed("28000110257", now=now, expected_mode="demo") is False
    assert w.c6_passed("28000110257", now=now, expected_mode="real") is True

    set_switch("forex_demo", False)
    set_switch("forex_live", True)
    targets_live, c6_live = ctrl.sync_targets()
    assert "30000149831" in closed
    assert all(t.account == "28000110257" and t.mode == "live" for t in targets_live)
    assert c6_live() is True
    ctrl.close()
