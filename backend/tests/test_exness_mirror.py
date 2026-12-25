import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from backend.app import exness_execution, exness_feed
from backend.app.db import ExnessExecutionState, RuntimeControl, Session, WorkspaceFeedState
from backend.app.exness import ExnessReadOnly
from bot import exness_mirror as mirror
from bot import exness_worker as worker

pytest_plugins = ("backend.tests.test_runner_pg",)


@pytest.mark.parametrize("missing", ["EXNESS_LIVE_API_KEY", "EXNESS_LIVE_PRIVATE_KEY", "EXNESS_LIVE_ACCOUNT_ID"])
def test_missing_live_credentials_disable_mirror(monkeypatch, missing):
    for name in ("EXNESS_LIVE_API_KEY", "EXNESS_LIVE_PRIVATE_KEY", "EXNESS_LIVE_ACCOUNT_ID"):
        monkeypatch.setenv(name, "live")
    monkeypatch.delenv(missing)
    monkeypatch.setenv("EXNESS_MIRROR_ENABLED", "true")
    monkeypatch.setattr(mirror, "active_credentials", lambda _: ("key", "private", "demo", "url"))
    monkeypatch.setattr(mirror, "data_enabled", lambda: True)
    assert not mirror.mirror_enabled()


def test_may_start_guards(monkeypatch):
    state = mirror.MirrorState()
    stop = threading.Event()
    monkeypatch.setattr(mirror.time, "monotonic", lambda: 10)
    monkeypatch.setattr(mirror.time, "time", lambda: 870)
    state.idle.set()
    assert not mirror.may_start(stop, state)
    monkeypatch.setattr(mirror.time, "time", lambda: 869)
    assert mirror.may_start(stop, state)
    state.block(1)
    assert state.blocked_until == 610
    assert not mirror.may_start(stop, state)

def test_restart_respects_selected_account_cooldown(monkeypatch):
    now = datetime.now(timezone.utc)
    with Session.begin() as session:
        for symbol in ("XAUUSD", "EURUSD"):
            key = (exness_feed.WORKSPACE, symbol, "15m")
            row = session.get(WorkspaceFeedState, key)
            if row is None:
                row = WorkspaceFeedState(workspace_id=key[0], symbol=key[1], timeframe=key[2])
                session.add(row)
            row.retry_at = now + timedelta(minutes=5)
    monkeypatch.setattr(mirror, "configured_symbols", lambda: ("XAUUSD", "EURUSD"))
    monkeypatch.setattr(mirror, "active_mode", lambda: "demo")
    monkeypatch.setattr(mirror, "may_start", lambda *args: True)
    calls = []
    monkeypatch.setattr(mirror, "connect", lambda target: calls.append(target))
    class Stop:
        stopped = False
        def is_set(self): return self.stopped
        def wait(self, seconds): self.stopped = True
    mirror.run(Stop(), mirror.MirrorState())
    assert calls == []


@pytest.mark.parametrize("target", ["demo", "real"])
def test_snapshot_account_and_stale_guard(monkeypatch, target):
    monkeypatch.setattr(mirror.time, "time", lambda: 1000)
    monkeypatch.setattr(mirror, "active_mode", lambda session=None: "demo" if target == "real" else "real")
    api = SimpleNamespace(account_id="123", get=lambda _: {"account_state": {}, "positions": [], "orders": []})
    assert mirror.sync_snapshot(api, target)
    with Session() as session:
        state = session.get(ExnessExecutionState, "123")
        assert state.snapshot["account_mode"] == target
        assert state.snapshot["stop_management_available"] is False
        if target == "real":
            assert state.enabled is False
    assert not mirror.sync_snapshot(api, target)


@pytest.mark.skipif(not os.getenv("RW_PG_URL"), reason="RW_PG_URL not set")
def test_locked_feed_row_returns_busy(pg, monkeypatch):
    engine, _, _ = pg
    factory = sessionmaker(engine)
    monkeypatch.setattr(exness_feed, "Session", factory)
    key = (exness_feed.WORKSPACE, "XAUUSD", "15m")
    with factory.begin() as session:
        if session.get(WorkspaceFeedState, key) is None:
            session.add(WorkspaceFeedState(workspace_id=key[0], symbol=key[1], timeframe=key[2]))
    with factory.begin() as locker:
        assert locker.get(WorkspaceFeedState, key, with_for_update=True)
        api = SimpleNamespace(_mode="demo", candle_limit=1000)
        assert exness_feed.sync_page(api, "15m") == {"status": "busy", "frame": "15m"}


