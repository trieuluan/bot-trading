from datetime import datetime, timedelta, timezone
import json
import logging
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.db import MarketCandle, PaperWallet, Session, WorkspaceCandle, WorkspaceFeedState
from backend.app.exness import ExnessError, ExnessReadOnly
from backend.app.exness_feed import (
    FRAMES,
    LIVE_WORKSPACE,
    WORKSPACE,
    connect_exness,
    feed_retry_delay,
    feed_summary,
    normalize_rows,
    record_connection_failure,
    sync_page,
    worker_heartbeat,
)
from backend.app.main import app

NOW = 1791892800


def candle(timestamp, price=4000):
    return {"time": datetime.fromtimestamp(timestamp, timezone.utc).isoformat(), "volume": 12,
            "bid": {"open": price, "high": price + 2, "low": price - 1, "close": price + 1},
            "ask": {"open": price + 1, "high": price + 3, "low": price, "close": price + 2}}


class FakeApi:
    candle_limit = 1000

    def __init__(self, rows=None, error=None):
        self.rows = rows
        self.error = error
        self.calls = []

    def candles(self, symbol, code, start, end, now=None):
        self.calls.append((symbol, code, start, end))
        if self.error:
            raise self.error
        if self.rows is not None:
            return self.rows
        from backend.app.exness_feed import HISTORY_FRAMES
        step = next(s for c, s in HISTORY_FRAMES.values() if c == code)
        return [candle(stamp) for stamp in range(start, end, step)]


def test_feed_workspaces_keep_candles_and_retry_separate():
    sync_page(FakeApi(rows=[candle(NOW - 900, 4000)]), "15m", days=1, now=NOW)
    sync_page(FakeApi(rows=[candle(NOW - 900, 4100)]), "15m", days=1, now=NOW,
              workspace_id=LIVE_WORKSPACE)
    record_connection_failure(60, workspace_id=LIVE_WORKSPACE)
    with Session() as session:
        demo = session.get(WorkspaceCandle, (WORKSPACE, "XAUUSD", "15m", "bid", NOW - 900))
        live = session.get(WorkspaceCandle, (LIVE_WORKSPACE, "XAUUSD", "15m", "bid", NOW - 900))
        assert (demo.open, live.open) == (4000, 4100)
        assert session.get(WorkspaceFeedState, (WORKSPACE, "XAUUSD", "15m")).retry_at is None
        assert session.get(WorkspaceFeedState, (LIVE_WORKSPACE, "XAUUSD", "15m")).retry_at is not None
    assert feed_summary(workspace_id=LIVE_WORKSPACE)[0]["bars_per_side"] == 1


@pytest.mark.parametrize("mode,workspace", [("real", WORKSPACE), ("demo", LIVE_WORKSPACE), ("invalid", WORKSPACE)])
def test_feed_rejects_account_workspace_mismatch_before_io(mode, workspace):
    from backend.app.exness_feed import sync_active_m1

    api = FakeApi()
    api._mode = mode
    with Session() as session:
        before = [(row.workspace_id, row.symbol, row.timeframe, row.retry_at, row.error)
                  for row in session.query(WorkspaceFeedState).all()]
    with pytest.raises(ExnessError, match="workspace mismatch"):
        sync_page(api, "15m", now=NOW, workspace_id=workspace)
    with pytest.raises(ExnessError, match="workspace mismatch"):
        sync_active_m1(api, "XAUUSD", NOW - 60, now=NOW, workspace_id=workspace)
    if mode == "real":
        with pytest.raises(ExnessError, match="workspace mismatch"):
            sync_page(api, "15m", now=NOW)
        with pytest.raises(ExnessError, match="workspace mismatch"):
            sync_active_m1(api, "XAUUSD", NOW - 60, now=NOW)
    assert not api.calls
    with Session() as session:
        assert session.query(WorkspaceCandle).count() == 0
        assert [(row.workspace_id, row.symbol, row.timeframe, row.retry_at, row.error)
                for row in session.query(WorkspaceFeedState).all()] == before


def test_gap_rechecks_reject_live_client_with_demo_workspace():
    from backend.app.exness_gaps import recheck_gap, recheck_h4_gaps

    api = FakeApi()
    api._mode = "real"
    with pytest.raises(ExnessError, match="workspace mismatch"):
        recheck_gap(api, now=NOW)
    with pytest.raises(ExnessError, match="workspace mismatch"):
        recheck_h4_gaps(api, now=NOW)
    assert not api.calls


