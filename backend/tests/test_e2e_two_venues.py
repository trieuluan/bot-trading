"""C11-A: E2E over both venues (MEXC paper + Exness demo) for runner + brain. sqlite + fixtures only.

No network, no Postgres, no EXNESS_DATA_ENABLED, no Exness account. Strategy evaluation is stubbed to a
deterministic `ready` signal (entry 100, stop 99, size from ctx) so risk = size * quote_to_account and the tests
exercise caps, brain gates, labels and PnL reconciliation, not strategy maths. Production code is untouched.
"""
import random
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from backend.app import brain, db, runner
from backend.app.db import EvaluationTrace, RunnerPosition, WorkspaceCandle
from backend.app.evaluation_trace import feature_snapshot
from backend.app.forex_conversion import conversion_to_usd
from backend.app.main import app
from backend.app.market import Candle
from backend.app.runner_broker import ExnessDemoBroker, _net_pnl_from_deals
from backend.tests.test_runner import H4, Broker
from bot import runner_worker as w

FOMC_CLOSE = int(datetime(2026, 3, 18, 20, 0, tzinfo=timezone.utc).timestamp())  # FOMC 18:00 UTC, inside +/-4h
QUIET_CLOSE = int(datetime(2026, 3, 16, 20, 0, tzinfo=timezone.utc).timestamp())  # no macro event nearby
EQUITY = 10000.0

@pytest.fixture(autouse=True)
def clean(monkeypatch):
    with db.Session.begin() as s:
        for t in ("runner_evaluations", "runner_positions", "equity_snapshots", "runner_heartbeats", "evaluation_traces"):
            s.execute(text(f"DELETE FROM {t}"))
        s.execute(text("UPDATE risk_halt_state SET halted = false, reason = NULL"))
    ready = {"state": "ready", "checklist": [], "side": "long", "entry": 100.0, "SL": 99.0, "TP": None}
    monkeypatch.setattr(runner.strategies, "evaluate", lambda c, ctx, *a, **k: (
        {**ready, "size": ctx["size"], "side": ctx["config"].get("side", "long")} if ctx["position"] == "flat"
        else {"state": "no_signal", "checklist": []}))

def bars(close, n=40):
    return [Candle(close - (n - i) * H4, 100, 100.5, 99.5, 100, 1) for i in range(n)]

def pc(close=QUIET_CLOSE, **kw):
    close = kw.get("candle_close", close)
    args = dict(venue="mexc", account="m", symbol="BTC_USDT", strategy="donchian_ts_momentum", timeframe=H4,
                candle_close=close, candles=bars(close), mode="paper", broker=Broker(), size=10, equity=EQUITY,
                equity_at=datetime.fromtimestamp(close, timezone.utc), now=close + 10, daily_loss="observe")
    args.update(kw)
    return runner.process_close(**args)

def occupy(symbol, side, risk, notional, *, account="m", venue="mexc"):
    with db.Session.begin() as s:
        s.add(RunnerPosition(id=f"x-{account}-{symbol}", venue=venue, account=account, symbol=symbol,
                             strategy="donchian_ts_momentum", side=side, status="open", size=1.0, entry=100.0, stop=99.0,
                             risk=risk, notional=notional, order_id=f"k-{symbol}", stop_on_broker=True))

def beta_series(close, symbols, correlated):
    """90d H4 closes: alts either clone BTC (beta) or are independent random walks (non-beta)."""
    n = 90 * 86400 // H4 + 1
    times = [close - (n - 1 - i) * H4 for i in range(n)]
    def walk(seed, scale=1.0):
        rng, p, out = random.Random(seed), 100.0, []
        for _ in range(n):
            p *= 1 + rng.gauss(0, 0.01)
            out.append(p * scale)
        return out
    btc = walk(1)
    out = {"BTC_USDT": list(zip(times, btc))}
    for i, sym in enumerate(symbols):
        out[sym] = list(zip(times, [p * 2 for p in btc] if correlated else walk(100 + i)))
    return out

# --- risk caps: MEXC futures ----------------------------------------------------------------------------
def test_mexc_per_trade_cap_0_5_percent():
    assert pc(size=51)["reason"] == "order risk limit"  # 51 > 0.5% of 10000
    assert pc(QUIET_CLOSE + H4, size=50)["status"] == "opened"

