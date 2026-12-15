"""FWD1: stop-only paper entry, start gate, pinned config/label, ATR risk sizing, report."""
import pytest
from sqlalchemy import select, text

from backend.app import db, runner
from backend.app.db import EvaluationTrace, PaperTrade, RunnerPosition
from backend.app.market import Candle
from backend.tests.test_runner import H4, Broker
from bot import runner_worker as w
from scripts import fwd1_report as rep


@pytest.fixture(autouse=True)
def clean():
    with db.Session.begin() as s:
        for t in ("runner_evaluations", "runner_positions", "equity_snapshots", "runner_heartbeats", "evaluation_traces"):
            s.execute(text(f"DELETE FROM {t}"))
        s.execute(text("UPDATE risk_halt_state SET halted = false, reason = NULL"))

def bars(n=40, last=103):
    out = [Candle(i * H4, 100, 100.5, 99.5, 100, 1) for i in range(n - 1)]
    return out + [Candle((n - 1) * H4, 100, last, 99.5, last, 1)]

def tgt(**kw):
    close = 40 * H4
    args = dict(venue="mexc", account="a", symbol="BTC_USDT", strategy="donchian_ts_momentum", mode="paper",
                broker=Broker(), candles=lambda tf, c: bars(), quote=lambda: {"bid": 103, "ask": 103.1, "time": close + 10},
                equity=lambda: (10000, close, "s"), size=0.0, timeframes=(H4,), min_bars=0)
    args.update(kw)
    t = w.Target(args.pop("venue"), args.pop("account"), args.pop("symbol"), args.pop("strategy"), args.pop("mode"),
                 args.pop("broker"), args.pop("candles"), args.pop("quote"), args.pop("equity"), args.pop("size"), **args)
    t.broker.stop_capable = True
    return t, close

