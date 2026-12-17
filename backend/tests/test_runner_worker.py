from datetime import datetime, timezone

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