def test_mexc_total_cap_4_percent_with_non_beta_alts():
    syms = [f"A{i}_USDT" for i in range(8)]
    beta = beta_series(QUIET_CLOSE, syms + ["NEW_USDT", "NEW2_USDT"], correlated=False)
    for i, sym in enumerate(syms[:7]):
        occupy(sym, "long", 50.0, 100.0)  # 7 x 0.5% = 3.5%; uncorrelated alts never count against btc_beta
    assert pc(symbol="NEW_USDT", size=50, beta_candles=beta)["status"] == "opened"  # exactly 4.0% -> allowed
    res = pc(symbol="NEW2_USDT", size=1, beta_candles=beta)
    assert res["status"] == "blocked" and res["reason"] == "portfolio risk limit"  # 4.0% + epsilon

def test_mexc_btc_beta_cluster_limit_same_side_only():
    syms = ["A_USDT", "B_USDT", "C_USDT"]
    beta = beta_series(QUIET_CLOSE, syms + ["D_USDT"], correlated=True)
    for sym in syms:
        occupy(sym, "long", 10.0, 100.0)
    res = pc(symbol="D_USDT", size=10, beta_candles=beta)
    assert res["reason"] == "BTC-beta direction limit"  # 4th long beta position
    short = pc(QUIET_CLOSE + H4, symbol="D_USDT", size=10, beta_candles=beta, config={"version": 1, "strategy": "donchian_ts_momentum", "side": "short"})
    assert short["status"] == "opened"  # opposite direction does not count

def test_mexc_unknown_beta_data_counts_as_beta_fail_closed():
    for sym in ("A_USDT", "B_USDT", "C_USDT"):
        occupy(sym, "long", 10.0, 100.0)
    assert pc(symbol="D_USDT", size=10, beta_candles={})["reason"] == "BTC-beta direction limit"

# --- risk caps: Exness forex ------------------------------------------------------------------------------
def _usdjpy(now, *, bid=150.0, ask=150.02, age=900):
    t = now - age
    with db.Session.begin() as s:
        for kind, px in (("bid", bid), ("ask", ask)):
            s.add(WorkspaceCandle(workspace_id="exness_forex", symbol="USDJPY", timeframe="15m", price_type=kind,
                                  time=t - 900, open=px, high=px, low=px, close=px, tick_volume=1))

def test_forex_jpy_risk_converted_to_usd():
    now = QUIET_CLOSE + 10
    _usdjpy(now)
    conv = conversion_to_usd("JPY", now=now)
    assert conv["verified"] and float(conv["rate"]) == pytest.approx(1 / 150.0)
    res = pc(venue="exness", account="e", symbol="USDJPY", mode="demo", c6_passed=True, size=1000,
             quote_to_account=float(conv["rate"]))
    assert res["status"] == "opened"
    with db.Session() as s:
        pos = s.execute(select(RunnerPosition)).scalar_one()
    assert pos.risk == pytest.approx(1000 / 150.0) and pos.notional == pytest.approx(100 * 1000 / 150.0)

def test_forex_currency_cluster_limit_and_usd_per_trade_cap():
    for sym in ("EURUSD", "EURGBP", "EURJPY"):
        occupy(sym, "long", 5.0, 100.0, account="e", venue="exness")
    kw = dict(venue="exness", account="e", mode="demo", c6_passed=True, cluster="currency")
    assert pc(symbol="EURCHF", size=5, **kw)["reason"] == "currency direction limit"  # 4th long EUR
    assert pc(symbol="GBPUSD", size=5, **kw)["status"] == "opened"  # long GBP / short USD (2 shorts) still fine
    # per-trade 0.5% is measured in USD after conversion: 100 quote-units at 0.5 -> 50 USD == cap
    assert pc(symbol="AUDNZD", size=101, quote_to_account=0.5, **kw)["reason"] == "order risk limit"
    assert pc(QUIET_CLOSE + H4, symbol="AUDNZD", size=101, quote_to_account=1.0, **kw)["reason"] == "order risk limit"
    assert pc(symbol="AUDCAD", size=100, quote_to_account=0.5, **kw)["status"] == "opened"