@pytest.mark.parametrize("switch", ["false", "", "TRUE"])
def test_start_disabled_never_connects(monkeypatch, switch):
    monkeypatch.setenv("EXNESS_MIRROR_ENABLED", switch)
    monkeypatch.setattr(mirror, "connect_exness", lambda *args, **kwargs: pytest.fail("network"))
    assert mirror.start(threading.Event(), mirror.MirrorState()) is None


@pytest.mark.parametrize("live_id,demo", [("same", ("key", "private", "same", "url")),
                                          ("different", ("", "private", "demo", "url"))])
def test_start_rejects_shared_account_and_missing_demo(monkeypatch, live_id, demo):
    monkeypatch.setenv("EXNESS_MIRROR_ENABLED", "true")
    monkeypatch.setenv("EXNESS_LIVE_API_KEY", "key")
    monkeypatch.setenv("EXNESS_LIVE_PRIVATE_KEY", "private")
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", live_id)
    monkeypatch.setattr(mirror, "active_credentials", lambda _: demo)
    monkeypatch.setattr(mirror, "data_enabled", lambda: True)
    monkeypatch.setattr(mirror, "connect_exness", lambda *args, **kwargs: pytest.fail("network"))
    assert mirror.start(threading.Event(), mirror.MirrorState()) is None


@pytest.mark.parametrize("mode,broker_mode,broker_id", [("real", True, "123"), ("demo", True, "456")])
def test_connect_rejects_identity_and_closes(monkeypatch, mode, broker_mode, broker_id):
    closed = []
    api = SimpleNamespace(_mode=mode, account_id="123", client=SimpleNamespace(close=lambda: closed.append(True)),
                          account=lambda: {"is_demo": broker_mode, "account_id": broker_id})
    monkeypatch.setattr(mirror, "connect_exness", lambda target, manage_only: api)
    monkeypatch.setattr(mirror, "active_account_id", lambda target: "123")
    with pytest.raises(mirror.ExnessError):
        mirror.connect(mode)
    assert closed == [True]


@pytest.mark.parametrize("target", ["demo", "real"])
def test_connect_verifies_target_and_sets_spacing(monkeypatch, target):
    api = SimpleNamespace(_mode=target, account_id="123", request_interval=1,
                          client=SimpleNamespace(close=lambda: pytest.fail("closed")),
                          account=lambda: {"is_demo": target == "demo", "account_id": "123"})
    calls = []
    monkeypatch.setattr(mirror.time, "monotonic", lambda: 100)
    monkeypatch.setattr(mirror, "connect_exness", lambda mode, **kwargs: calls.append((mode, kwargs)) or api)
    monkeypatch.setattr(mirror, "active_account_id", lambda mode: "123")
    assert mirror.connect(target) is api
    assert (api.request_interval, api.next_request) == (5, 105)
    assert calls == [(target, {"manage_only": True})]


@pytest.mark.parametrize("status", [401, 403, 429])
def test_primary_account_sync_blocks_mirror(monkeypatch, status):
    monkeypatch.setattr(worker.time, "monotonic", lambda: 100)
    error = mirror.ExnessError("private", 15, rate_limited=status == 429, account_blocked=status != 429,
                               status_code=status)
    monkeypatch.setattr(worker, "verify_and_sync_account", lambda api: (_ for _ in ()).throw(error))
    monkeypatch.setattr(worker, "record_error", lambda *args: None)
    state = mirror.MirrorState()
    assert worker.run_account_sync(SimpleNamespace(account_id="123"), state) == 115
    assert state.blocked_until == 700