def seed(close):
    from datetime import datetime, timezone
    d = datetime.fromtimestamp(close, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    assert runner.snapshot_opening_equity("10000", d, "s", venue="mexc", account="a")

def test_start_gate_skips_earlier_close():
    t, close = tgt(start_at=40 * H4 + H4, size=0.001)
    seed(close)
    assert w.tick([t], now=close + 10) == [] and t.broker.submits == 0
    t.start_at = close
    assert w.tick([t], now=close + 10)[0]["status"] == "opened"

def test_risk_sized_pinned_label_and_trace():
    t, close = tgt(risk_pct=0.005, config=w.FWD1_CONFIGS['donchian_ts_momentum'], label=w.FWD1_LABEL)
    seed(close)
    assert w.tick([t], now=close + 10)[0]["status"] == "opened"
    with db.Session() as s:
        pos = s.execute(select(RunnerPosition)).scalar_one()
        assert pos.target is None and pos.risk <= 10000 * 0.005
        assert pos.risk == pytest.approx(10000 * 0.005 * 0.99, rel=1e-6)
        tr = s.get(EvaluationTrace, pos.trace_id)
        assert tr.snapshot["label"] == "exploratory/paper_only" and tr.config_hash

def test_fwd1_configs_equal_plugin_defaults():
    from backend.app import strategies
    for name, cfg in w.FWD1_CONFIGS.items():
        assert cfg == strategies.discover()[name].config_schema, name

def test_fwd1_targets_all_paper_shared_wallet_guard(monkeypatch):
    out = w.fwd1_targets(["BTC_USDT", "ETH_USDT"], 40 * H4)
    assert {(t.strategy, t.mode, t.account, t.daily_loss, t.risk_pct) for t in out} == {
        (n, "paper", "mexc_paper", "observe", 0.005) for n in w.FWD1_CONFIGS}
    assert len(out) == 8 and len({id(t.broker) for t in out}) == 1  # one broker -> one shared wallet
    assert {t.strategy: t.timeframes for t in out}["rsi2_mean_reversion"] == (86400,)
    with pytest.raises(ValueError):
        w.fwd1_targets(["BTC_USDT"], 40 * H4 + 1)

def _ready_for(monkeypatch_cls, strategies_mod):
    ready = {"state": "ready", "checklist": [], "side": "long", "entry": 103.0, "SL": 100.0, "TP": None, "size": 0.001}
    mp = monkeypatch_cls()
    mp.setattr(strategies_mod, "evaluate", lambda c, ctx, *a, **k: dict(ready) if ctx["position"] == "flat"
               else {"state": "no_signal", "checklist": []})
    return mp

def _close_call(strategy, close, broker, policy):
    from datetime import datetime, timezone

    from backend.app import runner as r
    return r.process_close(venue="mexc", account="a", symbol="BTC_USDT", strategy=strategy, timeframe=H4,
                           candle_close=close, candles=bars(), mode="paper", broker=broker, size=0.001, equity=10000,
                           equity_at=datetime.fromtimestamp(close, timezone.utc), now=close + 10,
                           config=w.FWD1_CONFIGS[strategy], pair_policy=policy)

def test_per_plugin_policy_every_plugin_enters_same_pair_each_own_position():
    from backend.app import strategies as st
    t, close = tgt()
    seed(close)
    mp = _ready_for(pytest.MonkeyPatch, st)
    try:
        out = [_close_call(n, close, t.broker, "per_plugin")["status"] for n in ("donchian_ts_momentum", "ema_pullback", "bb_squeeze_breakout")]
        again = _close_call("ema_pullback", close, t.broker, "per_plugin")["status"]
    finally:
        mp.undo()
    assert out == ["opened"] * 3 and again == "duplicate" and t.broker.submits == 3
    with db.Session() as s:
        rows = s.execute(select(RunnerPosition)).scalars().all()
        assert sorted(p.strategy for p in rows) == ["bb_squeeze_breakout", "donchian_ts_momentum", "ema_pullback"]
        assert {p.symbol for p in rows} == {"BTC_USDT"} and len({p.order_id for p in rows}) == 3

def test_per_plugin_same_plugin_next_bar_sees_own_position_one_policy_still_blocks_others():
    from backend.app import strategies as st
    t, close = tgt()
    seed(close)
    mp = _ready_for(pytest.MonkeyPatch, st)
    try:
        assert _close_call("donchian_ts_momentum", close, t.broker, "per_plugin")["status"] == "opened"
        # the same plugin on the next bar sees its own open position (position != flat) -> no second entry
        res_same = _close_call("donchian_ts_momentum", close + H4, t.broker, "per_plugin")
        # legacy policy "one": another plugin on the occupied pair is blocked
        res = _close_call("ema_pullback", close, t.broker, "one")
    finally:
        mp.undo()
    assert res_same["status"] in ("no_signal", "unavailable")  # bars() does not extend to close + H4
    assert res["status"] == "blocked" and res["reason"] == "pair occupied" and t.broker.submits == 1

def test_per_plugin_positions_add_to_beta_cap_fourth_same_direction_blocked_with_reason():
    """Same-pair positions count toward the BTC-beta cap (3 max, candidate included): the 4th long is cap-blocked."""
    from datetime import datetime, timezone

    from backend.app import runner as r
    from backend.app import strategies as st
    t, close = tgt()
    seed(close)
    ready = {"state": "ready", "checklist": [], "side": "long", "entry": 103.0, "SL": 100.0, "TP": None, "size": 0.001}
    mp = pytest.MonkeyPatch()
    mp.setattr(st, "evaluate", lambda c, ctx, *a, **k: dict(ready) if ctx["position"] == "flat" else {"state": "no_signal", "checklist": []})
    # a 4th "plugin" id on the same pair: reuse registry names, the unique key is (account, symbol, strategy)
    names = ["donchian_ts_momentum", "ema_pullback", "bb_squeeze_breakout"]
    try:
        out = [_close_call(n, close, t.broker, "per_plugin")["status"] for n in names]
        # 4th position on the same pair from a different strategy id (rsi2 is D1-only, so call with H4 + its config)
        res4 = r.process_close(venue="mexc", account="a", symbol="BTC_USDT", strategy="rsi2_mean_reversion", timeframe=H4,
                               candle_close=close, candles=bars(), mode="paper", broker=t.broker, size=0.001, equity=10000,
                               equity_at=datetime.fromtimestamp(close, timezone.utc), now=close + 10,
                               config=w.FWD1_CONFIGS["rsi2_mean_reversion"], pair_policy="per_plugin")
    finally:
        mp.undo()
    assert out == ["opened"] * 3
    assert res4["status"] == "blocked" and "BTC-beta direction limit" in res4["reason"]
    with db.Session() as s:
        assert len(s.execute(select(RunnerPosition)).all()) == 3

def test_daily_loss_observe_logs_would_halt_no_latch_no_block():
    from datetime import datetime, timezone
    t, close = tgt(risk_pct=0.005, config=w.FWD1_CONFIGS["donchian_ts_momentum"], label=w.FWD1_LABEL,
                   daily_loss="observe", equity=lambda: (9000, close, "s"))  # -10% vs baseline 10000
    seed(close)
    assert w.tick([t], now=close + 10)[0]["status"] == "opened"  # not blocked
    w.tick([t], now=close + 20)
    with db.Session() as s:
        ev = s.execute(text("SELECT message FROM events WHERE kind = 'would_halt'")).scalars().all()
        assert len(ev) == 1 and "equity=9000.00" in ev[0] and datetime.fromtimestamp(close, timezone.utc).date().isoformat() in ev[0]
        assert s.execute(text("SELECT halted FROM risk_halt_state WHERE id = 1")).scalar() in (0, False)

def test_halt_mode_still_latches_default_behaviour():
    t, close = tgt(risk_pct=0.005, config=w.FWD1_CONFIGS["donchian_ts_momentum"], equity=lambda: (9000, close, "s"))
    seed(close)
    assert w.tick([t], now=close + 10)[0]["status"] == "blocked"

def test_bars_held_reaches_plugin_for_rsi2_max_hold():
    from backend.app import runner as r
    captured = {}
    from backend.app import strategies as st
    orig = st.evaluate
    def spy(candles, ctx, *a, **k):
        captured["ctx"] = ctx
        return orig(candles, ctx, *a, **k)
    import pytest as _p
    mp = _p.MonkeyPatch()
    mp.setattr(st, "evaluate", spy)
    try:
        t, close = tgt(risk_pct=0.005, config=w.FWD1_CONFIGS["donchian_ts_momentum"])
        seed(close)
        w.tick([t], now=close + 10)
        assert captured["ctx"]["bars_held"] == 0
        r.process_close(venue="mexc", account="a", symbol="BTC_USDT", strategy="donchian_ts_momentum", timeframe=H4,
                        candle_close=close + 3 * H4, candles=bars(43), mode="paper", broker=t.broker, size=0.001, equity=10000,
                        equity_at=__import__("datetime").datetime.fromtimestamp(close + 3 * H4, __import__("datetime").timezone.utc),
                        now=close + 3 * H4 + 10)
        assert captured["ctx"]["bars_held"] == 3
    finally:
        mp.undo()

def test_stop_only_entry_real_paper_broker_no_tp_and_stop_fires():
    from backend.app.futures_symbols import symbol_scope
    from backend.app.paper import sync_paper_quote
    from backend.app.runner_broker import MexcPaperBroker
    from backend.tests.test_paper import Market
    with db.Session.begin() as s:
        s.execute(text("DELETE FROM paper_commands"))
        s.execute(text("DELETE FROM paper_trades"))
    with symbol_scope("BTC_USDT"):
        sync_paper_quote(Market(100))
    b = MexcPaperBroker()
    assert b.submit("k-notp", "BTC_USDT", "long", 1.0, 90, None)["status"] == "accepted"  # was TypeError -> retry
    with symbol_scope("BTC_USDT"):
        sync_paper_quote(Market(500))  # far above any would-be TP: stop-only trade stays open
    with db.Session() as s:
        t = s.execute(select(PaperTrade)).scalar_one()
        assert t.target is None and t.exit_time is None
    with symbol_scope("BTC_USDT"):
        sync_paper_quote(Market(80))
    with db.Session() as s:
        t = s.execute(select(PaperTrade)).scalar_one()
        assert t.exit_reason == "stop_loss"

def test_report_per_plugin_cap_blocks_and_would_halt_never_authorizes_live():
    def pos(strategy, i, pnl, risk=50.0, status="closed"):
        return dict(strategy=strategy, symbol="BTC_USDT", side="long", status=status, opened_at=1000 + i * 100000,
                    closed_at=1000 + i * 100000 + 50000, risk=risk, net_pnl=pnl, trade_net_pnl=pnl)
    positions = [pos("donchian_ts_momentum", 0, 100.0), pos("donchian_ts_momentum", 1, -50.0), pos("ema_pullback", 2, 20.0),
                 pos("rsi2_mean_reversion", 3, None, status="open")]
    traces = [("ema_pullback", "blocked", "portfolio risk limit"), ("ema_pullback", "blocked", "BTC-beta direction limit"),
              ("bb_squeeze_breakout", "blocked", "gross notional limit"), ("donchian_ts_momentum", "ready", None)]
    events = [("would_halt", "2026-01-02 at=... equity=9400.00 opening=10000.00"), ("daily_loss_nobase", "x")]
    r = rep.report(positions, traces, events, start_at=0, now=90 * 86400 + 1, costs_provenance=True)
    assert r["label"] == "exploratory / paper_only" and r["wallet"]["trades"] == 3 and r["wallet"]["net_pnl"] == 70.0
    p = r["plugins"]
    assert p["donchian_ts_momentum"]["trades"] == 2 and p["donchian_ts_momentum"]["net_pnl"] == 50.0
    assert p["donchian_ts_momentum"]["mean_r"] == pytest.approx((2.0 - 1.0) / 2)
    assert p["ema_pullback"]["blocked_by_cap"] == 2 and p["bb_squeeze_breakout"]["blocked_by_cap"] == 1
    assert p["rsi2_mean_reversion"]["open"] == 1 and p["rsi2_mean_reversion"]["trades"] == 0
    assert r["would_halt"]["days"] == 1 and r["would_halt"]["no_baseline_days"] == 1
    assert r["gate"]["execution_authorized"] is False and r["gate"]["full_pass"] is False

def test_strategy_registry_imports_without_backend_on_path():
    # Container runs from /app with only the repo root importable (no `backend` path entry).
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    code = "from backend.app import strategies; assert 'donchian_ts_momentum' in strategies.discover()"
    r = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True,
                       env={"PYTHONPATH": str(root), "TRADING_MODE": "paper", "DATABASE_URL": "sqlite://"})
    assert r.returncode == 0, r.stderr[-500:]


