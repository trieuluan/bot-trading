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

def target(mode="paper", broker=None, equity=lambda: (10000, CLOSE, "broker_statement")):
    b = broker or Broker()
    b.stop_capable = True
    return w.Target("mexc", "a", "BTC_USDT", "donchian_ts_momentum", mode, b, lambda tf, close: candles(),
                    lambda: {"bid": 103, "ask": 103.1, "time": CLOCK[0]}, equity, SIZE, timeframes=(H4,))

def seed_baseline():
    d = datetime.fromtimestamp(CLOSE, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    from backend.app import runner
    assert runner.snapshot_opening_equity("10000", d, "broker_statement")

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
    assert w.tick([t], now=CLOSE + 100)[0]["status"] == "opened" and b.submits == 0

def test_startup_recovers_pending():
    seed_baseline()
    b = Broker(fail_submit=1)
    t = target(broker=b)
    w.tick([t], now=CLOSE + 10)
    w.startup([t], now=CLOSE + H4 + 1)  # broker has the order (lost response): still pending, then reconciled by tick
    with db.Session() as s:
        assert s.execute(select(RunnerPosition.status)).scalar_one() in ("pending", "cancelled")

def test_no_equity_blocks_entry():
    seed_baseline()
    t = target(equity=lambda: None)
    assert w.tick([t], now=CLOSE + 10)[0]["status"] == "blocked" and t.broker.submits == 0

def test_aggregate_h1_to_h4_drops_partial():
    h1 = [Candle(i * 3600, 1, 2, 0.5, 1.5, 1) for i in range(6)]
    out = w.aggregate(h1, 3600, H4)
    assert [c.time for c in out] == [0] and out[0].high == 2 and out[0].volume == 4
