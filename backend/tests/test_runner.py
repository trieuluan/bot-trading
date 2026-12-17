import threading
from datetime import datetime, timezone

import pytest
from sqlalchemy import select, text

from backend.app import db, runner
from backend.app.db import EvaluationTrace, PaperNotification, RunnerPosition
from backend.app.market import Candle

H4 = 14400
CLOSE = 21 * H4
DAY = 86400 * 20000  # a UTC midnight
SIZE = 0.001

class Broker:
    def __init__(self, fail_submit=0):
        self.orders, self.submits, self.closes, self.fail = {}, 0, 0, fail_submit
    def find_order(self, key):
        return self.orders.get(key)
    def submit(self, key, symbol, side, size, stop, target):
        if self.fail:
            self.fail -= 1
            self.orders[key] = {"broker_order_id": "b1", "stop_attached": True}  # accepted, then response lost
            raise TimeoutError
        self.submits += 1
        self.orders[key] = {"broker_order_id": "b1", "stop_attached": True}
        return {"status": "accepted", **self.orders[key]}
    def close(self, key, symbol, side, size):
        self.closes += 1
        return {"net_pnl": 5.0, "source": "test"}

def candles(last=103):
    return [Candle(i * H4, 100, max(100.5, last) if i == 20 else 100.5, 99.5, last if i == 20 else 100, 1) for i in range(21)]

def go(broker, **kw):
    args = dict(venue="mexc", account="a", symbol="BTC_USDT", strategy="donchian_ts_momentum", timeframe=H4,
                candle_close=CLOSE, candles=candles(), mode="paper", broker=broker, size=SIZE, equity=10000,
                equity_at=datetime.fromtimestamp(CLOSE, timezone.utc), now=CLOSE + 10)
    args.update(kw)
    return runner.process_close(**args)

@pytest.fixture(autouse=True)
def clean():
    with db.Session.begin() as s:
        for t in ("runner_evaluations", "runner_positions", "equity_snapshots", "runner_heartbeats", "evaluation_traces"):
            s.execute(text(f"DELETE FROM {t}"))
        s.execute(text("UPDATE risk_halt_state SET halted = false, reason = NULL"))
    yield

