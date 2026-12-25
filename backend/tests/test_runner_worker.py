from datetime import datetime, timezone
import json
import logging
import time

import pytest
from sqlalchemy import select, text

from backend.app import db
from backend.app.db import EquitySnapshot, EvaluationTrace, RunnerHeartbeat, RunnerPosition
from backend.app.market import Candle
from backend.tests.test_runner import CLOSE, DAY, H4, SIZE, Broker, candles
from bot import runner_worker as w

CLOCK = [CLOSE + 10]

@pytest.fixture(autouse=True)
def clean():
    with db.Session.begin() as s:
        for t in ("runner_evaluations", "runner_positions", "equity_snapshots", "runner_heartbeats", "evaluation_traces"):
            s.execute(text(f"DELETE FROM {t}"))
        s.execute(text("UPDATE risk_halt_state SET halted = false, reason = NULL"))
    CLOCK[0] = CLOSE + 10

def target(mode="paper", broker=None, equity=lambda: (10000, CLOSE, "broker_statement"), min_bars=0):
    b = broker or Broker()
    b.stop_capable = True
    return w.Target("mexc", "a", "BTC_USDT", "donchian_ts_momentum", mode, b, lambda tf, close: candles(),
                    lambda: {"bid": 103, "ask": 103.1, "time": CLOCK[0]}, equity, SIZE, timeframes=(H4,), min_bars=min_bars)