@pytest.mark.parametrize("mode,workspace", [("demo", WORKSPACE), ("real", LIVE_WORKSPACE)])
def test_feed_cli_uses_connection_workspace(monkeypatch, mode, workspace):
    from types import SimpleNamespace

    from backend.app import exness_feed

    closed = []
    api = SimpleNamespace(_mode=mode, client=SimpleNamespace(close=lambda: closed.append(True)))
    calls = []
    monkeypatch.setattr("sys.argv", ["exness_feed"])
    monkeypatch.setattr(exness_feed, "active_mode", lambda: mode)
    monkeypatch.setattr(exness_feed, "connect_exness", lambda requested: api if requested == mode else None)
    monkeypatch.setattr(exness_feed, "sync_page", lambda *args, **kwargs: calls.append(kwargs["workspace_id"]) or {"status": "current"})
    monkeypatch.setattr(exness_feed, "feed_summary", lambda **kwargs: calls.append(kwargs["workspace_id"]) or [])
    exness_feed.main()
    assert calls == [workspace] * (len(FRAMES) + 1)
    assert closed == [True]


def test_h4_first_write_observation_and_overlap(caplog):
    caplog.set_level(logging.INFO, logger="exness_feed")
    before = time.time()
    sync_page(FakeApi(), "4h", days=1, now=NOW)
    after = time.time()
    events = [json.loads(r.message[4:]) for r in caplog.records if r.name == "exness_feed" and r.message.startswith("obs ")]
    assert len(events) == 12
    assert all(before <= e["ts"] <= after and e["close"] == e["time"] + 14400 for e in events)
    caplog.clear()
    sync_page(FakeApi(rows=[candle(NOW - 14400)]), "4h", days=1, now=NOW + 14400)
    assert not [r for r in caplog.records if r.name == "exness_feed" and r.message.startswith("obs ")]
    sync_page(FakeApi(), "1h", days=1, now=NOW)
    assert not [r for r in caplog.records if r.name == "exness_feed" and r.message.startswith("obs ")]


def test_feed_observation_failure_is_isolated(monkeypatch):
    from sqlalchemy import event
    from backend.app import exness_feed
    from backend.app.db import engine

    def fail_select(conn, cursor, statement, parameters, context, executemany):
        if "workspace_candles.price_type" in statement and statement.lstrip().upper().startswith("SELECT"):
            raise RuntimeError("observation failed")

    event.listen(engine, "before_cursor_execute", fail_select)
    try:
        assert sync_page(FakeApi(), "4h", days=1, now=NOW)["status"] == "current"
    finally:
        event.remove(engine, "before_cursor_execute", fail_select)
    with Session() as session:
        assert session.query(WorkspaceCandle).count() == 12
    monkeypatch.setattr(exness_feed.log, "info", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("log failed")))
    assert sync_page(FakeApi(), "4h", days=1, now=NOW + 14400)["status"] == "current"


def test_backfill_atomic_pairs_and_independent_timeframes(monkeypatch):
    monkeypatch.setattr("backend.app.exness_feed.utcnow", lambda: datetime.fromtimestamp(NOW, timezone.utc))
    api = FakeApi()
    for frame in FRAMES:
        result = sync_page(api, frame, days=1, now=NOW)
        assert result["status"] == "current"
        assert result["remaining_intervals"] == 0
    with Session() as session:
        assert session.query(WorkspaceCandle).count() == 2 * (96 + 24 + 6)
        assert session.query(MarketCandle).count() == 0
        assert session.get(PaperWallet, 1).balance == 10000
        assert session.get(WorkspaceFeedState, (WORKSPACE, "XAUUSD", "15m")).checked_until == NOW
    with TestClient(app) as client:
        data = client.get("/api/workspaces/exness_forex/dashboard").json()
        assert data["market"]["bars"] == 96
        assert data["market"]["status"] == "synced"
        assert data["market"]["worker_online"] is False
        rows = client.get("/api/workspaces/exness_forex/candles?limit=1").json()["candles"]
        assert rows[0]["tick_volume"] == 12
        assert "volume" not in rows[0]


def test_empty_session_pages_advance_cursor_and_restart_resumes():
    api = FakeApi(rows=[])
    api.candle_limit = 2
    first = sync_page(api, "15m", days=1, now=NOW)
    second_api = FakeApi(rows=[])
    second_api.candle_limit = 2
    second = sync_page(second_api, "15m", days=1, now=NOW)
    assert first["remaining_intervals"] == 94
    assert second["remaining_intervals"] == 92
    assert second_api.calls[0][2] == api.calls[0][3]
    with Session() as session:
        assert session.query(WorkspaceCandle).count() == 0


def test_overlap_is_idempotent_and_updates_revised_closed_bars():
    api = FakeApi()
    sync_page(api, "15m", days=1, now=NOW)
    assert sync_page(api, "15m", days=1, now=NOW)["bars"] == 0
    assert len(api.calls) == 1
    assert sync_page(api, "15m", days=1, now=NOW + 61)["bars"] == 0
    assert len(api.calls) == 1
    correction = FakeApi(rows=[candle(NOW - 900, price=4010)])
    sync_page(correction, "15m", days=1, now=NOW + 900)
    with Session() as session:
        assert session.query(WorkspaceCandle).count() == 192
        saved = session.get(WorkspaceCandle, (WORKSPACE, "XAUUSD", "15m", "bid", NOW - 900))
        assert saved.open == 4010