# --- Tier-1 physical gates through the worker tick ------------------------------------------------------------
def target(venue, close, *, mode, symbol, quote=None, features=True, **kw):
    spread_quote = quote or {"bid": 100.0, "ask": 100.01, "time": close - 5}
    def feats(tf, c, rows, q, beta):
        return brain.compute_brain_features(venue=venue, symbol=symbol, as_of=c, timeframe=tf, eval_candles=rows,
                                            h4_candles=rows, quote=q)
    args = dict(venue=venue, account="m" if venue == "mexc" else "e", symbol=symbol, strategy="donchian_ts_momentum",
                mode=mode, broker=Broker(), candles=lambda tf, c: bars(c), quote=lambda: spread_quote,
                equity=lambda: (EQUITY, close, "s"), size=10, timeframes=(H4,), min_bars=0, daily_loss="observe",
                features_fn=feats if features else None)
    args.update(kw)
    t = w.Target(args.pop("venue"), args.pop("account"), args.pop("symbol"), args.pop("strategy"), args.pop("mode"),
                 args.pop("broker"), args.pop("candles"), args.pop("quote"), args.pop("equity"), args.pop("size"), **args)
    t.broker.stop_capable = True
    return t

def trace_of(symbol):
    with db.Session() as s:
        return s.scalars(select(EvaluationTrace).where(EvaluationTrace.symbol == symbol)).one()

VENUES = [("mexc", "paper", "BTC_USDT"), ("exness", "demo", "EURUSD")]

@pytest.mark.parametrize("venue,mode,symbol", VENUES)
def test_macro_window_observe_records_would_block_but_trades(venue, mode, symbol):
    t = target(venue, FOMC_CLOSE, mode=mode, symbol=symbol, gate_mode="observe")
    res = w.tick([t], now=FOMC_CLOSE + 10, c6_passed=lambda: True)
    assert [r["status"] for r in res] == ["opened"]
    snap = trace_of(symbol).snapshot
    assert snap["would_block"] == ["macro_window"] and snap["blocked_reason"] is None
    assert snap["features"]["macro_safe"]["value"] == 0

@pytest.mark.parametrize("venue,mode,symbol", VENUES)
def test_macro_window_enforce_blocks(venue, mode, symbol):
    t = target(venue, FOMC_CLOSE, mode=mode, symbol=symbol, gate_mode="enforce")
    res = w.tick([t], now=FOMC_CLOSE + 10, c6_passed=lambda: True)
    assert res[0]["status"] == "blocked" and res[0]["reason"] == "brain_gate:macro_window"
    assert t.broker.submits == 0

@pytest.mark.parametrize("venue,mode,symbol", VENUES)
def test_quiet_window_has_no_would_block(venue, mode, symbol):
    t = target(venue, QUIET_CLOSE, mode=mode, symbol=symbol, gate_mode="enforce")
    assert w.tick([t], now=QUIET_CLOSE + 10, c6_passed=lambda: True)[0]["status"] == "opened"
    snap = trace_of(symbol).snapshot
    assert snap["would_block"] == [] and snap["features"]["macro_safe"]["value"] == 1

def test_macro_window_is_four_hours_inclusive_of_boundary():
    from backend.app import macro_calendar as m
    fomc = int(datetime(2026, 3, 18, 18, 0, tzinfo=timezone.utc).timestamp())
    assert not m.is_macro_safe(fomc - 4 * 3600 + 1) and m.is_macro_safe(fomc - 4 * 3600)
    assert not m.is_macro_safe(fomc + 4 * 3600 - 1) and m.is_macro_safe(fomc + 4 * 3600)
    assert not m.is_macro_safe(int(datetime(2028, 1, 1, tzinfo=timezone.utc).timestamp()))  # outside coverage: fail closed

def test_rollover_gate_exness_only_at_21_utc():
    at = int(datetime(2026, 3, 17, 21, 0, tzinfo=timezone.utc).timestamp())
    for ts in (at, at + 3600):  # 21:00 and 22:00 UTC
        for venue, expect in (("exness", ["rollover_window"]), ("mexc", [])):
            f = brain.compute_brain_features(venue=venue, symbol="EURUSD", as_of=ts, timeframe=H4, eval_candles=bars(ts))
            assert f["utc_session"]["value"] == "rollover"
            assert brain.evaluate_physical_gates(venue=venue, features=f) == expect
    for ts in (at - 3600, at - 1):  # 20:00 and 20:59:59 UTC: not rollover
        before = brain.compute_brain_features(venue="exness", symbol="EURUSD", as_of=ts, timeframe=H4, eval_candles=bars(ts))
        assert brain.evaluate_physical_gates(venue="exness", features=before) == []
    d1 = brain.compute_brain_features(venue="exness", symbol="EURUSD", as_of=at + 3 * 3600, timeframe=86400, eval_candles=bars(at))
    assert brain.evaluate_physical_gates(venue="exness", features=d1) == []  # D1 close 00:00 UTC
    # NOTE: known limit. H4/D1 closes land on 00/04/08/12/16/20 UTC, never 21-23, so this gate cannot fire from an
    # H4/D1 evaluation (gate stays observe). 20:00 UTC is the US-afternoon close, not rollover; not widened on purpose.