def seed_baseline():
    d = datetime.fromtimestamp(CLOSE, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    from backend.app import runner
    assert runner.snapshot_opening_equity("10000", d, "broker_statement", venue="mexc", account="a")

def test_exness_targets_keep_connection_candles_conversion_and_specs_separate(monkeypatch):
    from types import SimpleNamespace

    from backend.app import exness_execution
    from backend.app.exness_feed import LIVE_WORKSPACE, WORKSPACE
    from backend.app.forex_costs import account_tag

    monkeypatch.setattr(exness_execution, "execution_client", lambda api: SimpleNamespace(is_live=api._mode == "real"))
    monkeypatch.setattr(exness_execution, "live_quote", lambda *args, **kwargs: (_ for _ in ()).throw(ValueError()))
    now = 1800000000 // H4 * H4
    with db.Session.begin() as session:
        for workspace, account, price, size in ((WORKSPACE, "demo-id", 100, "100"),
                                                 (LIVE_WORKSPACE, "live-id", 200, "200")):
            for symbol, timeframe, stamp in (("USDJPY", "4h", now - H4), ("USDJPY", "15m", now - 900)):
                for side, value in (("bid", price), ("ask", price + 1)):
                    session.add(db.WorkspaceCandle(workspace_id=workspace, symbol=symbol, timeframe=timeframe,
                        price_type=side, time=stamp, open=value, high=value, low=value, close=value))
            session.add(db.ForexInstrumentState(workspace_id=workspace, symbol="USDJPY", checked_at=now,
                retry_at=now + 3000, snapshot={"instrument": "USDJPY", "observed_at": now,
                "account_tag": account_tag(account), "contract_size": size}))
    monkeypatch.setattr(w.time, "time", lambda: now)
    demo_api = SimpleNamespace(_mode="demo", account_id="demo-id")
    live_api = SimpleNamespace(_mode="real", account_id="live-id")
    demo = w.fwd_exness_targets(demo_api, ["USDJPY"], mode="demo")[0]
    live = w.fwd_exness_targets(live_api, ["USDJPY"], mode="live")[0]
    demo_again = w.fwd_exness_targets(demo_api, ["USDJPY"], mode="demo")[0]
    for target, value in ((demo, 100), (live, 200), (demo_again, 100)):
        assert target.raw_candles(H4, now)[-1].close == value
        assert target.sub_candles(900, now)[-1].close == value
        assert target.quote()["bid"] == value
        assert target.quote_to_account() == pytest.approx(1 / value)
    assert live.entry_check(now) is True
    assert live.entry_check(now + 3600) is False
    with db.Session.begin() as session:
        state = session.get(db.ForexInstrumentState, (LIVE_WORKSPACE, "USDJPY"))
        state.snapshot = {**state.snapshot, "account_tag": account_tag("demo-id")}
    assert live.entry_check(now) is False
    with db.Session.begin() as session:
        session.delete(session.get(db.ForexInstrumentState, (LIVE_WORKSPACE, "USDJPY")))
    assert live.entry_check(now) is False
    with pytest.raises(ValueError, match="mode mismatch"):
        w.fwd_exness_targets(live_api, ["USDJPY"], mode="demo")

def test_live_spec_missing_blocks_entry_but_not_quote_management(monkeypatch):
    from backend.app import runner
    calls = []
    broker = Broker()
    broker.stop_capable = True
    entry = target(mode="live", broker=broker)
    entry.venue, entry.account, entry.symbol = "exness", "live-id", "XAUUSD"
    entry.entry_check = lambda now: False
    monkeypatch.setattr(runner, "recover", lambda *args, **kwargs: calls.append("recover"))
    monkeypatch.setattr(runner, "on_quote", lambda **kwargs: calls.append("manage") or [])
    monkeypatch.setattr(runner, "_daily_loss_blocker", lambda *args, **kwargs: None)
    result = w.tick([entry], now=CLOSE + 10, c6_passed=lambda: True)
    assert calls == ["recover", "manage"]
    assert result[0]["status"] == "blocked"
    assert "instrument_spec_unavailable" in result[0]["reason"]
    assert broker.submits == 0

def test_legacy_exness_target_rejects_wrong_broker_environment():
    from types import SimpleNamespace

    api = SimpleNamespace(_mode="real", account_id="live-id",
                          account=lambda: {"account_id": "live-id", "is_demo": True})
    with pytest.raises(ValueError, match="account and connection mode mismatch"):
        w.exness_targets(api, ["XAUUSD"], 1)

@pytest.mark.parametrize("live_candle", ["missing", "stale"])
def test_live_missing_or_stale_candles_never_use_fresh_demo(monkeypatch, live_candle):
    from types import SimpleNamespace

    from backend.app import exness_execution, runner
    from backend.app.exness_feed import LIVE_WORKSPACE, WORKSPACE
    from backend.app.forex_costs import account_tag

    now = int(datetime(2026, 10, 14, 12, tzinfo=timezone.utc).timestamp())
    monkeypatch.setattr(exness_execution, "execution_client", lambda api: SimpleNamespace(is_live=True))
    monkeypatch.setattr(runner, "recover", lambda *args, **kwargs: None)
    monkeypatch.setattr(runner, "on_quote", lambda **kwargs: [])
    monkeypatch.setattr(w, "_advance_shadows", lambda *args: None)
    with db.Session.begin() as session:
        sources = [(WORKSPACE, now - H4, 100)]
        if live_candle == "stale":
            sources.append((LIVE_WORKSPACE, now - 2 * H4, 200))
        for workspace, stamp, price in sources:
            session.add(db.WorkspaceCandle(workspace_id=workspace, symbol="XAUUSD", timeframe="4h", price_type="bid",
                time=stamp, open=price, high=price, low=price, close=price))
        session.add(db.ForexInstrumentState(workspace_id=LIVE_WORKSPACE, symbol="XAUUSD", checked_at=now,
            retry_at=now + 100, snapshot={"instrument": "XAUUSD", "observed_at": now,
            "account_tag": account_tag("live-id")}))
    entry = w.fwd_exness_targets(SimpleNamespace(_mode="real", account_id="live-id"), ["XAUUSD"], mode="live")[0]
    entry.timeframes, entry.min_bars = (H4,), 0
    entry.waits[H4] = (now, w.NO_DATA_RETRIES, 0)
    entry.quote = lambda: {"bid": 200, "ask": 201, "time": now}
    entry.equity = lambda: (10000, now, "test")
    entry.features_fn = entry.d1_candles = entry.execution_policy = None
    result = w.tick([entry], now=now, c6_passed=lambda: True)
    assert result[0]["status"] == "unavailable"
    assert result[0]["reason"].startswith("missing_candle")
    with db.Session() as session:
        assert not session.scalars(select(RunnerPosition)).all()

def test_snapshot_exactly_midnight_utc_with_provenance():
    t = target(equity=lambda: (12345, DAY + 3, "exness_demo_snapshot"))
    assert not w.snapshot_tick([t], DAY - 1) and not w.snapshot_tick([t], DAY + 3600)
    assert w.snapshot_tick([t], DAY + 3)
    assert not w.snapshot_tick([t], DAY + 4)  # insert-once
    with db.Session() as s:
        row = s.execute(select(EquitySnapshot)).scalar_one()
        assert (row.equity, row.as_of, row.source) == ("12345", DAY + 3, "exness_demo_snapshot")

def test_late_equity_sample_rejected():
    assert not w.snapshot_tick([target(equity=lambda: (1, DAY + 300, "x"))], DAY + 5)

def test_tick_paper_opens_once_and_heartbeats():
    seed_baseline()
    t = target()
    assert [r["status"] for r in w.tick([t], now=CLOSE + 10)] == ["opened"]
    assert w.tick([t], now=CLOSE + 15) == []  # same close not re-run
    assert t.broker.submits == 1
    with db.Session() as s:
        assert s.get(RunnerHeartbeat, "runner:a:BTC_USDT").stop_capable is True

def test_trace_records_strategy_input_start():
    seed_baseline()
    t = target()
    assert w.tick([t], now=CLOSE + 10)[0]["status"] == "opened"
    with db.Session() as s:
        trace = s.execute(select(EvaluationTrace)).scalar_one()
        assert trace.snapshot["strategy_information_start"] == candles()[0].time
        assert trace.snapshot["information_start"] == candles()[0].time

def test_process_close_empty_candles_keeps_unavailable_outcome(monkeypatch):
    from backend.app import runner
    from backend.app.db import RunnerEvaluation
    from backend.tests.test_runner import go

    broker = Broker()
    monkeypatch.setattr(runner.strategies, "evaluate", lambda *args: pytest.fail("evaluation must not run"))
    result = go(broker, candles=[])
    assert result == {"status": "unavailable", "reason": "missing_candle:no_data_yet"}
    with db.Session() as session:
        trace = session.execute(select(EvaluationTrace)).scalar_one()
        evaluation = session.execute(select(RunnerEvaluation)).scalar_one()
        assert evaluation.status == "done" and evaluation.outcome == "missing_candle:no_data_yet"
        assert trace.snapshot["information_start"] is None
        assert trace.snapshot["strategy_information_start"] is None
        assert trace.snapshot["information_windows"] == {}
        assert trace.snapshot["information_missing"] == ["strategy_candles"]
    assert broker.submits == 0

def test_process_close_candles_removed_during_evaluation(monkeypatch):
    from backend.app import runner
    from backend.tests.test_runner import go

    rows = candles()
    def evaluate(input_candles, context):
        input_candles.clear()
        return {"state": "no_signal", "input_as_of": CLOSE, "checklist": []}
    monkeypatch.setattr(runner.strategies, "evaluate", evaluate)
    result = go(Broker(), candles=rows)
    assert result == {"status": "no_signal", "reason": None}
    with db.Session() as session:
        snapshot = session.execute(select(EvaluationTrace)).scalar_one().snapshot
        assert snapshot["information_start"] is None
        assert snapshot["strategy_information_start"] is None
        assert snapshot["information_windows"] == {}
        assert snapshot["information_missing"] == ["strategy_candles"]

def test_trace_to_forward_reader(monkeypatch):
    from backend.app import runner
    from scripts import forward_cluster_count as reader

    monkeypatch.setattr(reader, "FORWARD_START", 0)
    seed_baseline()
    t = target()
    assert w.tick([t], now=CLOSE + 10)[0]["status"] == "opened"
    with db.Session() as session:
        position = session.execute(select(RunnerPosition)).scalar_one()
        position_id, trace_id = position.id, position.trace_id
    runner.close_position(position_id, "manual", t.broker, CLOSE + 99)
    with db.Session() as session:
        trace = session.get(EvaluationTrace, trace_id)
        position = session.get(RunnerPosition, position_id)
        row = {"plugin": trace.strategy, "venue": trace.market, "mode": trace.mode,
               "decision_id": trace.id, "version": trace.strategy_version, "symbol": trace.symbol,
               "side": trace.snapshot["side"], "candle_close": trace.as_of,
               "information_start": trace.snapshot["information_start"],
               "closed_at": position.closed_at, "status": position.status, "position_linked": True}
    result = reader.read_forward([row], boundary_verified=True)[0]
    assert result["status"] == "counted" and result["clusters"] == 1
    assert result["close_time_sources"] == {"observed": 1}

def test_broker_close_time_preserved_separately():
    from backend.app import runner

    seed_baseline()
    t = target()
    t.broker.close = lambda *args: {"net_pnl": 5.0, "source": "test", "broker_closed_at": CLOSE + 30}
    assert w.tick([t], now=CLOSE + 10)[0]["status"] == "opened"
    with db.Session() as session:
        position = session.execute(select(RunnerPosition)).scalar_one()
        position_id, trace_id = position.id, position.trace_id
    runner.close_position(position_id, "manual", t.broker, CLOSE + 99)
    with db.Session() as session:
        assert session.get(RunnerPosition, position_id).closed_at == CLOSE + 99
        assert session.get(EvaluationTrace, trace_id).snapshot["broker_closed_at"] == CLOSE + 30

def test_unknown_feature_window_not_guessed():
    seed_baseline()
    t = target()
    t.features_fn = lambda *args: {"atr": {"value": 1, "as_of": CLOSE, "source": "unknown"}}
    assert w.tick([t], now=CLOSE + 10)[0]["status"] == "opened"
    with db.Session() as session:
        snapshot = session.execute(select(EvaluationTrace)).scalar_one().snapshot
        assert snapshot["information_start"] is None
        assert snapshot["information_missing"] == ["feature_windows"]

def test_feature_windows_extend_strategy_horizon():
    from backend.app import brain

    seed_baseline()
    t = target()
    older = [Candle(-H4, 100, 101, 99, 100, 1)]
    t.features_fn = lambda tf, close, rows, quote, beta: brain.compute_brain_features(
        venue="mexc", symbol="BTC_USDT", as_of=close, timeframe=tf, eval_candles=rows,
        h4_candles=older + rows, beta_candles={"BTC_USDT": [(-2 * H4, 100)]}, quote=quote)
    assert w.tick([t], now=CLOSE + 10)[0]["status"] == "opened"
    with db.Session() as session:
        snapshot = session.execute(select(EvaluationTrace)).scalar_one().snapshot
        assert snapshot["information_start"] == -3 * H4
        assert snapshot["information_windows"]["feature_h4"] == -H4
        assert snapshot["information_windows"]["feature_beta:BTC_USDT"] == -3 * H4

def test_fx_and_execution_d1_windows_are_recorded():
    from backend.app import brain
    from backend.app.execution_policy import ExecutionPolicy

    seed_baseline()
    t = target("shadow")
    t.execution_policy = ExecutionPolicy()
    t.d1_candles = lambda close: [Candle(-86400 * 2, 100, 101, 99, 100, 1)]
    t.features_fn = lambda tf, close, rows, quote, beta: brain.compute_brain_features(
        venue="exness", symbol="EURUSD", as_of=close, timeframe=tf, eval_candles=rows,
        fx_h4_by_symbol={"EURUSD": [Candle(-86400 * 3, 1, 2, 0.5, 1, 1)]})
    assert w.tick([t], now=CLOSE + 10)[0]["status"] == "shadow"
    with db.Session() as session:
        snapshot = session.execute(select(EvaluationTrace)).scalar_one().snapshot
        assert snapshot["information_start"] == -86400 * 3
        assert snapshot["information_windows"]["feature_fx:EURUSD"] == -86400 * 3
        assert snapshot["information_windows"]["execution_d1"] == -86400 * 2

def test_shadow_writes_trace_only():
    seed_baseline()
    t = target("shadow")
    assert w.tick([t], now=CLOSE + 10)[0]["status"] == "shadow"
    with db.Session() as s:
        assert s.execute(select(RunnerPosition)).first() is None
        assert s.execute(select(EvaluationTrace.mode)).scalar_one() == "shadow"
    assert t.broker.submits == 0

def test_demo_blocked_until_c6():
    seed_baseline()
    t = target("demo")
    r = w.tick([t], now=CLOSE + 10, c6_passed=lambda: False)[0]
    assert r["status"] == "blocked" and r["reason"] == "C6 not passed" and t.broker.submits == 0

def test_retry_not_marked_done_then_recovers_without_double_submit():
    seed_baseline()
    b = Broker(fail_submit=1)
    t = target(broker=b)
    assert w.tick([t], now=CLOSE + 10)[0]["status"] == "retry" and H4 not in t.done
    CLOCK[0] = CLOSE + 100
    assert w.tick([t], now=CLOSE + 100)[0]["status"] == "duplicate" and b.submits == 0

def test_startup_recovers_pending():
    seed_baseline()
    b = Broker(fail_submit=1)
    t = target(broker=b)
    w.tick([t], now=CLOSE + 10)
    w.startup([t], now=CLOSE + H4 + 1)  # broker has the order (lost response): adopted during startup
    with db.Session() as s:
        assert s.execute(select(RunnerPosition.status)).scalar_one() == "open"

def test_no_equity_blocks_entry():
    seed_baseline()
    t = target(equity=lambda: None)
    assert w.tick([t], now=CLOSE + 10)[0]["status"] == "blocked" and t.broker.submits == 0

def test_aggregate_h1_to_h4_drops_partial():
    h1 = [Candle(i * 3600, 1, 2, 0.5, 1.5, 1) for i in range(6)]
    out = w.aggregate(h1, 3600, H4)
    assert [c.time for c in out] == [0] and out[0].high == 2 and out[0].volume == 4


def tk(t, now):
    CLOCK[0] = now
    return w.tick([t], now=now)


def test_empty_then_filled_same_bar_reevaluates_and_no_trace_spam():
    seed_baseline()
    t = target()
    data = {"rows": []}
    t.candles = lambda tf, close: data["rows"]
    assert tk(t, CLOSE + 10) == [] and H4 not in t.done  # tick 1: backfill pending
    with db.Session() as s:
        assert s.execute(select(EvaluationTrace)).first() is None  # no claim/trace while awaiting
    data["rows"] = candles()
    assert [r["status"] for r in tk(t, CLOSE + 11)] == ["opened"] and t.done[H4] == CLOSE  # same bar, data arrived


def test_no_data_bounded_then_fail_closed_no_data_yet():
    seed_baseline()
    t = target()
    t.candles = lambda tf, close: []
    out = []
    for i in range(120):
        out += tk(t, CLOSE + 10 + 5 * i)
    assert len(out) == 1 and out[0]["status"] == "unavailable" and out[0]["reason"] == "missing_candle:no_data_yet"
    assert t.broker.submits == 0
    with db.Session() as s:
        assert len(s.execute(select(EvaluationTrace)).scalars().all()) == 1


def test_observation_retry_and_evaluation(caplog):
    caplog.set_level(logging.INFO, logger="runner_worker")
    seed_baseline()
    t = target()
    t.candles = lambda tf, close: []
    before = time.time()
    out = []
    for offset in (10, 15, 25, 45, 85, 145, 205, 265, 325):
        out += tk(t, CLOSE + offset)
    after = time.time()
    events = [json.loads(r.message[4:]) for r in caplog.records if r.name == "runner_worker" and r.message.startswith("obs ")]
    assert [e["attempts"] for e in events if e["ev"] == "await"] == list(range(1, 9))
    assert [e["ev"] for e in events[-3:]] == ["await_exhausted", "eval_start", "eval_end"]
    assert all(before <= e["ts"] <= after and e["last_present"] is False for e in events)
    assert events[-1]["status"] == out[0]["status"] == "unavailable"
    assert out[0]["reason"] == "missing_candle:no_data_yet" and t.broker.submits == 0


def test_observation_logger_failure_does_not_change_evaluation(monkeypatch):
    seed_baseline()
    t = target()
    t.candles = lambda tf, close: []
    monkeypatch.setattr(w.log, "info", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("log failed")))
    out = []
    for offset in (10, 15, 25, 45, 85, 145, 205, 265, 325):
        out += tk(t, CLOSE + offset)
    assert out[0]["reason"] == "missing_candle:no_data_yet" and t.broker.submits == 0