@pytest.mark.parametrize("frame", FRAMES)
def test_synced_frame_waits_for_next_closed_candle(frame):
    api = FakeApi()
    sync_page(api, frame, days=1, now=NOW)
    for elapsed in (61, FRAMES[frame][1] - 1):
        assert sync_page(api, frame, days=1, now=NOW + elapsed)["bars"] == 0
    assert len(api.calls) == 1

def test_rate_limit_cooldown_covers_all_frames_after_restart():
    bad = FakeApi(error=ExnessError("Exness rate limit; waiting before retry", 120, rate_limited=True))
    with pytest.raises(ExnessError):
        sync_page(bad, "15m", days=1, now=NOW)
    restarted = FakeApi()
    for frame in FRAMES:
        assert sync_page(restarted, frame, days=1, now=NOW + 119)["status"] == "cooldown"
    assert not restarted.calls
    assert sync_page(restarted, "15m", days=1, now=NOW + 121)["status"] == "current"

def test_small_page_limit_still_advances_incremental_cursor():
    api = FakeApi()
    sync_page(api, "15m", days=1, now=NOW)
    api.candle_limit = 1
    result = sync_page(api, "15m", days=1, now=NOW + 900)
    assert result["status"] == "current"
    assert api.calls[-1][2:] == (NOW, NOW + 900)


def test_invalid_ask_rolls_back_whole_page_then_retries_from_same_boundary():
    row = candle(NOW - 86400)
    del row["ask"]["low"]
    api = FakeApi(rows=[row])
    with pytest.raises(ExnessError):
        sync_page(api, "15m", days=1, now=NOW)
    with Session() as session:
        state = session.get(WorkspaceFeedState, (WORKSPACE, "XAUUSD", "15m"))
        assert state.checked_until is None
        assert state.error
        assert session.query(WorkspaceCandle).count() == 0
    assert sync_page(api, "15m", days=1, now=NOW + 1)["status"] == "cooldown"
    assert len(api.calls) == 1
    good = FakeApi()
    sync_page(good, "15m", days=1, now=NOW + 61)
    assert good.calls[0][2] == api.calls[0][2]


def test_retry_after_survives_api_instance_restart():
    bad = FakeApi(error=ExnessError("Exness rate limit; waiting before retry", retry_after=120))
    with pytest.raises(ExnessError):
        sync_page(bad, "15m", days=1, now=NOW)
    good = FakeApi()
    assert sync_page(good, "15m", days=1, now=NOW + 119)["status"] == "cooldown"
    assert not good.calls
    assert sync_page(good, "15m", days=1, now=NOW + 121)["status"] == "current"


@pytest.mark.parametrize("kind", ["nan", "negative_volume", "float_volume", "bad_high", "crossed", "naive", "unclosed", "unaligned", "conflict"])
def test_normalizer_rejects_malformed_or_ambiguous_rows(kind):
    row = candle(NOW - 900)
    rows = [row]
    if kind == "nan":
        row["bid"]["open"] = float("nan")
    elif kind == "negative_volume":
        row["volume"] = -1
    elif kind == "float_volume":
        row["volume"] = 1.5
    elif kind == "bad_high":
        row["ask"]["high"] = 1
    elif kind == "crossed":
        row["ask"]["close"] = 3999
    elif kind == "naive":
        row["time"] = row["time"].replace("+00:00", "")
    elif kind == "unclosed":
        rows = [candle(NOW)]
    elif kind == "unaligned":
        rows = [candle(NOW - 899)]
    else:
        rows.append(candle(NOW - 900, price=4010))
    with pytest.raises(ExnessError):
        normalize_rows(rows, "15m", NOW - 1800, NOW)


def test_duplicates_deduplicate_and_missing_volume_stays_null():
    row = candle(NOW - 900)
    del row["volume"]
    normalized = normalize_rows([row, row], "15m", NOW - 1800, NOW)
    assert len(normalized) == 2
    assert all(item["tick_volume"] is None for item in normalized)


def test_http_rate_limit_sanitized_and_retry_header_used(monkeypatch):
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
        429, headers={"Retry-After": "120"}, json={"code": "DO_NOT_LEAK_RESPONSE"},
    )))
    api = ExnessReadOnly("key", "00" * 32, "123", "https://api.exness.com", client=client)
    with pytest.raises(ExnessError) as error:
        api.get("/v1/test")
    assert error.value.retry_after == 120
    assert error.value.rate_limited
    assert "DO_NOT_LEAK_RESPONSE" not in str(error.value)
    client.close()