@pytest.mark.parametrize("venue,mode,symbol", VENUES)
def test_rollover_gate_does_not_fire_from_h4_runner_close_2000(venue, mode, symbol):
    """Documents the known limit: runner H4 close 20:00 UTC never gets rollover_window, on either venue."""
    t = target(venue, QUIET_CLOSE, mode=mode, symbol=symbol, gate_mode="observe")
    assert w.tick([t], now=QUIET_CLOSE + 10, c6_passed=lambda: True)[0]["status"] == "opened"
    snap = trace_of(symbol).snapshot
    assert snap["features"]["utc_session"]["value"] == "ny"
    assert "rollover_window" not in snap["would_block"]

@pytest.mark.parametrize("venue,mode,symbol", VENUES)
def test_cost_to_risk_gate_wide_spread(venue, mode, symbol):
    wide = {"bid": 100.0, "ask": 103.0, "time": QUIET_CLOSE - 5}
    t = target(venue, QUIET_CLOSE, mode=mode, symbol=symbol, quote=wide, gate_mode="observe")
    assert w.tick([t], now=QUIET_CLOSE + 10, c6_passed=lambda: True)[0]["status"] == "opened"  # observe: trades anyway
    snap = trace_of(symbol).snapshot
    assert snap["would_block"] == ["high_cost_to_risk"] and snap["features"]["cost_to_risk"]["value"] > 0.08

def test_cost_to_risk_missing_quote_is_not_a_gate_and_mexc_models_cost():
    f = brain.compute_brain_features(venue="exness", symbol="EURUSD", as_of=QUIET_CLOSE, timeframe=H4, eval_candles=bars(QUIET_CLOSE))
    assert "cost_to_risk" not in f  # exness without a quote: no feature, never fabricated
    m = brain.compute_brain_features(venue="mexc", symbol="BTC_USDT", as_of=QUIET_CLOSE, timeframe=H4, eval_candles=bars(QUIET_CLOSE))
    assert m["cost_to_risk"]["source"] == "mexc_modeled_cost"
    stale = brain.compute_brain_features(venue="exness", symbol="EURUSD", as_of=QUIET_CLOSE, timeframe=H4,
                                         eval_candles=bars(QUIET_CLOSE), quote={"bid": 100, "ask": 100.1, "time": QUIET_CLOSE - 301})
    assert "cost_to_risk" not in stale

# --- shadow_counterfactual stays separate from fills --------------------------------------------------------------
def test_shadow_counterfactual_separate_from_executed_pnl():
    # executed MEXC paper trade: +5 on risk 50 -> +0.1R
    assert pc(size=50)["status"] == "opened"
    with db.Session() as s:
        pos = s.execute(select(RunnerPosition)).scalar_one()
    runner.close_position(pos.id, "manual", Broker(), QUIET_CLOSE + 99)
    # blocked (enforce) entry on another pair: becomes a shadow counterfactual
    assert pc(symbol="ETH_USDT", size=10, would_block=["macro_window"], gate_mode="enforce")["status"] == "blocked"
    future = [Candle(QUIET_CLOSE, 100, 100.5, 98.0, 99.0, 1)]  # low 98 <= stop 99 -> shadow_sl, -1R
    with db.Session.begin() as s:
        assert brain.advance_shadow_traces(s, market="mexc", symbol="ETH_USDT", candles=future, timeframe=H4) == 1
        assert brain.advance_shadow_traces(s, market="mexc", symbol="BTC_USDT", candles=future, timeframe=H4) == 0  # fills untouched
    with db.Session() as s:
        real, shadow = trace_of("BTC_USDT"), trace_of("ETH_USDT")
    assert real.label["source"] == "test" and real.label["r_multiple"] == pytest.approx(0.1)
    assert shadow.order_id is None and shadow.label["source"] == "shadow_counterfactual"
    assert shadow.label["r_multiple"] == pytest.approx(-1.0)
    with db.Session() as s:
        assert s.execute(select(RunnerPosition)).scalars().all()[0].net_pnl == 5.0  # PnL ledger has no shadow row
        assert len(s.execute(select(RunnerPosition)).scalars().all()) == 1
    st = {x["id"]: x for x in TestClient(app).get("/api/brain/strategies").json()["strategies"]}["donchian_ts_momentum"]
    assert st["paper"]["trades"] == 1 and st["paper"]["mean_r"] == pytest.approx(0.1)
    assert st["demo"]["trades"] == 0
    assert st["shadow_counterfactual"]["trades"] == 1 and st["shadow_counterfactual"]["mean_r"] == pytest.approx(-1.0)
    assert st["would_block_count"] == 1