def test_gap_is_not_no_data():
    seed_baseline()
    t = target()
    rows = candles()
    t.candles = lambda tf, close: rows[:3] + rows[4:]
    r = tk(t, CLOSE + 10)
    assert r[0]["status"] == "unavailable" and r[0]["reason"].startswith("missing_candle:gap") and t.broker.submits == 0


def test_delayed_last_candle_retries_and_missing_stays_closed():
    seed_baseline()
    t = target()
    rows = candles()
    data = {"rows": rows[:-1]}
    t.candles = lambda tf, close: data["rows"]
    assert tk(t, CLOSE + 10) == [] and H4 not in t.done
    data["rows"] = rows
    assert tk(t, CLOSE + 11)[0]["status"] == "opened"

    other = target()
    other.account = "other"
    other.candles = lambda tf, close: rows[:-1]
    out = []
    for index in range(120):
        out += tk(other, CLOSE + 10 + 5 * index)
    assert len(out) == 1 and out[0]["reason"].startswith("missing_candle:gap")
    assert other.broker.submits == 0


def test_warmup_short_history_waits_then_evaluates_same_close():
    seed_baseline()
    t = target(min_bars=55)
    full = [Candle(CLOSE - (60 - i) * H4, 100, 100.5, 99.5, 100, 1) for i in range(60)]
    full[-1] = Candle(CLOSE - H4, 100, 103, 99.5, 103, 1)
    data = {"rows": full[-7:]}  # 7 H4 bars ending right at close: contiguous but below warmup
    t.candles = lambda tf, close: data["rows"]
    assert tk(t, CLOSE + 10) == [] and H4 not in t.done
    with db.Session() as s:
        assert s.execute(select(EvaluationTrace)).first() is None
        assert s.execute(text("SELECT count(*) FROM runner_evaluations")).scalar() == 0
    data["rows"] = full
    r = tk(t, CLOSE + 11)
    assert len(r) == 1 and r[0]["status"] != "unavailable" and t.done[H4] == CLOSE
    with db.Session() as s:
        assert len(s.execute(select(EvaluationTrace)).scalars().all()) == 1


