"""Tests for Dynamic Execution Policy, M15/H1 Staged Entry, Structure TP/Room-to-Run, Trailing SL & Shadow 2R."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from backend.app import brain, db, paper, runner
from backend.app import execution_policy as ep
from backend.app.db import EvaluationTrace, PaperTrade, PaperWallet, RunnerPosition
from backend.app.futures_symbols import symbol_scope
from backend.app.main import app
from backend.app.market import Candle
from backend.app.runner_broker import ExnessDemoBroker, MexcPaperBroker
from backend.tests.test_paper import Market

H4 = 14400
M15 = 900
BASE = int(datetime(2026, 4, 6, 0, 0, tzinfo=timezone.utc).timestamp())


@pytest.fixture(autouse=True)
def clean_runner():
    with db.Session.begin() as s:
        for tbl in (
            "runner_evaluations",
            "runner_positions",
            "equity_snapshots",
            "runner_heartbeats",
            "evaluation_traces",
            "paper_commands",
            "paper_trades",
        ):
            s.execute(text(f"DELETE FROM {tbl}"))
        s.execute(text("UPDATE risk_halt_state SET halted = false, reason = NULL"))


def _htf_with_pivot_high(pivot_high: float, *, count: int = 30, base: float = 100.0):
    bars = []
    pivot_idx = count - 6  # >= 3 closed bars after pivot -> confirmed pivot
    for i in range(count):
        hi = pivot_high if i == pivot_idx else base + 0.5
        lo = base - 0.5
        bars.append(Candle(BASE + i * H4, base, hi, lo, base + 0.1, 10.0))
    return bars


def test_confirmed_pivots_zero_lookahead_and_room_to_run():
    bars = _htf_with_pivot_high(103.5)
    obs = ep.find_swing_obstacles(side="long", entry=102.0, candles_htf=bars)
    assert obs == [103.5]

    # Mutate last 2 bars (< right=3): unconfirmed highs must NOT fabricate obstacles (zero lookahead)
    mutated = list(bars[:-2]) + [
        Candle(bars[-2].time, 102.0, 103.2, 101.0, 102.2, 10.0),
        Candle(bars[-1].time, 102.2, 103.1, 101.5, 102.3, 10.0),
    ]
    assert ep.find_swing_obstacles(side="long", entry=102.0, candles_htf=mutated) == [103.5]

    # Risk = 2.0, obstacle at 103.5 -> room = 0.75R < 1.2R -> blocked for ema_pullback
    plan_ema = ep.build_execution_plan(
        strategy="ema_pullback",
        side="long",
        entry=102.0,
        stop=100.0,
        target=106.0,
        as_of=BASE + 30 * H4,
        candles_htf=bars,
    )
    assert plan_ema["stage"] == "blocked"
    assert plan_ema["blocked_reason"].startswith("room_to_run:0.75R<1.20R")
    assert plan_ema["baseline_2r"]["target"] == pytest.approx(106.0)

    # Donchian breakout is exempt from room_to_run cap and keeps TP=None
    plan_don = ep.build_execution_plan(
        strategy="donchian_ts_momentum",
        side="long",
        entry=102.0,
        stop=100.0,
        target=None,
        as_of=BASE + 30 * H4,
        candles_htf=bars,
    )
    assert plan_don["stage"] == "staging"
    assert plan_don["tp2"] is None
    assert "blocked_reason" not in plan_don


def test_structure_tp_inside_band_and_fallback_2r():
    bars_near = _htf_with_pivot_high(104.8, base=100.0)
    plan_struct = ep.build_execution_plan(
        strategy="bb_squeeze_breakout",
        side="long",
        entry=100.0,
        stop=98.0,  # R = 2.0, obstacle +2.4R inside [1.4R, 3.2R]
        target=104.0,
        as_of=BASE + 30 * H4,
        candles_htf=bars_near,
    )
    assert plan_struct["tp_source"] == "structure"
    assert 104.0 < plan_struct["tp2"] < 104.8
    assert plan_struct["tp1"] == pytest.approx(103.0)  # +1.5R

    # Distant obstacle (+6.0R > 3.2R) -> falls back to 2.0R
    bars_far = _htf_with_pivot_high(112.0, base=100.0)
    plan_fb = ep.build_execution_plan(
        strategy="ema_pullback",
        side="long",
        entry=100.0,
        stop=98.0,
        target=104.0,
        as_of=BASE + 30 * H4,
        candles_htf=bars_far,
    )
    assert plan_fb["tp_source"] == "fallback_2r"
    assert plan_fb["tp2"] == pytest.approx(104.0)


def test_staged_entry_pullback_breakout_timeout_and_invalidation():
    sig_close = BASE + 30 * H4
    plan = {
        "strategy": "ema_pullback",
        "signal_close": sig_close,
        "expires_at": sig_close + 6 * M15,
        "entry_timeframe": M15,
        "max_wait_bars": 6,
        "signal_entry": 100.0,
        "initial_stop": 98.0,
        "atr_htf": 1.0,
        "tp2": 104.0,
    }

    # Wait on quiet first bar
    quiet = [Candle(sig_close, 100.0, 100.1, 99.9, 100.0, 1.0)]
    assert ep.evaluate_staged_entry(plan, "long", quiet, sig_close + M15)["action"] == "wait"

    # Pullback fill: dip <= 99.75 and rebound green close <= 100.0
    pb = quiet + [Candle(sig_close + M15, 99.6, 99.9, 99.5, 99.85, 1.0)]
    dec_pb = ep.evaluate_staged_entry(plan, "long", pb, sig_close + 2 * M15)
    assert dec_pb["action"] == "enter" and dec_pb["reason"] == "pullback_fill" and dec_pb["ref_price"] == pytest.approx(99.85)

    # Market fallback on immediate breakout >= 100.15
    bo = [Candle(sig_close, 100.0, 100.4, 99.95, 100.25, 1.0)]
    dec_bo = ep.evaluate_staged_entry(plan, "long", bo, sig_close + M15)
    assert dec_bo["action"] == "enter" and dec_bo["reason"] == "market_fallback_breakout"

    # Timeout fallback after 6 quiet bars
    flat_6 = [Candle(sig_close + i * M15, 100.0, 100.1, 99.9, 100.02, 1.0) for i in range(6)]
    dec_to = ep.evaluate_staged_entry(plan, "long", flat_6, sig_close + 6 * M15)
    assert dec_to["action"] == "enter" and dec_to["reason"] == "market_fallback_timeout"

    # Invalidated if stop touched during staging
    inv = [Candle(sig_close, 99.5, 99.6, 97.9, 98.2, 1.0)]
    dec_inv = ep.evaluate_staged_entry(plan, "long", inv, sig_close + M15)
    assert dec_inv["action"] == "cancel" and dec_inv["reason"] == "staging_stop_invalidated"


def test_runner_staged_partial_and_trailing_end_to_end_mexc_paper(monkeypatch):
    close_t = BASE + 40 * H4
    d = datetime.fromtimestamp(close_t, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    assert runner.snapshot_opening_equity("10000", d, "s")

    htf = _htf_with_pivot_high(110.0, count=40, base=100.0)
    htf = [Candle(close_t - (len(htf) - i) * H4, c.open, c.high, c.low, c.close, c.volume) for i, c in enumerate(htf)]
    with symbol_scope("BTC_USDT"):
        paper.sync_paper_quote(Market(100.0))
        with db.Session.begin() as s:
            w_row = s.get(PaperWallet, 1)
            w_row.fee_bps = 0
            w_row.slippage_bps = 0

    ready = {"state": "ready", "checklist": [], "side": "long", "entry": 100.0, "SL": 98.0, "TP": 104.0, "size": 2.0}
    monkeypatch.setattr(
        runner.strategies,
        "evaluate",
        lambda c, ctx, *a, **k: dict(ready) if ctx["position"] == "flat" else {"state": "no_signal", "checklist": []},
    )

    broker = MexcPaperBroker(now=close_t + 2 * M15)
    res1 = runner.process_close(
        venue="mexc",
        account="mexc_paper",
        symbol="BTC_USDT",
        strategy="ema_pullback",
        timeframe=H4,
        candle_close=close_t,
        candles=htf,
        mode="paper",
        broker=broker,
        size=2.0,
        equity=10000.0,
        equity_at=datetime.fromtimestamp(close_t, timezone.utc),
        now=close_t + 10,
        pair_policy="per_plugin",
        execution_policy=ep.DEFAULT_POLICIES["ema_pullback"],
    )
    assert res1["status"] == "staging", res1
    with db.Session() as s:
        assert s.scalar(select(RunnerPosition.status)) == "staging"
        assert s.scalar(select(PaperTrade)) is None

    # Bar 1 quiet, bar 2 dips and rebounds -> triggers entry on MexcPaperBroker
    with symbol_scope("BTC_USDT"):
        paper.sync_paper_quote(Market(99.5))
    sub = [
        Candle(close_t, 100.0, 100.1, 99.9, 100.0, 1.0),
        Candle(close_t + M15, 99.5, 99.8, 99.2, 99.7, 1.0),
    ]
    adv = runner.advance_execution(
        account="mexc_paper",
        symbol="BTC_USDT",
        sub_candles=sub,
        quote={"bid": 99.5, "ask": 99.5, "time": close_t + 2 * M15},
        quote_at=close_t + 2 * M15,
        broker=broker,
        now=close_t + 2 * M15,
    )
    assert adv and adv[0]["status"] == "opened"

    with db.Session() as s:
        pos = s.execute(select(RunnerPosition)).scalar_one()
        tr = s.execute(select(PaperTrade)).scalar_one()
        assert pos.status == "open"
        assert tr.quantity == pytest.approx(2.0)

    # Quote hits TP1 (103.0 = +1.5R from signal_entry 100.0) -> closes 50% and moves SL to BE+0.1R
    tp1_px = 103.1
    with symbol_scope("BTC_USDT"):
        paper.sync_paper_quote(Market(tp1_px))
    broker.now = close_t + 3 * M15
    adv_tp1 = runner.advance_execution(
        account="mexc_paper",
        symbol="BTC_USDT",
        sub_candles=sub,
        quote={"bid": tp1_px, "ask": tp1_px, "time": close_t + 3 * M15},
        quote_at=close_t + 3 * M15,
        broker=broker,
        now=close_t + 3 * M15,
    )
    assert adv_tp1 and adv_tp1[0]["status"] == "partial_closed"

    with db.Session() as s:
        pos = s.execute(select(RunnerPosition)).scalar_one()
        tr = s.execute(select(PaperTrade)).scalar_one()
        assert pos.size == pytest.approx(1.0)
        assert tr.quantity == pytest.approx(1.0)
        assert pos.stop > 98.0 and tr.stop == pytest.approx(pos.stop)
        assert pos.execution_plan["tp1_done"] is True
        assert pos.execution_plan["trail_activated"] is True

    # Next contiguous H4 bars form a confirmed swing low at 100.8 (> 100.0 after 0.2*ATR buffer)
    swing_bars = [
        Candle(close_t, 101.0, 102.5, 101.2, 102.0, 1.0),
        Candle(close_t + H4, 102.0, 102.6, 101.4, 102.2, 1.0),
        Candle(close_t + 2 * H4, 102.2, 102.5, 100.8, 101.8, 1.0),
        Candle(close_t + 3 * H4, 101.8, 103.0, 101.5, 102.9, 1.0),
        Candle(close_t + 4 * H4, 102.9, 103.8, 102.1, 103.6, 1.0),
    ]
    next_close = close_t + 5 * H4
    runner.process_close(
        venue="mexc",
        account="mexc_paper",
        symbol="BTC_USDT",
        strategy="ema_pullback",
        timeframe=H4,
        candle_close=next_close,
        candles=htf + swing_bars,
        mode="paper",
        broker=broker,
        size=1.0,
        equity=10000.0,
        equity_at=datetime.fromtimestamp(next_close, timezone.utc),
        now=next_close + 10,
        pair_policy="per_plugin",
        execution_policy=ep.DEFAULT_POLICIES["ema_pullback"],
    )
    with db.Session() as s:
        pos = s.execute(select(RunnerPosition)).scalar_one()
        tr = s.execute(select(PaperTrade)).scalar_one()
        assert pos.stop > 100.0
        assert tr.stop == pytest.approx(pos.stop)

    # Close remaining 1.0 @ bid 103.9 (Market(104.0) sets bid=103.9, ask=104.1)
    # Combined net PnL: Leg1 (103.0 - 99.6 = +3.4) + Leg2 (103.9 - 99.6 = +4.3) = +7.7
    with symbol_scope("BTC_USDT"):
        paper.sync_paper_quote(Market(104.0))
    closed = runner.close_position(pos.id, "target", broker, now=next_close + 20)
    assert closed["status"] == "closed"
    with db.Session() as s:
        tr = s.execute(select(PaperTrade)).scalar_one()
        assert tr.net_pnl == pytest.approx(7.7)


def test_exness_demo_broker_split_vs_min_lot_fallback_and_patch_stop():
    mutations = []
    snap_state = {"positions": [], "orders": []}

    class FakeClient:
        api = SimpleNamespace(account_id="demo-1")

        def prepare(self, symbol, require_flat=False):
            return {
                "instrument": symbol,
                "volume_step": "0.01",
                "volume_min": "0.01",
                "volume_max": "50.0",
                "contract_size": "100000",
                "point_digits": 5,
            }

        def snapshot(self):
            return snap_state

        def mutate(self, method, key, body=None, position_id=None, order_id=None, quote_source=None, build=None):
            mutations.append((method, key, body, position_id, order_id))
            return {"ok": True}

    broker = ExnessDemoBroker(FakeClient(), lambda *_: {"bid": 1.1, "ask": 1.1001, "time": 1}, lambda *_: iter([]))

    # 0.04 lot (4000 units) splits into 0.02 + 0.02
    r_split = broker.submit_dynamic("k-split", "EURUSD", "long", 4000.0, 1.0900, 1.1150, 1.1250, split=True)
    assert r_split["split_legs"] is True and r_split["single_leg_fallback"] is False
    posts = [m for m in mutations if m[0] == "POST"]
    assert len(posts) == 2 and posts[0][2]["volume"] == "0.02" and posts[1][2]["volume"] == "0.02"

    # 0.01 lot (1000 units) auto-falls back to 1 leg without error
    mutations.clear()
    r_min = broker.submit_dynamic("k-min", "EURUSD", "long", 1000.0, 1.0900, 1.1150, 1.1250, split=True)
    assert r_min["split_legs"] is False and r_min["single_leg_fallback"] is True
    assert len([m for m in mutations if m[0] == "POST"]) == 1

    # update_stop tightens via PATCH, skips loosening
    mutations.clear()
    with db.Session.begin() as s:
        s.add(
            RunnerPosition(
                id="ex-pos-1",
                venue="exness",
                account="demo-1",
                symbol="EURUSD",
                strategy="ema_pullback",
                side="long",
                status="open",
                size=1000.0,
                entry=1.1000,
                stop=1.0900,
                risk=10.0,
                notional=1100.0,
                order_id="k-min",
                broker_order_id="991",
                opened_at=BASE,
            )
        )
    snap_state["positions"] = [{"position_id": "991", "direction": "buy"}]
    snap_state["orders"] = [{"order_id": "555", "position_id": "991", "order_type": "sltp", "stop_loss_price": "1.0900"}]

    bad = broker.update_stop("k-min", "EURUSD", "long", 1.0850)
    assert bad["updated"] is False
    good = broker.update_stop("k-min", "EURUSD", "long", 1.0960)
    assert good["updated"] is True
    patches = [m for m in mutations if m[0] == "PATCH"]
    assert len(patches) == 1 and patches[0][2] == {"stop_loss_price": "1.09600"} and patches[0][4] == "555"


def test_baseline_2r_shadows_and_brain_api_endpoints():
    as_of = BASE + 10 * H4
    plan = {
        "strategy": "ema_pullback",
        "stage": "staging",
        "bars_waited": 2,
        "max_wait_bars": 6,
        "entry_timeframe": M15,
        "nearest_obstacle": 1.1260,
        "room_to_run_r": 2.6,
        "tp1": 1.1150,
        "tp2": 1.1240,
        "tp_source": "structure",
        "baseline_2r": {"side": "long", "entry": 1.1000, "stop": 1.0900, "target": 1.1200, "risk_dist": 0.0100},
    }
    with db.Session.begin() as s:
        s.add(
            EvaluationTrace(
                id="tr-dyn-1",
                as_of=as_of,
                market="exness",
                mode="demo",
                symbol="EURUSD",
                strategy="ema_pullback",
                strategy_version="1.0.0",
                config_hash="abc123",
                order_id="k-dyn-1",
                snapshot={
                    "version": 1,
                    "state": "ready",
                    "side": "long",
                    "entry": 1.1000,
                    "stop": 1.0900,
                    "target": 1.1240,
                    "checklist": [],
                    "would_block": [],
                    "planned": {"side": "long", "entry": 1.1000, "stop": 1.0900, "target": 1.1240, "execution_plan": plan, "baseline_2r": plan["baseline_2r"]},
                    "features": {"cost_to_risk": {"value": 0.02, "as_of": as_of, "source": "q"}},
                },
            )
        )
        s.add(
            RunnerPosition(
                id="pos-dyn-1",
                venue="exness",
                account="demo-1",
                symbol="EURUSD",
                strategy="ema_pullback",
                side="long",
                status="staging",
                size=1000.0,
                entry=1.1000,
                stop=1.0900,
                target=1.1240,
                risk=10.0,
                notional=1100.0,
                order_id="k-dyn-1",
                trace_id="tr-dyn-1",
                execution_plan=plan,
            )
        )

    future = [
        Candle(as_of, 1.1000, 1.1100, 1.0980, 1.1090, 1.0),
        Candle(as_of + H4, 1.1090, 1.1220, 1.1080, 1.1210, 1.0),  # hits baseline_2r TP (1.1200)
    ]
    with db.Session.begin() as s:
        updated = brain.advance_baseline_2r_shadows(s, market="exness", symbol="EURUSD", candles=future, timeframe=H4)
        assert updated == 1
        tr = s.get(EvaluationTrace, "tr-dyn-1")
        assert tr.label is None  # real/demo trace.label stays untouched
        assert tr.snapshot["baseline_2r_outcome"]["r_multiple"] == pytest.approx(1.98)

    client = TestClient(app)
    ov = client.get("/api/brain/overview").json()
    eur = next(p for p in ov["pairs"] if p["symbol"] == "EURUSD")
    assert eur["execution_badge"] == "STAGING M15 (2/6)"
    assert eur["evaluations"]["ema_pullback"]["execution"]["tp_source"] == "structure"
    assert eur["evaluations"]["ema_pullback"]["baseline_2r_outcome"]["r_multiple"] == pytest.approx(1.98)

    st = client.get("/api/brain/strategies").json()["strategies"]
    ema = next(row for row in st if row["id"] == "ema_pullback")
    assert ema["execution_policy"]["structure_tp_enabled"] is True
    assert ema["demo"]["staging"] == 1


def test_broken_historical_and_wick_swept_pivots_do_not_block_room_to_run():
    d1 = 86400
    end_ts = BASE + 20 * d1
    h4_bars = []
    for k in range(40):
        t = end_ts - (40 - k) * H4
        if k == 10 or k == 30:
            lo = 1478.82
        elif k == 18:
            lo = 1270.0
        elif k == 39:
            h4_bars.append(Candle(t, 1509.48, 1509.70, 1466.44, 1480.37, 10.0))
            continue
        else:
            lo = 1490.0
        h4_bars.append(Candle(t, 1500.0, 1515.0, lo, 1505.0, 10.0))

    d1_bars = []
    for d in range(20):
        t = BASE + d * d1
        lo = 1270.0 if d == 10 else 1475.0 if d == 15 else 1485.0
        d1_bars.append(Candle(t, 1500.0, 1520.0, lo, 1505.0, 10.0))

    obs = ep.find_swing_obstacles(side="short", entry=1480.37, candles_htf=h4_bars, candles_d1=d1_bars)
    assert obs == [1270.0]

    plan_short = ep.build_execution_plan(
        strategy="ema_pullback",
        side="short",
        entry=1480.37,
        stop=1560.73,
        target=1319.65,
        as_of=end_ts,
        candles_htf=h4_bars,
        candles_d1=d1_bars,
    )
    assert plan_short["stage"] == "staging"
    assert "blocked_reason" not in plan_short
    assert plan_short["room_to_run_r"] > 2.5

    # Symmetric long check: old lower swing high broken by a higher peak is ignored, while intact 103.5 ceiling still blocks.
    long_bars = [
        Candle(
            BASE + i * H4,
            100.0,
            102.5 if i == 10 else 103.5 if i == 24 else 100.5,
            99.5,
            100.1,
            10.0,
        )
        for i in range(30)
    ]
    assert ep.find_swing_obstacles(side="long", entry=102.0, candles_htf=long_bars) == [103.5]
    blocked_long = ep.build_execution_plan(
        strategy="ema_pullback",
        side="long",
        entry=102.0,
        stop=100.0,
        target=106.0,
        as_of=BASE + 30 * H4,
        candles_htf=long_bars,
    )
    assert blocked_long["stage"] == "blocked"
    assert blocked_long["blocked_reason"].startswith("room_to_run:0.75R<1.20R")