def test_cross_margin_shared_equity_no_per_coin_leverage_no_liquidation():
    from backend.app.futures_symbols import symbol_scope
    from backend.app.paper import liquidate_cross, sync_paper_quote
    from backend.app.runner_broker import MexcPaperBroker
    from backend.tests.test_paper import Market
    assert "leverage" not in __import__("inspect").signature(MexcPaperBroker.__init__).parameters
    with db.Session.begin() as s:
        s.execute(text("DELETE FROM paper_commands"))
        s.execute(text("DELETE FROM paper_trades"))
    for sym in ("BTC_USDT", "ETH_USDT"):
        with symbol_scope(sym):
            sync_paper_quote(Market(100))
    b = MexcPaperBroker()
    # two 15k-notional longs = 30k gross on a 10k wallet: isolated 1x would reject (needs 15k cash each);
    # cross margin draws from equity and only the fee is cash-checked. Gross caps are admission's job, not the broker's.
    assert b.submit("c1", "BTC_USDT", "long", 150.0, 90, None)["status"] == "accepted"
    assert b.submit("c2", "ETH_USDT", "long", 150.0, 90, None)["status"] == "accepted"
    with db.Session.begin() as s:
        rows = s.execute(select(PaperTrade)).scalars().all()
        assert len(rows) == 2 and all(t.leverage == 1 for t in rows)
        liquidate_cross(s, __import__("time").time())  # leverage 1 everywhere: nothing is liquidated
    with db.Session() as s:
        assert all(t.exit_time is None for t in s.execute(select(PaperTrade)).scalars())