def test_warmup_exhausted_fails_closed():
    seed_baseline()
    t = target(min_bars=55)
    t.candles = lambda tf, close: candles()[-7:]
    out = []
    for i in range(120):
        out += tk(t, CLOSE + 10 + 5 * i)
    assert len(out) == 1 and out[0]["status"] != "opened" and t.broker.submits == 0


def test_retry_staged_context_rejects_candle_gap():
    from backend.app import runner
    seed_baseline()
    t = target()
    rows = candles()
    del rows[5]
    t.candles = lambda *_: rows
    context = w._entry_context(t, lambda: True, CLOSE + 10)
    pos = {"execution_plan": {"signal_timeframe": H4}, "epoch_id": None, "side": "long"}
    with pytest.raises(runner.AdmissionRejected, match="gap"):
        context(pos, {"timeframe": H4})


@pytest.mark.parametrize("quote_offset,equity_offset,check_offset,reason,seconds", [
    (1, 1, 1.1, None, None),       # samples after tick start
    (0.2, 0, 0.3, None, None),     # fractional quote after tick start
    (-30, 0, 1, "quote_stale", 31),
    (0, -30, 1, "equity_stale", 31),
    (0, None, 0, "equity_missing", None),
    (None, 0, 0, "quote_missing", None),
    (5, 0, 0, "quote_future", 5),
    (0, 5, 0, "equity_future", 5),
    (-30, 0, 0, None, None),       # exact age boundary
    (0.5, 0, 0, None, None),       # exact future boundary
    (0.6, 0, 0, "quote_future", 0.6),
    (0, 0.9, 0.5, None, None),     # fractional equity within tolerance
    (0, 0, 0, None, None),
    (-1, -1, 0, None, None),
])
def test_entry_clock_health(quote_offset, equity_offset, check_offset, reason, seconds, caplog):
    from backend.app import runner
    t = target()
    t.daily_loss = "observe"
    start = CLOSE + 10
    t.quote = lambda: None if quote_offset is None else {"bid": 103, "ask": 103.1, "time": start + quote_offset}
    t.equity = lambda: None if equity_offset is None else (10000, start + equity_offset, "test")
    context = w._entry_context(t, lambda: True, start, clock=lambda: start + check_offset)
    pos = {"execution_plan": {"signal_timeframe": H4}, "epoch_id": None, "side": "long"}
    if reason is None:
        assert context(pos, {"timeframe": H4})["equity"] == 10000
    else:
        with pytest.raises(runner.AdmissionRejected, match="^Entry health, quote or equity unavailable$"):
            context(pos, {"timeframe": H4})
        assert f"reason={reason}" in caplog.text
        if seconds is not None:
            assert float(caplog.text.split("seconds=")[1].split()[0]) == pytest.approx(seconds)


def test_entry_health_issue_logged(caplog):
    from backend.app import runner
    t = target()
    t.broker.stop_capable = False
    context = w._entry_context(t, lambda: True, CLOSE + 10)
    pos = {"execution_plan": {"signal_timeframe": H4}, "epoch_id": None, "side": "long"}
    with pytest.raises(runner.AdmissionRejected, match="^Entry health, quote or equity unavailable$"):
        context(pos, {"timeframe": H4})
    assert "reason=health" in caplog.text and "stop_unmanaged" in caplog.text