def test_client_does_not_send_more_requests_during_rate_limit(monkeypatch):
    clock = [100.0]
    calls = []
    monkeypatch.setattr("backend.app.exness.time.monotonic", lambda: clock[0])
    def respond(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "120"})
    client = httpx.Client(transport=httpx.MockTransport(respond))
    api = ExnessReadOnly("key", "00" * 32, "123", "https://api.exness.com", client=client)
    for path in ("/v1/test", "/v1/other"):
        with pytest.raises(ExnessError) as error:
            api.get(path)
        assert error.value.rate_limited
    assert len(calls) == 1
    clock[0] += 121
    with pytest.raises(ExnessError):
        api.get("/v1/test")
    assert len(calls) == 2
    client.close()


def test_request_spacing_obeys_configured_rate(monkeypatch):
    clock = [100.0]
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr("backend.app.exness.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("backend.app.exness.time.sleep", sleep)
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})))
    api = ExnessReadOnly("key", "00" * 32, "123", "https://api.exness.com", client=client)
    api.get("/v1/test")
    api.get("/v1/test")
    assert waits == pytest.approx([0.55])
    client.close()


@pytest.mark.parametrize("fails", [False, True])
def test_slow_http_request_keeps_gap_after_completion(monkeypatch, fails):
    clock, starts = [100.0], []
    monkeypatch.setattr("backend.app.exness.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("backend.app.exness.time.sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))

    def respond(request):
        starts.append(clock[0])
        clock[0] += 2
        if fails:
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(200, json={})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        api = ExnessReadOnly("key", "00" * 32, "123", "https://api.exness.com", client=client)
        for _ in range(2):
            if fails:
                with pytest.raises(ExnessError, match="Cannot reach"):
                    api.get("/v1/test")
            else:
                api.get("/v1/test")
    assert starts == pytest.approx([100, 102.55])

def test_limits_cache_expires_isolated_from_response_and_identity(monkeypatch):
    from backend.app.exness import CONFIG_TTL
    clock, calls = [100.0], []
    monkeypatch.setattr("backend.app.exness.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("backend.app.exness.time.sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={"limits": {"rest": {"limit": 10}}})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        api = ExnessReadOnly("key", "00" * 32, "123", "https://api.exness.com", client=client)
        api.limits()["limits"]["rest"]["limit"] = 0
        assert api.limits()["limits"]["rest"]["limit"] == 10
        assert len(calls) == 1
        clock[0] += CONFIG_TTL
        api.limits()
        assert len(calls) == 2
        for attribute, value in (("account_id", "456"), ("base_url", "https://other.exness.com"), ("api_key", "other")):
            setattr(api, attribute, value)
            api.limits()
        assert len(calls) == 5

def test_connect_uses_account_specific_candle_limits(monkeypatch):
    class ConfigApi:
        request_interval = 0.55

        def __init__(self):
            self.client = httpx.Client()

        def use_access_point(self):
            pass

        def limits(self):
            return {"limits": {"rest": {"global_account_rate": {"limit": 10, "window_seconds": 1},
                    "methods": [{"api_operation_id": "getCandleHistory", "rate_limit": {"limit": 1, "window_seconds": 2},
                                 "limits": {"max_candles_per_request": 300}}]}}}

        def instruments(self):
            return {"instruments": ["XAUUSD"]}

    monkeypatch.setenv("EXNESS_ENVIRONMENT", "demo")
    monkeypatch.setenv("EXNESS_SYMBOL", "XAUUSD")
    monkeypatch.setattr(ExnessReadOnly, "from_env", ConfigApi)
    api = connect_exness()
    assert api.candle_limit == 300
    assert api.request_interval == 4.05
    api.client.close()


def test_feed_summary_never_labels_disconnected_worker_as_online():
    assert all(not row["worker_online"] for row in feed_summary())


def test_feed_summary_omits_legacy_m1_from_active_catchup_view():
    with Session.begin() as session:
        session.merge(WorkspaceFeedState(workspace_id=WORKSPACE, symbol="XAUUSD", timeframe="1m", checked_until=NOW - 3600))
    timeframes = [row["timeframe"] for row in feed_summary("XAUUSD")]
    assert "1m" not in timeframes
    assert set(timeframes).issubset(set(FRAMES))


def test_legacy_m1_retry_does_not_delay_feed(monkeypatch):
    now = datetime.fromtimestamp(NOW, timezone.utc)
    monkeypatch.setattr("backend.app.exness_feed.utcnow", lambda: now)
    with Session.begin() as session:
        session.merge(WorkspaceFeedState(workspace_id=WORKSPACE, symbol="XAUUSD", timeframe="1m",
                                         retry_at=now + timedelta(seconds=600)))
    assert feed_retry_delay("XAUUSD") == 0
    assert feed_retry_delay() == 0