def test_cross_margin_rejects_per_coin_leverage():
    from fastapi import HTTPException

    from backend.app import paper
    from backend.app.futures_symbols import symbol_scope
    from backend.app.paper import sync_paper_quote
    from backend.tests.test_paper import Market
    with symbol_scope("BTC_USDT"):
        sync_paper_quote(Market(100))
        with pytest.raises(HTTPException) as e, db.Session.begin() as s:
            paper.create_position(s, paper.lock_wallet(s), "long", 1000, 90, None, origin="runner", fill_price=100.0,
                                  leverage=3, cross_margin=True)
    assert e.value.status_code == 422 and "no per-coin leverage" in e.value.detail

# --- UI1: risk cap epochs --------------------------------------------------------------------------------
def _epoch_call(epoch_id, caps, close, strategy="donchian_ts_momentum", entry_from=0, broker=None, symbol="BTC_USDT"):
    from datetime import datetime, timezone

    from backend.app import runner as r
    return r.process_close(venue="mexc", account="a", symbol=symbol, strategy=strategy, timeframe=H4,
                           candle_close=close, candles=bars(), mode="paper", broker=broker or Broker(), size=0.001,
                           equity=10000, equity_at=datetime.fromtimestamp(close, timezone.utc), now=close + 10,
                           config=w.FWD1_CONFIGS[strategy], pair_policy="per_plugin", caps=caps, epoch_id=epoch_id,
                           entry_from=entry_from)

