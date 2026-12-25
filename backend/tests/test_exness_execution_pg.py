import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import sessionmaker

from backend.app import exness_execution as execution
from backend.app.db import ExnessExecutionState

pytest_plugins = ("backend.tests.test_runner_pg",)
pytestmark = pytest.mark.skipif(not os.getenv("RW_PG_URL"), reason="RW_PG_URL not set")


def test_snapshot_updates_while_history_request_is_in_flight(pg, monkeypatch):
    engine, _, _ = pg
    session_factory = sessionmaker(engine)
    monkeypatch.setattr(execution, "Session", session_factory)
    monkeypatch.setattr(execution, "live_mode", lambda: False)
    request_started, continue_request = Event(), Event()

    def history(*_args):
        request_started.set()
        assert continue_request.wait(10)
        return iter(())

    monkeypatch.setattr(execution, "history", history)
    execution.beat("test-account", now=100000)
    with ThreadPoolExecutor(max_workers=2) as pool:
        syncing = pool.submit(execution.sync_deals, SimpleNamespace(account_id="test-account"), 100001)
        try:
            assert request_started.wait(10)
            update = pool.submit(execution.record_error, "test-account", ValueError("test"), 100001)
            update.result(timeout=5)
        finally:
            continue_request.set()
        syncing.result(timeout=10)
    with session_factory() as session:
        snapshot = session.get(ExnessExecutionState, "test-account").snapshot
    assert snapshot["error"] == "ValueError"
    assert snapshot["history_until"] == 100000