@pytest.mark.parametrize("failure", ["connection", "rate_limit"])
def test_worker_updates_only_active_frames(monkeypatch, failure):
    now = datetime.fromtimestamp(NOW, timezone.utc)
    monkeypatch.setattr("backend.app.exness_feed.utcnow", lambda: now)
    with Session.begin() as session:
        session.merge(WorkspaceFeedState(workspace_id=WORKSPACE, symbol="XAUUSD", timeframe="1m",
                                         enabled=False, error="old", retry_at=now + timedelta(seconds=10)))
    worker_heartbeat(True)
    if failure == "connection":
        record_connection_failure(120)
    else:
        with pytest.raises(ExnessError):
            sync_page(FakeApi(error=ExnessError("rate limit", 120, rate_limited=True)), "15m", days=1, now=NOW)
    assert feed_retry_delay("XAUUSD") == 120
    with Session() as session:
        legacy = session.get(WorkspaceFeedState, (WORKSPACE, "XAUUSD", "1m"))
        assert legacy.enabled is False
        assert legacy.worker_heartbeat is None
        assert legacy.error == "old"
        assert legacy.retry_at.replace(tzinfo=timezone.utc) == now + timedelta(seconds=10)
        for frame in FRAMES:
            state = session.get(WorkspaceFeedState, (WORKSPACE, "XAUUSD", frame))
            assert state.enabled is True
            assert state.worker_heartbeat is not None
            assert state.retry_at.replace(tzinfo=timezone.utc) == now + timedelta(seconds=120)

def test_connection_cooldown_respects_retry_after_and_never_shortens(monkeypatch):
    monkeypatch.setattr("backend.app.exness_feed.utcnow", lambda: datetime.fromtimestamp(NOW, timezone.utc))
    record_connection_failure(120)
    assert feed_retry_delay() == 120
    record_connection_failure(60)
    assert feed_retry_delay() == 120

def test_worker_keeps_heartbeat_without_api_calls_during_cooldown(monkeypatch):
    from bot import exness_worker

    waits, heartbeats, connections = [], [], []

    class Stop:
        def is_set(self):
            return len(waits) >= 2

        def wait(self, seconds):
            waits.append(seconds)

    monkeypatch.setenv("EXNESS_DATA_ENABLED", "true")
    monkeypatch.setattr(exness_worker.threading, "Event", Stop)
    monkeypatch.setattr(exness_worker.signal, "signal", lambda *args: None)
    monkeypatch.setattr(exness_worker, "validate_mode", lambda: None)
    monkeypatch.setattr(exness_worker, "worker_heartbeat", lambda enabled, **_: heartbeats.append(enabled))
    monkeypatch.setattr(exness_worker, "feed_retry_delay", lambda *_, **__: 120)
    monkeypatch.setattr(exness_worker, "connect_exness", lambda *_: connections.append(True))
    exness_worker.main()
    assert waits == [15, 15]
    assert heartbeats == [True, True, False]
    assert connections == []

def test_recheck_gap_persists_empty_response_without_faking_closure(monkeypatch):
    from backend.app.db import WorkspaceCandle
    from backend.app.exness_gaps import gap_audits, recheck_gap
    # Seed 2 candles with a 4-hour gap mid-week
    start = 1791892800  # Wednesday
    with Session.begin() as session:
        for offset in (0, 14400):
            session.add(WorkspaceCandle(workspace_id=WORKSPACE, symbol="XAUUSD", timeframe="15m",
                                       price_type="bid", time=start + offset, open=4000, high=4001,
                                       low=3999, close=4000))
    api = FakeApi(rows=[])
    res = recheck_gap(api, now=start + 28800)
    assert res["status"] == "no_bars_returned"
    with Session() as session:
        audits = gap_audits(session)
        assert len(audits) == 1
        assert audits[0]["status"] == "no_bars_returned"


def test_recheck_m15_gap_keeps_live_data_separate():
    from backend.app.exness_gaps import gap_audits, recheck_gap

    start = NOW - 3600
    with Session.begin() as session:
        for workspace in (WORKSPACE, LIVE_WORKSPACE):
            for timestamp in (start, start + 1800):
                session.add(WorkspaceCandle(workspace_id=workspace, symbol="XAUUSD", timeframe="15m",
                                            price_type="bid", time=timestamp, open=4000, high=4001,
                                            low=3999, close=4000))
    api = FakeApi(rows=[candle(start + 900, 4100)])
    api._mode = "real"
    assert recheck_gap(api, now=NOW, workspace_id=LIVE_WORKSPACE)["status"] == "backfilled"
    with Session() as session:
        assert session.get(WorkspaceCandle, (LIVE_WORKSPACE, "XAUUSD", "15m", "bid", start + 900)).open == 4100
        assert session.get(WorkspaceCandle, (WORKSPACE, "XAUUSD", "15m", "bid", start + 900)) is None
        assert len(gap_audits(session, workspace_id=LIVE_WORKSPACE)) == 1
        assert gap_audits(session, workspace_id=WORKSPACE) == []