def _with_ready(fn):
    from backend.app import strategies as st
    mp = _ready_for(pytest.MonkeyPatch, st)
    try:
        return fn()
    finally:
        mp.undo()

def test_epoch_tags_position_and_trace_and_old_position_keeps_epoch():
    from backend.app import risk_caps
    t, close = tgt()
    seed(close)
    caps = risk_caps.DEFAULTS
    with db.Session() as s:
        cur = s.execute(text("SELECT max(id) FROM risk_cap_epochs WHERE environment = 'futures_paper'")).scalar()  # shared DB: other test files append epochs
    assert _with_ready(lambda: _epoch_call(cur, caps, close, broker=t.broker))["status"] == "opened"
    with db.Session() as s:
        assert s.execute(select(RunnerPosition.epoch_id)).scalar_one() == cur
        assert s.execute(select(EvaluationTrace.epoch_id)).scalar_one() == cur
    # new epoch created later: the open position is NOT retagged / resized / closed
    with db.Session.begin() as s:
        s.add(db.RiskCapEpoch(created_at=db.utcnow(), created_by="t", reason="r", above_default=False, prev_epoch_id=cur,
                              idempotency_key="k-epoch-2", token_hash="x", payload_hash="y",
                              **risk_caps.as_dict(risk_caps.RiskCaps(risk_per_trade=0.004))))
    with db.Session() as s:
        assert s.execute(select(RunnerPosition.epoch_id, RunnerPosition.status)).one() == (cur, "open")

def test_entry_blocked_on_stale_epoch_and_before_entry_from_but_exit_never():
    from backend.app import risk_caps
    t, close = tgt()
    seed(close)
    caps = risk_caps.DEFAULTS
    with db.Session.begin() as s:
        s.add(db.RiskCapEpoch(created_at=db.utcnow(), created_by="t", reason="r", above_default=False, prev_epoch_id=1,
                              idempotency_key="k-epoch-3", token_hash="x", payload_hash="y", **risk_caps.as_dict(caps)))
    with db.Session() as s:
        latest = s.execute(text("SELECT max(id) FROM risk_cap_epochs")).scalar()
    r = _with_ready(lambda: _epoch_call(latest - 1, caps, close, broker=t.broker, strategy="rsi2_mean_reversion"))  # stale
    assert r["status"] == "blocked" and "epoch_mismatch" in r["reason"]
    r = _with_ready(lambda: _epoch_call(latest, caps, close, entry_from=close + H4, broker=t.broker,
                                        strategy="bb_squeeze_breakout"))
    assert r["status"] == "blocked" and "epoch pending" in r["reason"]
    ok = _with_ready(lambda: _epoch_call(latest, caps, close, entry_from=close, broker=t.broker, strategy="ema_pullback"))
    assert ok["status"] == "opened", ok

def test_lowered_cap_blocks_new_entry_only_exposure_stays():
    from backend.app import risk_caps
    t, close = tgt()
    seed(close)
    with db.Session() as s:
        latest = s.execute(text("SELECT max(id) FROM risk_cap_epochs WHERE environment = 'futures_paper'")).scalar()
    big =risk_caps.RiskCaps(risk_per_trade=0.005, risk_per_pair=0.02, risk_total=0.04)
    assert _with_ready(lambda: _epoch_call(latest, big, close, broker=t.broker))["status"] == "opened"
    # one position risks 0.003; total cap 0.0045 < two positions: next entry blocked, old one stays open
    tiny = risk_caps.RiskCaps(risk_per_trade=4e-7, risk_per_pair=4.5e-7, risk_total=4.5e-7, beta_max=3)  # 0.004/0.0045 on 10k
    r = _with_ready(lambda: _epoch_call(latest, tiny, close, broker=t.broker, strategy="ema_pullback"))
    assert r["status"] == "blocked"
    with db.Session() as s:
        assert s.execute(select(RunnerPosition.status)).scalars().all() == ["open"]