@pytest.mark.parametrize("status", [401, 403, 429])
def test_primary_feed_blocks_mirror(monkeypatch, status):
    class Stop:
        stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, seconds):
            self.stopped = True

    state = mirror.MirrorState()
    api = SimpleNamespace(_mode="demo", account_id="123", available_instruments={"XAUUSD"},
                          account=lambda: {"is_demo": True, "account_id": "123"},
                          client=SimpleNamespace(close=lambda: None))
    error = mirror.ExnessError("unavailable", 10, status_code=status, rate_limited=status == 429,
                               account_blocked=status != 429)
    monkeypatch.setattr(worker.threading, "Event", Stop)
    monkeypatch.setattr(worker, "MirrorState", lambda: state)
    monkeypatch.setattr(worker, "start", lambda *args: None)
    monkeypatch.setattr(worker.signal, "signal", lambda *args: None)
    monkeypatch.setattr(worker, "validate_mode", lambda: None)
    monkeypatch.setattr(worker, "active_mode", lambda: "demo")
    monkeypatch.setattr(worker, "active_account_id", lambda mode: "123")
    monkeypatch.setattr(worker, "data_enabled", lambda: True)
    monkeypatch.setattr(worker, "configured_symbols", lambda: ["XAUUSD"])
    monkeypatch.setattr(worker, "worker_heartbeat", lambda *args, **kwargs: None)
    monkeypatch.setattr(worker, "connect_exness", lambda mode: api)
    monkeypatch.setattr(worker, "feed_retry_delay", lambda *args, **kwargs: 0)
    monkeypatch.setattr(worker, "record_connection_failure", lambda *args, **kwargs: None)
    monkeypatch.setattr(worker, "sync_specs", lambda *args, **kwargs: (_ for _ in ()).throw(error))
    monkeypatch.setattr(worker.time, "monotonic", lambda: 100)
    worker.main()
    assert state.blocked_until >= 700


def test_snapshot_preserves_enabled_and_resets_stop_capability(monkeypatch):
    monkeypatch.setattr(mirror.time, "time", lambda: 1000)
    monkeypatch.setattr(mirror, "active_mode", lambda session=None: "demo")
    with Session.begin() as session:
        session.add(ExnessExecutionState(account="123", enabled=True, started_at=1,
                                         snapshot={"verified_at": 1, "stop_management_available": True}))
    api = SimpleNamespace(account_id="123", get=lambda _: {"account_state": {}})
    assert mirror.sync_snapshot(api, "real")
    with Session() as session:
        row = session.get(ExnessExecutionState, "123")
        assert row.enabled is True
        assert row.snapshot["stop_management_available"] is False


def test_snapshot_drops_result_after_switch(monkeypatch):
    mode = ["demo"]
    monkeypatch.setattr(mirror.time, "time", lambda: 1000)
    monkeypatch.setattr(mirror, "active_mode", lambda session=None: mode[0])

    def get(_path):
        mode[0] = "real"
        return {"account_state": {}}

    assert not mirror.sync_snapshot(SimpleNamespace(account_id="123", get=get), "real")
    with Session() as session:
        assert "broker" not in session.get(ExnessExecutionState, "123").snapshot


@pytest.mark.parametrize("returned_to_demo", [False, True])
def test_snapshot_never_overwrites_primary_verification(monkeypatch, returned_to_demo):
    mode = ["demo"]
    monkeypatch.setattr(mirror.time, "time", lambda: 1000)
    monkeypatch.setattr(mirror, "active_mode", lambda session=None: mode[0])

    def get(_path):
        mode[0] = "real"
        with Session.begin() as session:
            session.add(ExnessExecutionState(account="123", enabled=True, started_at=1,
                                             snapshot={"verified_at": 1001, "broker": {"primary": True},
                                                       "stop_management_available": True}))
        if returned_to_demo:
            mode[0] = "demo"
        return {"account_state": {}}

    assert not mirror.sync_snapshot(SimpleNamespace(account_id="123", get=get), "real")
    with Session() as session:
        assert session.get(ExnessExecutionState, "123").snapshot["broker"] == {"primary": True}