def test_m1_backfills_older_history_after_catching_up(monkeypatch):
    monkeypatch.setattr("backend.app.exness_feed.utcnow", lambda: datetime.fromtimestamp(NOW, timezone.utc))
    api = FakeApi()
    api.candle_limit = 600
    assert sync_page(api, "1m", days=1, now=NOW)["status"] in ("current", "backfill")
    while sync_page(api, "1m", days=1, now=NOW)["status"] == "backfill":
        pass
    with Session() as session:
        first = session.get(WorkspaceFeedState, (WORKSPACE, "XAUUSD", "1m")).started_at
    results = []
    while True:
        result = sync_page(api, "1m", days=2, now=NOW, older=True)
        results.append(result["status"])
        if result["status"] == "current":
            break
    assert "backfill_history" in results
    with Session() as session:
        state = session.get(WorkspaceFeedState, (WORKSPACE, "XAUUSD", "1m"))
        assert state.started_at == NOW // 60 * 60 - 2 * 86400 < first
        assert state.checked_until == NOW
        assert session.query(WorkspaceCandle).filter_by(timeframe="1m", price_type="bid").count() == 2 * 1440

def test_older_backfill_waits_for_live_cursor_and_rolls_back_invalid_page():
    api = FakeApi()
    api.candle_limit = 60
    sync_page(api, "1m", days=1, now=NOW)
    before_calls = len(api.calls)
    result = sync_page(api, "1m", days=30, now=NOW, older=True)
    assert result["status"] == "waiting_live_sync"
    assert len(api.calls) == before_calls
    with Session.begin() as session:
        feed = session.get(WorkspaceFeedState, (WORKSPACE, "XAUUSD", "1m"))
        feed.checked_until = NOW
        original_start = feed.started_at
    api.rows = [candle(NOW + 60)]
    with pytest.raises(ExnessError, match="candles"):
        sync_page(api, "1m", days=30, now=NOW, older=True)
    with Session() as session:
        feed = session.get(WorkspaceFeedState, (WORKSPACE, "XAUUSD", "1m"))
        assert feed.started_at == original_start
        assert feed.checked_until == NOW

def test_throttle_backoff_grows_and_caps():
    from bot.exness_worker import throttle_delay
    assert [throttle_delay(60, n) for n in (1, 2, 3, 9)] == [60, 120, 240, 900]
    assert throttle_delay(1200, 1) == 1200

def test_current_feed_clears_stale_error_without_api_call():
    api = FakeApi()
    sync_page(api, "15m", days=1, now=NOW)
    with Session.begin() as session:
        feed = session.get(WorkspaceFeedState, (WORKSPACE, "XAUUSD", "15m"))
        feed.error = "stale"
    calls = len(api.calls)
    assert sync_page(api, "15m", days=1, now=NOW)["status"] == "current"
    assert len(api.calls) == calls
    with Session() as session:
        assert session.get(WorkspaceFeedState, (WORKSPACE, "XAUUSD", "15m")).error is None

def test_sync_active_m1_fetches_contiguous_page_and_deduplicates(monkeypatch):
    from backend.app.exness_feed import sync_active_m1
    monkeypatch.setattr("backend.app.exness_feed.utcnow", lambda: datetime.fromtimestamp(NOW, timezone.utc))
    api = FakeApi()
    # Pull 10 minutes of M1 for XAUUSD
    bars = sync_active_m1(api, "XAUUSD", NOW - 600, now=NOW)
    assert bars == 10
    assert api.calls == [("XAUUSD", "M1", NOW - 600, NOW)]
    # Second call for the same window: finds bars already stored, fetches nothing
    api.calls.clear()
    assert sync_active_m1(api, "XAUUSD", NOW - 600, now=NOW) == 0
    assert api.calls == []


def test_active_m1_isolated_by_connection(monkeypatch):
    from backend.app.exness_feed import sync_active_m1

    monkeypatch.setattr("backend.app.exness_feed.utcnow", lambda: datetime.fromtimestamp(NOW, timezone.utc))
    demo = FakeApi(rows=[candle(NOW - 60, 4000)])
    live = FakeApi(rows=[candle(NOW - 60, 4100)])
    demo._mode, live._mode = "demo", "real"
    assert sync_active_m1(demo, "XAUUSD", NOW - 60, now=NOW, workspace_id=WORKSPACE) == 1
    assert sync_active_m1(live, "XAUUSD", NOW - 60, now=NOW, workspace_id=LIVE_WORKSPACE) == 1
    with Session() as session:
        assert session.get(WorkspaceCandle, (WORKSPACE, "XAUUSD", "1m", "bid", NOW - 60)).open == 4000
        assert session.get(WorkspaceCandle, (LIVE_WORKSPACE, "XAUUSD", "1m", "bid", NOW - 60)).open == 4100