# --- Exness net PnL reconciliation (profit + commission + swap) ------------------------------------------------------
DEALS = [
    {"deal": {"deal_id": "1", "position_id": "777", "type": "open", "instrument": "EURUSD", "direction": "buy", "volume": "0.01", "commission": {"amount": "-0.35"}, "swap": {"amount": "0"}}},
    {"deal": {"deal_id": "2", "position_id": "777", "type": "close", "instrument": "EURUSD", "volume": "0.01", "profit": {"amount": "15.0"},
              "commission": {"amount": "-0.35"}, "swap": {"amount": "-1.10"}}},
]

class ExnessFake(Broker):
    def submit(self, key, symbol, side, size, stop, target):
        self.submits += 1
        self.orders[key] = {"broker_order_id": "777", "stop_attached": True}
        return {"status": "accepted", **self.orders[key]}

def _demo_broker(deals):
    client = SimpleNamespace(api=SimpleNamespace(account_id="e"), snapshot=lambda: {"positions": [], "orders": []})
    return ExnessDemoBroker(client, lambda *_: None, lambda *_a: iter(deals))

def test_exness_net_pnl_is_profit_plus_commission_plus_swap():
    assert _net_pnl_from_deals([d["deal"] for d in DEALS]) == pytest.approx(13.20)
    assert _net_pnl_from_deals([d["deal"] for d in DEALS[:1]]) is None  # no close deal yet
    assert _net_pnl_from_deals([{"type": "close", "profit": None}]) is None  # unknown profit -> unknown net

def test_exness_broker_stop_exit_reconciles_net_pnl_and_label():
    res = pc(venue="exness", account="e", symbol="EURUSD", mode="demo", c6_passed=True, size=50, broker=ExnessFake())
    assert res["status"] == "opened"
    runner.recover("e", _demo_broker([d for d in DEALS]), QUIET_CLOSE + 999)  # broker-side stop closed it
    with db.Session() as s:
        pos = s.execute(select(RunnerPosition)).scalar_one()
        label = s.get(EvaluationTrace, pos.trace_id).label
    assert pos.status == "closed" and pos.net_pnl == pytest.approx(13.20)
    assert label["source"] == "broker_stop_reconcile" and label["r_multiple"] == pytest.approx(13.20 / 50)

def test_exness_unknown_net_pnl_closes_without_label_fail_closed():
    pc(venue="exness", account="e", symbol="EURUSD", mode="demo", c6_passed=True, size=50, broker=ExnessFake())
    bad = [DEALS[0], {"deal": {**DEALS[1]["deal"], "profit": None}}]
    runner.recover("e", _demo_broker(bad), QUIET_CLOSE + 999)
    with db.Session() as s:
        pos = s.execute(select(RunnerPosition)).scalar_one()
        assert pos.status == "closed" and pos.net_pnl is None
        assert s.get(EvaluationTrace, pos.trace_id).label is None

def test_exness_execution_api_net_pnl_matches(monkeypatch):
    from backend.app.db import ExnessDeal
    monkeypatch.setenv("EXNESS_ACCOUNT_ID", "acc1")
    monkeypatch.setenv("EXNESS_SYMBOLS", "EURUSD")
    with db.Session.begin() as s:
        for d in DEALS:
            deal = {**d["deal"], "instrument": "EURUSD", "volume": "0.01", "price": "1.1",
                    "direction": "buy" if d["deal"]["type"] == "open" else "sell", "event_time": int(d["deal"]["deal_id"]) + 1000}
            s.add(ExnessDeal(account="acc1", deal_id=deal["deal_id"], position_id="777", event_time=deal["event_time"], snapshot=deal))
    res = TestClient(app).get("/api/workspaces/exness_forex/execution", params={"symbol": "EURUSD"})
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["closed_count"] == 1 and data["broker_profit"] == 13.2
    assert data["positions"][0]["pnl"] == pytest.approx(13.20)