def test_pause_does_not_wait_for_mirror(monkeypatch):
    state = mirror.MirrorState()
    entered, release = threading.Event(), threading.Event()
    stop = threading.Event()
    state.idle.set()
    def get(_path):
        entered.set()
        assert release.wait(2)
        return {"account_state": {}}
    api = SimpleNamespace(account_id="123", next_request=0, get=get, client=SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(mirror, "active_mode", lambda session=None: "demo")
    monkeypatch.setattr(mirror, "may_start", lambda *_: True)
    monkeypatch.setattr(mirror, "primary_cooldown", lambda *_: False)
    monkeypatch.setattr(mirror, "connect", lambda _: api)
    monkeypatch.setattr(mirror, "jobs", lambda *_: ([], []))
    thread = threading.Thread(target=mirror.run, args=(stop, state), daemon=True)
    thread.start()
    assert entered.wait(1)
    started = time.monotonic()
    worker.pause(stop, state, 0.03)
    assert time.monotonic() - started < 0.5
    assert not state.idle.is_set()
    stop.set()
    release.set()
    thread.join(1)
    assert not thread.is_alive()


def test_loop_prioritizes_snapshot_and_rotates_jobs(monkeypatch):
    clock = [1000.0]
    actions = []

    class Stop:
        def is_set(self):
            return len(actions) >= 30

        def wait(self, seconds):
            clock[0] += seconds

    api = SimpleNamespace(next_request=1000.0, client=SimpleNamespace(close=lambda: None))

    def request(name):
        actions.append((name, clock[0]))
        api.next_request = clock[0] + 5

    monkeypatch.setattr(mirror.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(mirror, "active_mode", lambda: "demo")
    monkeypatch.setattr(mirror, "may_start", lambda stop, state: True)
    monkeypatch.setattr(mirror, "connect", lambda target: api)
    monkeypatch.setattr(mirror, "feed_retry_delay", lambda *args, **kwargs: 0)
    monkeypatch.setattr(mirror, "sync_snapshot", lambda api, target: request("snapshot"))
    monkeypatch.setattr(mirror, "jobs", lambda api, target: (
        [(symbol, lambda symbol=symbol: request(symbol)) for symbol in ("A", "B")],
        [(symbol, lambda symbol=symbol: request("history-" + symbol)) for symbol in ("A", "B")],
    ))
    mirror.run(Stop(), mirror.MirrorState())
    assert {name for name, _ in actions} == {"snapshot", "A", "B", "history-A", "history-B"}
    snapshots = [stamp for name, stamp in actions if name == "snapshot"]
    assert len(snapshots) >= 2
    assert all(second - first == 60 for first, second in zip(snapshots, snapshots[1:]))
    assert all(second[1] - first[1] >= 5 for first, second in zip(actions, actions[1:]))


def test_quiet_loop_waits_without_delaying_snapshot(monkeypatch):
    clock, snapshots, waits = [1000.0], [], []
    api = SimpleNamespace(next_request=0, client=SimpleNamespace(close=lambda: None))

    class Stop:
        def is_set(self):
            return len(snapshots) == 3

        def wait(self, seconds):
            waits.append(seconds)
            clock[0] += seconds

    def snapshot(api, target):
        snapshots.append(clock[0])
        api.next_request = clock[0] + 5

    monkeypatch.setattr(mirror.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(mirror, "active_mode", lambda: "demo")
    monkeypatch.setattr(mirror, "may_start", lambda stop, state: True)
    monkeypatch.setattr(mirror, "connect", lambda target: api)
    monkeypatch.setattr(mirror, "feed_retry_delay", lambda *args, **kwargs: 0)
    monkeypatch.setattr(mirror, "sync_snapshot", snapshot)
    monkeypatch.setattr(mirror, "jobs", lambda api, target: ([('X', lambda: None)], []))
    mirror.run(Stop(), mirror.MirrorState())
    assert snapshots == [1000, 1060, 1120]
    assert 10 in waits


@pytest.mark.parametrize("target,workspace", [("demo", exness_feed.WORKSPACE),
                                                ("real", exness_feed.LIVE_WORKSPACE)])
def test_jobs_use_account_workspace_and_history_depth(monkeypatch, target, workspace):
    calls = []
    monkeypatch.setattr(mirror, "configured_symbols", lambda: ["XAUUSD", "EURUSD", "GBPUSD"])
    monkeypatch.setattr(mirror, "sync_page", lambda api, frame, **kwargs: calls.append(("page", frame, kwargs)))
    monkeypatch.setattr(mirror, "sync_specs", lambda api, **kwargs: calls.append(("spec", None, kwargs)))
    monkeypatch.setattr(mirror, "recheck_h4_gaps", lambda api, **kwargs: calls.append(("gap", None, kwargs)))
    api = SimpleNamespace(available_instruments={"XAUUSD", "EURUSD"})
    candles, background = mirror.jobs(api, target)
    for _, job in candles + background:
        job()
    assert {symbol for symbol, _ in candles} == {"XAUUSD", "EURUSD"}
    assert len(candles) == 6 and len(background) == 10
    for kind, frame, arguments in calls:
        if kind != "spec":
            assert arguments["workspace_id"] == workspace
        if kind == "gap":
            assert arguments["max_checks"] == 1
        if kind == "page" and arguments.get("older"):
            assert arguments["days"] == (365 if frame == "4h" else 90)


def test_loop_switch_while_waiting_closes_old_connection(monkeypatch):
    clock, mode, connections, calls = [0.0], ["demo"], [], []

    class Stop:
        stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, seconds):
            clock[0] += seconds
            if len(connections) == 1:
                mode[0] = "real"

    stop = Stop()

    def connect(target):
        connection = SimpleNamespace(next_request=clock[0] + 5, closed=False)
        connection.client = SimpleNamespace(close=lambda: setattr(connection, "closed", True))
        connections.append((target, connection))
        return connection

    def snapshot(api, target):
        calls.append(target)
        stop.stopped = True

    monkeypatch.setattr(mirror.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(mirror, "active_mode", lambda: mode[0])
    monkeypatch.setattr(mirror, "may_start", lambda stop, state: True)
    monkeypatch.setattr(mirror, "connect", connect)
    monkeypatch.setattr(mirror, "jobs", lambda api, target: ([], []))
    monkeypatch.setattr(mirror, "sync_snapshot", snapshot)
    mirror.run(stop, mirror.MirrorState())
    assert [target for target, _ in connections] == ["real", "demo"]
    assert all(api.closed for _, api in connections)
    assert calls == ["demo"]


@pytest.mark.parametrize("selected,target,workspace", [("demo", "real", exness_feed.LIVE_WORKSPACE),
                                                        ("real", "demo", exness_feed.WORKSPACE)])
def test_loop_writes_snapshot_and_candles_to_target(monkeypatch, selected, target, workspace):
    from backend.app.db import WorkspaceCandle

    clock, calls = [1000.0], []

    class Stop:
        def is_set(self):
            return bool(calls)

        def wait(self, seconds):
            clock[0] += seconds

    api = SimpleNamespace(_mode=target, account_id="123", available_instruments={"XAUUSD"}, candle_limit=1000,
                          request_interval=5, next_request=1000.0, client=SimpleNamespace(close=lambda: None))

    def get(_path):
        api.next_request = clock[0] + 5
        return {"account_state": {"equity": "42"}}

    def candles(symbol, code, start, end, now=None):
        api.next_request = clock[0] + 5
        calls.append((symbol, code))
        stamp = end - {"M15": 900, "H1": 3600, "H4": 14400}[code]
        bar = {"open": 4, "high": 5, "low": 3, "close": 4}
        return [{"time": datetime.fromtimestamp(stamp, timezone.utc).isoformat(), "bid": bar, "ask": bar}]

    api.get, api.candles = get, candles
    monkeypatch.setattr(mirror.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(mirror, "active_mode", lambda session=None: selected)
    monkeypatch.setattr(mirror, "may_start", lambda stop, state: True)
    monkeypatch.setattr(mirror, "connect", lambda mode: api)
    monkeypatch.setattr(mirror, "configured_symbols", lambda: ["XAUUSD"])
    mirror.run(Stop(), mirror.MirrorState())
    with Session() as session:
        assert session.get(ExnessExecutionState, "123").snapshot["account_mode"] == target
        assert session.query(WorkspaceCandle).filter_by(workspace_id=workspace, symbol="XAUUSD").count() == 2


@pytest.mark.parametrize("status", [401, 403, 429, None])
def test_mirror_errors_backoff_and_log_sanitized(monkeypatch, caplog, status):
    clock, delays, attempts = [0.0], [], []

    class Stop:
        def is_set(self):
            return len(attempts) == 6

        def wait(self, seconds):
            clock[0] += max(seconds, 1)

    def connect(_target):
        attempts.append(clock[0])
        if status is None:
            raise TimeoutError("secret 123")
        raise mirror.ExnessError("secret 123", 1, status_code=status, rate_limited=status == 429,
                                 account_blocked=status in (401, 403))

    monkeypatch.setattr(mirror.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(mirror, "active_mode", lambda: "demo")
    monkeypatch.setattr(mirror, "may_start", lambda stop, state: True)
    monkeypatch.setattr(mirror, "connect", connect)
    monkeypatch.setattr(mirror, "record_connection_failure", lambda delay, **kwargs: delays.append((delay, kwargs)))
    mirror.run(Stop(), mirror.MirrorState())
    assert [second - first for first, second in zip(attempts, attempts[1:])] == [60, 120, 240, 480, 900]
    assert [delay for delay, _ in delays] == ([] if status is None else [60, 120, 240, 480, 900, 900])
    assert all(item["workspace_id"] == exness_feed.LIVE_WORKSPACE for _, item in delays)
    assert "secret" not in caplog.text and "123" not in caplog.text


@pytest.mark.parametrize("status", [401, 403, 429, None])
def test_mirror_error_does_not_change_primary_feed(monkeypatch, status):
    finished = [False]
    with Session.begin() as session:
        primary = session.get(WorkspaceFeedState, (exness_feed.WORKSPACE, "XAUUSD", "15m"))
        primary.error = "primary"
        primary.retry_at = None

    class Stop:
        def is_set(self):
            return finished[0]

        def wait(self, _seconds):
            finished[0] = True

    def connect(_target):
        if status is None:
            raise TimeoutError()
        raise mirror.ExnessError("unavailable", 1, status_code=status, rate_limited=status == 429,
                                 account_blocked=status in (401, 403))

    monkeypatch.setattr(mirror, "active_mode", lambda: "demo")
    monkeypatch.setattr(mirror, "may_start", lambda stop, state: True)
    monkeypatch.setattr(mirror, "connect", connect)
    mirror.run(Stop(), mirror.MirrorState())
    with Session() as session:
        primary = session.get(WorkspaceFeedState, (exness_feed.WORKSPACE, "XAUUSD", "15m"))
        assert primary.error == "primary" and primary.retry_at is None


def test_connect_timeouts_do_not_delay_selected_live_feed(monkeypatch):
    clock, attempts = [0.0], []

    class Stop:
        def is_set(self):
            return len(attempts) == 5

        def wait(self, seconds):
            clock[0] += max(1, seconds)

    def connect(target):
        attempts.append(target)
        raise TimeoutError()

    with Session.begin() as session:
        session.query(WorkspaceFeedState).filter_by(workspace_id=exness_feed.LIVE_WORKSPACE).delete()
    monkeypatch.setattr(mirror.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(mirror, "active_mode", lambda: "demo")
    monkeypatch.setattr(mirror, "may_start", lambda stop, state: True)
    monkeypatch.setattr(mirror, "connect", connect)
    mirror.run(Stop(), mirror.MirrorState())
    assert attempts == ["real"] * 5
    with Session() as session:
        rows = session.query(WorkspaceFeedState).filter_by(workspace_id=exness_feed.LIVE_WORKSPACE).all()
        assert all(row.retry_at is None for row in rows)
    assert exness_feed.feed_retry_delay("XAUUSD", workspace_id=exness_feed.LIVE_WORKSPACE) == 0

    class WorkerStop:
        stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, seconds):
            self.stopped = True

    stop = WorkerStop()
    state = mirror.MirrorState()
    connections = []
    api = SimpleNamespace(_mode="real", account_id="live", available_instruments=set(),
                          account=lambda: {"is_demo": False, "account_id": "live"},
                          client=SimpleNamespace(close=lambda: None))

    def connect_primary(mode):
        connections.append(mode)
        stop.stopped = True
        return api

    monkeypatch.setattr(worker.threading, "Event", lambda: stop)
    monkeypatch.setattr(worker, "MirrorState", lambda: state)
    monkeypatch.setattr(worker, "start", lambda *args: None)
    monkeypatch.setattr(worker.signal, "signal", lambda *args: None)
    monkeypatch.setattr(worker, "validate_mode", lambda: None)
    monkeypatch.setattr(worker, "active_mode", lambda: "real")
    monkeypatch.setattr(worker, "active_account_id", lambda mode: "live")
    monkeypatch.setattr(worker, "data_enabled", lambda: True)
    monkeypatch.setattr(worker, "configured_symbols", lambda: ["XAUUSD"])
    monkeypatch.setattr(worker, "worker_heartbeat", lambda *args, **kwargs: None)
    monkeypatch.setattr(worker, "connect_exness", connect_primary)
    worker.main()
    assert connections == ["real"]


@pytest.mark.parametrize("target", ["demo", "real"])
def test_snapshot_transport_is_get_only_and_keeps_controls(monkeypatch, target):
    methods = []

    def respond(request):
        methods.append(request.method)
        assert request.method == "GET"
        return httpx.Response(200, json={"account_state": {"equity": "42"}, "positions": [], "orders": []})

    monkeypatch.setattr(mirror.time, "time", lambda: 1000)
    monkeypatch.setattr(mirror, "active_mode", lambda session=None: "demo" if target == "real" else "real")
    with Session() as session:
        before = [(row.environment, row.enabled, row.mode) for row in session.query(RuntimeControl).all()]
    client = httpx.Client(transport=httpx.MockTransport(respond))
    api = ExnessReadOnly("fake-key", "00" * 32, "123", "https://api.exness.com", client=client)
    try:
        assert mirror.sync_snapshot(api, target)
    finally:
        client.close()
    with Session() as session:
        assert session.get(ExnessExecutionState, "123").snapshot["account_mode"] == target
        assert [(row.environment, row.enabled, row.mode) for row in session.query(RuntimeControl).all()] == before
    assert methods == ["GET"]


@pytest.mark.skipif(not os.getenv("RW_PG_URL"), reason="RW_PG_URL not set")
def test_postgres_snapshot_beat_and_error_preserve_fields(pg, monkeypatch):
    engine, _, _ = pg
    factory = sessionmaker(engine)
    monkeypatch.setattr(mirror, "Session", factory)
    monkeypatch.setattr(exness_execution, "Session", factory)
    monkeypatch.setattr(mirror, "active_mode", lambda session=None: "demo")
    monkeypatch.setattr(mirror.time, "time", lambda: 1000)
    exness_execution.beat("123", 1, is_live=True)
    locked, release = threading.Event(), threading.Event()
    original = mirror._locked_account_state

    def lock(session, account, now, *, is_live):
        result = original(session, account, now, is_live=is_live)
        locked.set()
        assert release.wait(10)
        return result

    monkeypatch.setattr(mirror, "_locked_account_state", lock)
    api = SimpleNamespace(account_id="123", get=lambda _: {"account_state": {"equity": "42"}})
    with ThreadPoolExecutor(max_workers=3) as pool:
        snapshot = pool.submit(mirror.sync_snapshot, api, "real")
        try:
            assert locked.wait(10)
            beat = pool.submit(exness_execution.beat, "123", 1001, is_live=True)
            error = pool.submit(exness_execution.record_error, "123", ValueError("secret"), 1001)
        finally:
            release.set()
        assert snapshot.result(timeout=10)
        beat.result(timeout=10)
        error.result(timeout=10)
    with factory() as session:
        result = session.get(ExnessExecutionState, "123").snapshot
        assert result["broker"]["account_state"]["equity"] == "42"
        assert result["heartbeat"] == 1001
        assert result["error"] == "ValueError"


@pytest.mark.skipif(not os.getenv("RW_PG_URL"), reason="RW_PG_URL not set")
def test_postgres_error_during_first_snapshot_insert(pg, monkeypatch):
    engine, _, _ = pg
    factory = sessionmaker(engine)
    monkeypatch.setattr(mirror, "Session", factory)
    monkeypatch.setattr(exness_execution, "Session", factory)
    monkeypatch.setattr(mirror, "active_mode", lambda session=None: "demo")
    monkeypatch.setattr(mirror.time, "time", lambda: 1000)
    locked, release = threading.Event(), threading.Event()
    original = mirror._locked_account_state

    def lock(session, account, now, *, is_live):
        result = original(session, account, now, is_live=is_live)
        locked.set()
        assert release.wait(10)
        return result

    monkeypatch.setattr(mirror, "_locked_account_state", lock)
    api = SimpleNamespace(account_id="new-account", get=lambda _: {"account_state": {}})

    started = threading.Event()

    def beat_then_error():
        started.set()
        exness_execution.beat("new-account", 1001, is_live=True)
        exness_execution.record_error("new-account", ValueError("failure"), 1001)

    with ThreadPoolExecutor(max_workers=2) as pool:
        snapshot = pool.submit(mirror.sync_snapshot, api, "real")
        try:
            assert locked.wait(10)
            error = pool.submit(beat_then_error)
            assert started.wait(10)
            with pytest.raises(TimeoutError):
                error.result(timeout=0.2)
        finally:
            release.set()
        assert snapshot.result(timeout=10)
        error.result(timeout=10)
    with factory() as session:
        result = session.get(ExnessExecutionState, "new-account").snapshot
        assert result["broker"] == {"account_state": {}}
        assert result["heartbeat"] == 1001
        assert result["error"] == "ValueError"

@pytest.mark.parametrize("target", ["demo", "real"])
def test_mirror_pipeline_uses_only_get_transport(monkeypatch, target):
    from backend.app import exness_gaps, forex_costs
    from backend.app.db import RiskHaltState, WorkspaceCandle
    methods, paths = [], []
    monkeypatch.setenv("EXNESS_LIVE_ACCOUNT_ID", "123")
    monkeypatch.setattr(mirror, "active_account_id", lambda *_: "123")
    monkeypatch.setattr(mirror, "active_mode", lambda session=None: "demo" if target == "real" else "real")
    monkeypatch.setattr(exness_gaps, "regular_session_gap", lambda *args, **kwargs: False)
    monkeypatch.setattr("backend.app.exness.time.sleep", lambda *_: None)
    def respond(request):
        methods.append(request.method)
        paths.append(request.url.path)
        if request.url.path.endswith("/account"):
            data = {"account_id": "123", "is_demo": target == "demo", "settings": {"currency": "USD", "leverage": "2000"}}
        elif request.url.path.endswith("/access-point"):
            data = {"access_point": "https://api.exness.com"}
        elif request.url.path.endswith("/limits"):
            rate = {"window_seconds": 1, "limit": 1}
            data = {"limits": {"rest": {"global_account_rate": rate, "methods": [{
                "api_operation_id": "getCandleHistory", "limits": {"max_candles_per_request": 1000}, "rate_limit": rate,
            }]}}}
        elif request.url.path.endswith("/instruments"):
            data = {"instruments": ["XAUUSD"]}
        elif request.url.path.endswith("/conditions"):
            data = {"instrument": "XAUUSD", "contract_size": "100", "volume_min": "0.01", "volume_max": "100", "volume_step": "0.01", "point_digits": 3}
        elif request.url.path.endswith("/candles"):
            data = {"candles": []}
        else:
            data = {"account_state": {}, "positions": [], "orders": []}
        return httpx.Response(200, json=data)
    client = httpx.Client(transport=httpx.MockTransport(respond))
    api = ExnessReadOnly("fake", "00" * 32, "123", "https://api.exness.com", client=client)
    api._mode, api.candle_limit = target, 1000
    monkeypatch.setattr(exness_feed.ExnessReadOnly, "from_env", lambda mode=None: api)
    workspace = exness_feed.workspace_for_mode(target)
    with Session() as session:
        before = [(row.environment, row.enabled, row.mode) for row in session.query(RuntimeControl).all()]
        halt = session.get(RiskHaltState, 1)
        before_halt = (halt.halted, halt.reason)
    try:
        assert mirror.connect(target) is api
        exness_feed.sync_page(api, "15m", now=200000, symbol="XAUUSD", live_first=True, workspace_id=workspace)
        forex_costs.sync_specs(api, now=200000, symbol="XAUUSD")
        with Session.begin() as session:
            for stamp in (14400, 43200):
                session.add(WorkspaceCandle(workspace_id=workspace, symbol="XAUUSD", timeframe="4h", price_type="bid",
                                            time=stamp, open=1, high=1, low=1, close=1))
        assert exness_gaps.recheck_h4_gaps(api, now=200000, symbol="XAUUSD", max_checks=1, workspace_id=workspace)
        assert mirror.sync_snapshot(api, target)
    finally:
        client.close()
    with Session() as session:
        assert [(row.environment, row.enabled, row.mode) for row in session.query(RuntimeControl).all()] == before
        halt = session.get(RiskHaltState, 1)
        assert (halt.halted, halt.reason) == before_halt
    assert methods and set(methods) == {"GET"}
    assert any(path.endswith("/account") for path in paths)
    assert any(path.endswith("/conditions") for path in paths)
    assert sum(path.endswith("/candles") for path in paths) >= 2
    assert any(path.endswith("/snapshot") for path in paths)