def test_run_account_sync_reports_retry_and_never_raises(monkeypatch):
    from types import SimpleNamespace

    from bot import exness_worker

    errors = []
    monkeypatch.setattr(exness_worker, "record_error", lambda account, exc: errors.append(exc))
    api = SimpleNamespace(account_id="1")
    monkeypatch.setattr(exness_worker, "verify_and_sync_account", lambda _: "ok")
    assert exness_worker.run_account_sync(api) == 0

    def rate_limited(_):
        raise ExnessError("limited", 30, rate_limited=True)

    monkeypatch.setattr(exness_worker, "verify_and_sync_account", rate_limited)
    assert exness_worker.run_account_sync(api) > 0
    monkeypatch.setattr(exness_worker, "verify_and_sync_account", lambda _: 1 / 0)
    assert exness_worker.run_account_sync(api) == 0
    assert len(errors) == 2


@pytest.mark.parametrize("rate_limited", [False, True])
def test_worker_syncs_symbols_and_handles_rate_limit(monkeypatch, rate_limited):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from bot import exness_worker

    calls = []

    class Stop:
        stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, seconds):
            self.stopped = True
            return True

    api = SimpleNamespace(account_id="1", _mode="demo", available_instruments={"XAUUSD", "EURUSD"}, client=Mock(),
                          account=lambda: {"account_id": "1", "is_demo": True})
    monkeypatch.setenv("EXNESS_DATA_ENABLED", "true")
    monkeypatch.setattr(exness_worker.threading, "Event", Stop)
    monkeypatch.setattr(exness_worker.signal, "signal", lambda *_: None)
    monkeypatch.setattr(exness_worker, "validate_mode", lambda: None)
    monkeypatch.setattr(exness_worker, "configured_symbols", lambda: ["XAUUSD", "EURUSD"])
    monkeypatch.setattr(exness_worker, "worker_heartbeat", lambda *_, **__: None)
    monkeypatch.setattr(exness_worker, "connect_exness", lambda *_: api)
    monkeypatch.setattr(exness_worker, "feed_retry_delay", lambda *_, **__: 0)
    monkeypatch.setattr(exness_worker, "record_connection_failure", lambda *args, **kwargs: None)

    def fake_specs(_api, symbol):
        calls.append(("specs", symbol))
        if rate_limited:
            raise ExnessError("limited", 30, rate_limited=True)

    monkeypatch.setattr(exness_worker, "sync_specs", fake_specs)
    monkeypatch.setattr(exness_worker, "sync_page", lambda _api, frame, *, symbol, **kw: calls.append(("page", symbol, frame)))
    monkeypatch.setattr(exness_worker, "run_account_sync", lambda _api, _state=None: calls.append(("account_sync", _api.account_id)) or 0)
    monkeypatch.setattr(exness_worker.time, "monotonic", lambda: 1000.0)
    exness_worker.main()
    if rate_limited:
        assert calls == [("specs", "XAUUSD")]
    else:
        assert ("specs", "XAUUSD") in calls
        assert ("specs", "EURUSD") in calls
        assert ("account_sync", "1") in calls
    api.client.close.assert_called_once()


@pytest.mark.parametrize("live_rate_limit", [False, True])
def test_worker_switches_sources_without_cross_contamination(monkeypatch, live_rate_limit):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from bot import exness_worker

    state = {"mode": "demo", "waits": 0}
    connections = []
    specs_modes = []

    class Stop:
        def is_set(self):
            return state["waits"] >= 3

        def wait(self, _seconds):
            state["waits"] += 1
            state["mode"] = "real" if state["waits"] == 1 else "demo"

    class ModeApi(FakeApi):
        def __init__(self, mode):
            super().__init__()
            self._mode = mode
            self.account_id = "1" if mode == "demo" else "2"
            self.available_instruments = {"XAUUSD"}
            self.client = SimpleNamespace(close=Mock())

        def candles(self, symbol, code, start, end, now=None):
            self.calls.append((symbol, code, start, end))
            if self._mode == "real" and live_rate_limit:
                state["mode"] = "demo"
                raise ExnessError("limited", 120, rate_limited=True)
            step = {"M15": 900, "H1": 3600, "H4": 14400}[code]
            return [candle(end - step, 4000 if self._mode == "demo" else 4100)]

        def account(self):
            return {"account_id": self.account_id, "is_demo": self._mode == "demo"}

    def connect(mode):
        api = ModeApi(mode)
        connections.append(api)
        return api

    monkeypatch.setattr("backend.app.exness_feed.utcnow", lambda: datetime.fromtimestamp(NOW, timezone.utc))
    monkeypatch.setattr(exness_worker.threading, "Event", Stop)
    monkeypatch.setattr(exness_worker.signal, "signal", lambda *_: None)
    monkeypatch.setattr(exness_worker, "validate_mode", lambda: None)
    monkeypatch.setattr(exness_worker, "data_enabled", lambda: True)
    monkeypatch.setattr(exness_worker, "active_mode", lambda: state["mode"])
    monkeypatch.setattr(exness_worker, "active_account_id", lambda mode: "1" if mode == "demo" else "2")
    monkeypatch.setattr(exness_worker, "configured_symbols", lambda: ["XAUUSD"])
    monkeypatch.setattr(exness_worker, "connect_exness", connect)
    monkeypatch.setattr(exness_worker, "sync_specs", lambda api, **_kwargs: specs_modes.append(api._mode))
    monkeypatch.setattr(exness_worker, "run_account_sync", lambda _api, _state=None: 0)
    monkeypatch.setattr(exness_worker.time, "monotonic", lambda: 1000.0)
    with Session.begin() as session:
        session.merge(WorkspaceFeedState(workspace_id=LIVE_WORKSPACE, symbol="XAUUSD", timeframe="15m"))
    exness_worker.main()

    assert [api._mode for api in connections] == ["demo", "real", "demo"]
    assert all(api.client.close.call_count == 1 for api in connections)
    assert specs_modes == ["demo", "real", "demo"]
    with Session() as session:
        demo = session.get(WorkspaceCandle, (WORKSPACE, "XAUUSD", "15m", "bid", NOW - 900))
        live = session.get(WorkspaceCandle, (LIVE_WORKSPACE, "XAUUSD", "15m", "bid", NOW - 900))
        assert demo.open == 4000
        assert (live is None) if live_rate_limit else (live.open == 4100)
        if not live_rate_limit:
            for frame, (_, step) in FRAMES.items():
                timestamp = NOW // step * step - step
                demo_row = session.get(WorkspaceCandle, (WORKSPACE, "XAUUSD", frame, "bid", timestamp))
                live_row = session.get(WorkspaceCandle, (LIVE_WORKSPACE, "XAUUSD", frame, "bid", timestamp))
                assert (demo_row.open, live_row.open) == (4000, 4100)
        assert session.get(WorkspaceFeedState, (WORKSPACE, "XAUUSD", "15m")).retry_at is None
        assert (session.get(WorkspaceFeedState, (LIVE_WORKSPACE, "XAUUSD", "15m")).retry_at is not None) == live_rate_limit