# --- fail-closed ----------------------------------------------------------------------------------------------------------
def test_missing_candles_fail_closed_both_venues():
    for venue, mode, acct, sym in (("mexc", "paper", "m", "BTC_USDT"), ("exness", "demo", "e", "EURUSD")):
        b = Broker()
        kw = dict(venue=venue, mode=mode, account=acct, symbol=sym, broker=b, c6_passed=True)
        assert pc(candles=[], **kw)["reason"] == "missing_candle:no_data_yet"
        c2 = QUIET_CLOSE + H4
        assert pc(c2, candles=bars(c2)[:-1], **kw)["reason"].startswith("missing_candle:")  # last bar absent
        c3 = QUIET_CLOSE + 2 * H4
        gappy = [c for i, c in enumerate(bars(c3)) if i != 20]
        assert pc(c3, candles=gappy, **kw)["reason"].startswith("missing_candle:gap")
        assert b.submits == 0
    with db.Session() as s:
        assert s.execute(select(RunnerPosition)).first() is None

def test_missing_quote_blocks_entry_via_health():
    t = target("mexc", QUIET_CLOSE, mode="paper", symbol="BTC_USDT", quote=None)
    t.quote = lambda: None
    res = w.tick([t], now=QUIET_CLOSE + 10)
    assert res[0]["status"] == "blocked" and "stale_quote" in res[0]["reason"] and t.broker.submits == 0

def test_missing_equity_blocks_entry_via_health():
    t = target("mexc", QUIET_CLOSE, mode="paper", symbol="BTC_USDT")
    t.equity = lambda: None
    res = w.tick([t], now=QUIET_CLOSE + 10)
    assert res[0]["status"] == "blocked" and "equity_unavailable" in res[0]["reason"]

@pytest.mark.parametrize("age", [None, 7200])  # no conversion candle / stale conversion candle
def test_missing_or_stale_conversion_blocks_forex_entry(age):
    now = QUIET_CLOSE + 10
    if age:
        _usdjpy(now, age=age)
    conv = conversion_to_usd("JPY", now=now)
    assert conv["verified"] is False and conv["rate"] is None
    t = target("exness", QUIET_CLOSE, mode="demo", symbol="USDJPY",
               quote_to_account=lambda: conv["rate"] and float(conv["rate"]))
    res = w.tick([t], now=now, c6_passed=lambda: True)
    assert res[0]["status"] == "blocked" and "conversion_unavailable" in res[0]["reason"] and t.broker.submits == 0

def test_exness_demo_blocked_without_c6_and_opens_with_it():
    t = target("exness", QUIET_CLOSE, mode="demo", symbol="EURUSD")
    res = w.tick([t], now=QUIET_CLOSE + 10)  # default c6_passed -> False
    assert res[0]["reason"] == "C6 not passed" and t.broker.submits == 0
    t2 = target("exness", QUIET_CLOSE + H4, mode="demo", symbol="EURUSD", broker=t.broker)
    assert w.tick([t2], now=QUIET_CLOSE + H4 + 10, c6_passed=lambda: True)[0]["status"] == "opened"

def test_feature_snapshot_rejects_future_dated_feature():
    with pytest.raises(ValueError):
        feature_snapshot(QUIET_CLOSE, {"atr": {"value": 1.0, "as_of": QUIET_CLOSE + 1, "source": "x"}})

# --- MEXC paper wallet, real MexcPaperBroker ----------------------------------------------------------------------------------
def test_mexc_paper_broker_round_trip_labels_net_pnl():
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
    assert pc(size=1, broker=b)["status"] == "opened"
    with db.Session() as s:
        pos = s.execute(select(RunnerPosition)).scalar_one()
    assert pos.stop_on_broker is True and pos.broker_order_id
    runner.close_position(pos.id, "manual", b, QUIET_CLOSE + 99)
    with db.Session() as s:
        pos = s.get(RunnerPosition, pos.id)
        label = s.get(EvaluationTrace, pos.trace_id).label
    assert pos.status == "closed" and pos.net_pnl is not None and pos.net_pnl < 0  # round-trip pays fees + slippage
    assert label["source"] == "mexc_paper" and label["r_multiple"] == pytest.approx(pos.net_pnl / pos.risk)