def baseline(at=CLOSE):
    d = datetime.fromtimestamp(at, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    assert runner.snapshot_opening_equity("10000", d, "broker_statement", venue="mexc", account="a")
    return d

def test_duplicate_candle_and_trace_and_label():
    baseline()
    b = Broker()
    assert go(b)["status"] == "opened"
    assert go(b)["status"] == "duplicate" and b.submits == 1
    with db.Session() as s:
        pos = s.execute(select(RunnerPosition)).scalar_one()
        trace = s.get(EvaluationTrace, pos.trace_id)
        assert trace.order_id == pos.order_id and trace.label is None
        pid = pos.id
    runner.close_position(pid, "manual", b, CLOSE + 99)
    with db.Session() as s:
        assert s.get(EvaluationTrace, pos.trace_id).label["r_multiple"] > 0
        assert s.get(RunnerPosition, pid).status == "closed"


@pytest.mark.parametrize("path", ["broker_close", "broker_reconcile", "broker_stop_reconcile"])
@pytest.mark.parametrize("pnl", [float("nan"), float("inf"), float("-inf"), None, 5.0])
def test_nonfinite_pnl_closes_with_notification(path, pnl):
    baseline()
    broker = Broker(fail_submit=1 if path == "broker_reconcile" else 0)
    assert go(broker)["status"] == ("retry" if path == "broker_reconcile" else "opened")
    with db.Session() as session:
        pos = session.execute(select(RunnerPosition)).scalar_one()
        position_id, trace_id, order_id = pos.id, pos.trace_id, pos.order_id
        assert trace_id and pos.risk > 0
    if path == "broker_close":
        broker.close = lambda *args: {"net_pnl": pnl}
        runner.close_position(position_id, "manual", broker, CLOSE + 100)
    else:
        broker.orders[order_id] = {"closed": True, "net_pnl": pnl, "stop_attached": True}
        runner.recover("a", broker, now=CLOSE + 100)
    with db.Session() as session:
        pos = session.get(RunnerPosition, position_id)
        assert pos.status == "closed"
        assert pos.net_pnl == (5.0 if pnl == 5.0 else None)
        trace = session.get(EvaluationTrace, trace_id)
        assert (trace.label is not None) == (pnl == 5.0)
        assert session.get(PaperNotification, f"runner:{position_id}:close") is not None
        if path == "broker_reconcile":
            event = session.execute(select(runner.EV).where(runner.EV.c.position_id == position_id)).mappings().one()
            assert event["outcome"] == "closed"


def test_recover_continues_after_nonfinite_pnl():
    baseline()
    broker = Broker()
    assert go(broker)["status"] == "opened"
    with db.Session.begin() as session:
        first = session.execute(select(RunnerPosition)).scalar_one()
        broker.orders[first.order_id] = {"closed": True, "net_pnl": float("nan")}
        session.add(RunnerPosition(id="second", venue="mexc", account="a", symbol="ETH_USDT",
                    strategy="x", side="long", status="open", size=1, entry=100, stop=90,
                    risk=10, notional=100, order_id="second"))
    broker.orders["second"] = {"closed": True, "net_pnl": 5.0}
    runner.recover("a", broker, now=CLOSE + 100)
    with db.Session() as session:
        assert all(pos.status == "closed" for pos in session.execute(select(RunnerPosition)).scalars())
        assert session.get(RunnerPosition, "second").net_pnl == 5.0

def test_race_two_workers_one_submit():
    baseline()
    b, out = Broker(), []
    bar = threading.Barrier(2)
    def run():
        bar.wait()
        out.append(go(b)["status"])
    ts = [threading.Thread(target=run) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert b.submits == 1 and "opened" in out and set(out) <= {"opened", "busy", "duplicate"}

def test_restart_reconciles_lost_response():
    baseline()
    b = Broker(fail_submit=1)
    assert go(b)["status"] == "retry"  # pending reservation kept
    with db.Session() as s:
        assert s.execute(select(RunnerPosition.status)).scalar_one() == "pending"
    assert go(b, now=CLOSE + 10)["status"] == "busy"  # lease still held
    r = go(b, now=CLOSE + 100)  # lease expired: reconcile finds broker order, no second submit
    assert r["status"] == "opened" and b.submits == 0

def test_pending_expiry_cancels_and_blocks_pair_until_then():
    baseline()
    b = Broker(fail_submit=1)
    b.orders.clear()
    b.fail = 0
    b.submit = lambda *a: (_ for _ in ()).throw(TimeoutError)
    assert go(b)["status"] == "retry"
    assert go(b, candle_close=CLOSE, now=CLOSE + 100)["status"] == "retry"
    with db.Session() as s:  # reservation still counts as exposure
        assert s.execute(select(RunnerPosition.status)).scalar_one() == "pending"
    runner.recover("a", b, now=CLOSE + H4 + 1)
    with db.Session() as s:
        assert s.execute(select(RunnerPosition.status)).scalar_one() == "cancelled"

def test_one_position_per_pair():
    baseline()
    b = Broker()
    assert go(b)["status"] == "opened"
    r = go(b, candle_close=CLOSE + H4, candles=candles(106)[:-1] + [Candle(20 * H4, 100, 107, 99.5, 106, 1)],
           now=CLOSE + H4 + 10)
    assert r["status"] in ("blocked", "no_signal", "unavailable") and b.submits == 1

def test_channel_exit_ignores_halt():
    baseline()
    b = Broker()
    assert go(b)["status"] == "opened"
    with db.Session.begin() as s:
        s.execute(text("UPDATE risk_halt_state SET halted = true"))
    nxt = candles() + [Candle(21 * H4, 103, 103, 96.5, 97, 1)]  # closes under 10-bar low
    r = go(b, candle_close=CLOSE + H4, candles=nxt, now=CLOSE + H4 + 5)
    assert r["status"] == "exit" and b.closes == 1
    with db.Session() as s:
        pos = s.execute(select(RunnerPosition)).scalar_one()
        assert pos.status == "closed" and pos.net_pnl == 5.0
        assert s.get(EvaluationTrace, pos.trace_id).label["r_multiple"] > 0

def test_halt_blocks_new_entry_only():
    baseline()
    with db.Session.begin() as s:
        s.execute(text("UPDATE risk_halt_state SET halted = true"))
    b = Broker()
    r = go(b)
    assert r["status"] == "blocked" and b.submits == 0

def test_stop_exit_by_quote_and_stale_quote_ignored():
    baseline()
    b = Broker()
    go(b)
    with db.Session.begin() as s:
        s.execute(text("UPDATE runner_positions SET stop_on_broker = false"))
        stop = s.execute(select(RunnerPosition.stop)).scalar_one()
    t = CLOSE + 50
    assert runner.on_quote(account="a", symbol="BTC_USDT", bid=stop - 1, ask=stop, quote_at=t - 100, broker=b, now=t)[0]["status"] == "stale_quote"
    assert b.closes == 0
    assert runner.on_quote(account="a", symbol="BTC_USDT", bid=stop + 1, ask=stop + 2, quote_at=t, broker=b, now=t) == []
    assert runner.on_quote(account="a", symbol="BTC_USDT", bid=stop - 1, ask=stop, quote_at=t, broker=b, now=t)[0]["status"] == "closed"

def test_health_blocks_entry_and_heartbeat():
    baseline()
    now = CLOSE + 10
    issues = runner.heartbeat("w", now=now, timeframe=H4, last_candle_close=None, quote_at=now - 99, stop_capable=False)
    assert set(issues) == {"candle_lag", "stale_quote", "stop_unmanaged"}
    b = Broker()
    assert go(b, health_issues=issues)["status"] == "blocked" and b.submits == 0
    assert runner.check_health(now=now, timeframe=H4, last_candle_close=CLOSE, quote_at=now, stop_capable=True) == []

def test_missing_candle_and_shadow_and_demo_c6():
    baseline()
    b = Broker()
    assert go(b, candles=candles()[:-1])["status"] == "unavailable"
    assert go(b, mode="shadow", symbol="ETH_USDT")["status"] == "shadow"
    r = go(b, mode="demo", symbol="SOL_USDT")
    assert r["status"] == "blocked" and r["reason"] == "C6 not passed"
    assert b.submits == 0
    with db.Session() as s:
        assert s.execute(select(RunnerPosition)).first() is None
        assert {t.mode for t in s.execute(select(EvaluationTrace)).scalars()} == {"paper", "shadow", "demo"}

def test_daily_loss_needs_midnight_snapshot_and_latches():
    b = Broker()
    assert go(b, symbol="ETH_USDT")["status"] == "blocked"  # no provenance snapshot
    d = datetime.fromtimestamp(CLOSE, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    assert not runner.snapshot_opening_equity("10000", d.replace(hour=1), "x", venue="mexc", account="a")  # not midnight
    baseline()
    assert go(b, equity=9400, symbol="SOL_USDT")["status"] == "blocked"
    with db.Session() as s:
        assert s.execute(text("SELECT halted FROM risk_halt_state")).scalar()

def test_admission_rejects_over_risk():
    baseline()
    r = go(Broker(), size=100)  # risk far above 0.5% of equity
    assert r["status"] == "blocked" and "risk" in r["reason"]
    with db.Session() as s:
        assert s.execute(select(RunnerPosition)).first() is None

def test_history_gap_scan_blocks_and_records():
    baseline()
    c = candles()
    del c[5]  # hole in the middle; last candle still aligned
    assert runner.find_gaps(c, H4, CLOSE) == [5 * H4]
    assert runner.find_gaps(candles(), H4, CLOSE) == []
    b = Broker()
    r = go(b, candles=c)
    assert r["status"] == "unavailable" and "gaps=[%d]" % (5 * H4) in r["reason"] and b.submits == 0


def test_missing_account_baseline_never_calls_evaluator(monkeypatch):
    baseline()
    monkeypatch.setattr(runner, "evaluate_daily_loss", lambda **kw: pytest.fail("missing baseline called evaluator"))
    result = go(Broker(), account="missing-account")
    assert result["status"] == "blocked" and "opening equity unavailable" in result["reason"]
    with db.Session() as s:
        assert not s.get(db.RiskHaltState, 1).halted


def test_close_intent_recovers_after_done_before_broker_call(monkeypatch):
    baseline()
    broker = Broker()
    assert go(broker)["status"] == "opened"
    original = runner.close_position
    monkeypatch.setattr(runner, "close_position", lambda *a: (_ for _ in ()).throw(TimeoutError("crash")))
    nxt = candles() + [Candle(21 * H4, 103, 103, 96.5, 97, 1)]
    with pytest.raises(TimeoutError):
        go(broker, candle_close=CLOSE + H4, candles=nxt, now=CLOSE + H4 + 5)
    with db.Session() as s:
        assert s.scalar(select(RunnerPosition.status)) == "closing"
        assert s.scalar(select(db.RunnerEvaluation.outcome).where(db.RunnerEvaluation.candle_close == CLOSE + H4)) == "exit_signal"
    monkeypatch.setattr(runner, "close_position", original)
    runner.recover("a", broker, CLOSE + H4 + 6)
    runner.recover("a", broker, CLOSE + H4 + 7)
    assert broker.closes == 1