def test_worker_connection_failure_keeps_attempted_source_on_mode_change(monkeypatch):
    from bot import exness_worker

    state = {"mode": "real", "stopped": False}

    class Stop:
        def is_set(self):
            return state["stopped"]

        def wait(self, _seconds):
            state["stopped"] = True

    def failed_connect(mode):
        assert mode == "real"
        state["mode"] = "demo"
        raise ExnessError("limited", 120, rate_limited=True)

    monkeypatch.setattr("backend.app.exness_feed.utcnow", lambda: datetime.fromtimestamp(NOW, timezone.utc))
    monkeypatch.setattr(exness_worker.threading, "Event", Stop)
    monkeypatch.setattr(exness_worker.signal, "signal", lambda *_: None)
    monkeypatch.setattr(exness_worker, "validate_mode", lambda: None)
    monkeypatch.setattr(exness_worker, "data_enabled", lambda: True)
    monkeypatch.setattr(exness_worker, "active_mode", lambda: state["mode"])
    monkeypatch.setattr(exness_worker, "active_account_id", lambda _mode: "2")
    monkeypatch.setattr(exness_worker, "configured_symbols", lambda: ["XAUUSD"])
    monkeypatch.setattr(exness_worker, "connect_exness", failed_connect)
    with Session.begin() as session:
        session.merge(WorkspaceFeedState(workspace_id=LIVE_WORKSPACE, symbol="XAUUSD", timeframe="15m"))
    exness_worker.main()
    with Session() as session:
        assert session.get(WorkspaceFeedState, (LIVE_WORKSPACE, "XAUUSD", "15m")).retry_at is not None
        assert session.get(WorkspaceFeedState, (WORKSPACE, "XAUUSD", "15m")).retry_at is None


@pytest.mark.parametrize("account", [{"account_id": "2", "is_demo": True},
                                    {"account_id": "3", "is_demo": False}])
def test_worker_rejects_broker_identity_mismatch_before_candles(monkeypatch, account):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from bot import exness_worker

    class Stop:
        stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, _seconds):
            self.stopped = True

    api = SimpleNamespace(_mode="real", account_id="2", account=lambda: account, client=Mock(), candles=Mock())
    monkeypatch.setattr(exness_worker.threading, "Event", Stop)
    monkeypatch.setattr(exness_worker.signal, "signal", lambda *_: None)
    monkeypatch.setattr(exness_worker, "validate_mode", lambda: None)
    monkeypatch.setattr(exness_worker, "data_enabled", lambda: True)
    monkeypatch.setattr(exness_worker, "active_mode", lambda: "real")
    monkeypatch.setattr(exness_worker, "active_account_id", lambda _mode: "2")
    monkeypatch.setattr(exness_worker, "configured_symbols", lambda: ["XAUUSD"])
    monkeypatch.setattr(exness_worker, "connect_exness", lambda _mode: api)
    exness_worker.main()
    api.candles.assert_not_called()
    api.client.close.assert_called_once()