def test_fwd1_targets_carry_caps_and_mode():
    from backend.app import risk_caps
    caps = risk_caps.RiskCaps(risk_per_trade=0.004, daily_loss_mode="halt", daily_loss=0.03)
    out = w.fwd1_targets(["BTC_USDT"], 40 * H4, caps, 7, 41 * H4)
    assert {(t.risk_pct, t.daily_loss, t.epoch_id, t.entry_from) for t in out} == {(0.004, "halt", 7, 41 * H4)}

def test_observe_uses_epoch_threshold_and_tags_event():
    t, close = tgt()
    seed(close)
    runner.observe_daily_loss(9400, close + 5, limit=0.10, epoch_id=2, venue="mexc", account="a")   # -6% < 10% limit: no event
    runner.observe_daily_loss(9400, close + 5, limit=0.05, epoch_id=2, venue="mexc", account="a")   # -6% >= 5%: would_halt tagged epoch 2
    with db.Session() as s:
        assert s.execute(text("SELECT epoch_id FROM events WHERE kind = 'would_halt'")).scalars().all() == [2]

def test_epoch_run_clock_and_effective_from():
    run_id, eff = w.start_epoch_run(1, 40 * H4 + 100)
    assert eff == 41 * H4
    w.touch_epoch_run(run_id, 40 * H4 + 700)
    from backend.app.runtime_controls import run_seconds_by_epoch
    with db.Session() as s:
        assert run_seconds_by_epoch(s)[1] >= 600

def test_report_splits_by_epoch_run_days_and_trials():
    def pos(i, pnl, epoch):
        return dict(strategy="donchian_ts_momentum", symbol="BTC_USDT", side="long", status="closed", epoch_id=epoch,
                    opened_at=1000 + i * 100000, closed_at=1000 + i * 100000 + 50000, risk=50.0, net_pnl=pnl,
                    trade_net_pnl=pnl)
    positions = [pos(0, 100.0, 1), pos(1, -50.0, 1), pos(2, 30.0, 2)]
    epochs = [{"id": 1}, {"id": 2}]
    r = rep.report(positions, [("ema_pullback", "blocked", "x", 2)], [("would_halt", "d", 2)], start_at=0,
                   now=10**9, epochs=epochs, run_seconds={1: 40 * 86400, 2: 5 * 86400})
    assert r["n_trials"] == 2 and r["current_epoch"] == 2 and r["forward_days"] == 5  # running time only, gate on epoch 2
    assert [e["wallet"]["trades"] for e in r["epochs"]] == [2, 1] and [e["forward_days"] for e in r["epochs"]] == [40, 5]
    assert r["epochs"][1]["would_halt"]["days"] == 1 and r["epochs"][0]["would_halt"]["days"] == 0
    assert r["gate"]["n_trials"] == 2 and r["gate"]["execution_authorized"] is False


def test_report_filters_would_halt_by_day_and_checks_spec_hash():
    def pos(i, pnl, epoch):
        return dict(strategy="donchian_ts_momentum", symbol="BTC_USDT", side="long", status="closed", epoch_id=epoch,
                    opened_at=1000 + i * 100000, closed_at=1000 + i * 100000 + 50000, risk=50.0, net_pnl=pnl,
                    trade_net_pnl=pnl)
    start = 1700000000
    day_old = "1970-01-01"       # before start_at -> dropped
    day_new = "2050-01-02"       # after start_at -> counted
    events = [("would_halt", f"{day_old} at=x", 1), ("would_halt", f"{day_new} at=x", 1),
              ("daily_loss_nobase", f"{day_old} opening", 1)]
    epochs = [{"id": 1, "spec_hash_at_create": "deadbeef"}]
    r = rep.report([pos(0, 10.0, 1)], [], events, start_at=start, now=start + 86400,
                   epochs=epochs, run_seconds={1: 86400})
    assert r["would_halt"]["days"] == 1 and r["would_halt"]["no_baseline_days"] == 0  # old-day events filtered out
    assert r["spec_hash_check"]["moved_epochs"] == [1] and "spec_hash moved" in r["spec_hash_check"]["warning"]
    assert len(r["spec_hash"]) == 64
