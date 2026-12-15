#!/usr/bin/env python3
"""LBL3: replay historical candles through the runner's code path -> features + shadow label (isolated SQLite).

RESEARCH ONLY. Labels use modeled cost, not Demo-calibrated fees/slippage: NOT gate evidence.
Never touches Postgres: DATABASE_URL is forced to an in-memory SQLite before any app import.
Inputs (read-only): mexc-public.sqlite, exness-public.sqlite under RESEARCH_DATA_DIR.
Output: a separate SQLite (replay_runs, replay_rows, replay_coverage). Only `ready` signals are stored;
coverage counts every evaluated close. Prints counts only, never R statistics (keeps holdout unseen).

    RESEARCH_DATA_DIR=... python3 scripts/replay_labels.py --out OUT.sqlite [--since 2021-01-01] [--workers 8]
"""
import argparse
import bisect
import hashlib
import json
import math
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["DATABASE_URL"] = "sqlite://"  # hard isolation: replay can never reach prod Postgres

from backend.app import brain, strategies  # noqa: E402
from backend.app.execution_policy import DEFAULT_POLICIES, build_execution_plan  # noqa: E402
from backend.app.exness_sessions import _closed_bucket  # noqa: E402
from backend.app.market import Candle  # noqa: E402
from backend.app.research_validation import Decision, cluster_decisions  # noqa: E402
from backend.app.risk_admission import btc_beta  # noqa: E402
from bot.runner_worker import (  # noqa: E402
    FWD1_CONFIGS,
    FWD1_TIMEFRAMES,
    MIN_BARS,
    aggregate,
    prepare_forex_candles,
)

SOURCE = "replay_historical"
H4, D1 = 14400, 86400
HORIZON = {H4: 30, D1: 5}  # runner_worker._advance_shadows
EXNESS_RAW_H4, EXNESS_RAW_D1, MEXC_BARS = 424, 2424, 400  # live read windows (_stored)
# Candidate holdout (never examined here): data before the regions already exposed by old studies.
EXPOSED_FROM = {"mexc": 1762941600, "exness": 1785603600}  # 2025-11-12 10:00, 2026-08-01 17:00 UTC
CCY_USD = {"JPY": "USDJPY", "CAD": "USDCAD", "CHF": "USDCHF"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS replay_runs(run_id TEXT PRIMARY KEY, created_at INT, git_sha TEXT, code_hash TEXT,
  store_hashes TEXT, params TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS replay_rows(
  run_id TEXT NOT NULL, source TEXT NOT NULL CHECK(source='replay_historical'),
  venue TEXT NOT NULL, symbol TEXT NOT NULL, strategy TEXT NOT NULL, strategy_version TEXT, config_hash TEXT,
  timeframe INT NOT NULL, as_of INT NOT NULL, side TEXT, entry REAL, stop REAL, target REAL,
  state TEXT, blocked_reason TEXT, room_to_run_r REAL,
  f_atr REAL, f_atr_regime TEXT, f_er_h4 REAL, f_bandwidth REAL, f_utc_session TEXT,
  f_macro_safe INT, f_currency_strength REAL, f_btc_corr REAL,
  f_cost_to_risk REAL, cost_src TEXT, f_funding REAL,
  label_r REAL, label_reason TEXT, label_closed_at INT, bars_to_label INT,
  horizon_bars INT, baseline2r_r REAL, label_cost_calibrated INT NOT NULL DEFAULT 0,
  is_btc_beta INT, gap_policy TEXT, region TEXT, cluster_id TEXT, fold_day INT, execution_entry REAL,
  PRIMARY KEY(run_id, venue, symbol, strategy, timeframe, as_of));
CREATE INDEX IF NOT EXISTS replay_rows_k ON replay_rows(strategy, venue, as_of);
CREATE TABLE IF NOT EXISTS replay_coverage(run_id TEXT, venue TEXT, symbol TEXT, strategy TEXT, timeframe INT,
  closes INT, warmup INT, market_closed INT, unavailable INT, no_signal INT, ready INT,
  missing_entry_quote INT, entry_mismatch INT, censored_horizon INT, missing_conversion INT, invalid_entry INT,
  PRIMARY KEY(run_id, venue, symbol, strategy, timeframe));
"""
ROW_COLS = ("run_id source venue symbol strategy strategy_version config_hash timeframe as_of side entry stop target "
            "state blocked_reason room_to_run_r f_atr f_atr_regime f_er_h4 f_bandwidth f_utc_session f_macro_safe "
            "f_currency_strength f_btc_corr f_cost_to_risk cost_src f_funding label_r label_reason label_closed_at "
            "bars_to_label horizon_bars baseline2r_r label_cost_calibrated is_btc_beta gap_policy region cluster_id "
            "fold_day execution_entry").split()


def _ro(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def load_mexc(path, since):
    db = _ro(path)
    out = {}
    for sym in [r[0] for r in db.execute("select distinct symbol from candles order by 1")]:
        for iv, tf in (("Hour4", H4), ("Day1", D1)):
            rows = db.execute("select time,open,high,low,close,volume from candles where symbol=? and interval=? "
                              "and time>=? order by time", (sym, iv, since)).fetchall()
            out[(sym, tf)] = [Candle(int(t), o, h, lo, c, float(v)) for t, o, h, lo, c, v in rows]
    return out


def load_exness(path, since):
    db = _ro(path)
    out = {}
    for sym in [r[0] for r in db.execute("select distinct symbol from candles where tf='H4' order by 1")]:
        for pt in ("bid", "ask"):
            rows = db.execute("select time,open,high,low,close,volume from candles where symbol=? and tf='H4' and "
                              "price_type=? and time>=? order by time", (sym, pt, since)).fetchall()
            out[(sym, pt)] = [Candle(int(t), o, h, lo, c, float(v or 0)) for t, o, h, lo, c, v in rows]
    return out


def window(rows, times, close, n):
    """Last n raw rows with time < close (what runner `_stored.read` returns)."""
    hi = bisect.bisect_left(times, close)
    return rows[max(0, hi - n):hi]


def future(rows, times, as_of):
    return rows[bisect.bisect_left(times, as_of):]


def label(planned, fut, tf, cost_r):
    """Same simulation `brain.advance_shadow_traces` uses; returns (r, reason, closed_at, bars) or None (censored)."""
    got = brain._simulate_planned_r(planned, fut, tf, HORIZON[tf], cost_r)
    if got is None:
        return None
    closed_at, r, _px, reason = got
    bars = sum(1 for b in fut if b.time + tf <= closed_at)
    return r, reason, int(closed_at), bars


def _row(run_id, venue, sym, name, tf, close, ev, plan, feats, cost_src, beta, gap_policy, region, fut,
         labels=None, execution_entry=None):
    cfg = FWD1_CONFIGS[name]
    planned = {"side": ev["side"], "entry": ev["entry"], "stop": ev["SL"], "target": ev["TP"]}
    cost_r = float((feats.get("cost_to_risk") or {}).get("value") or 0.0)
    base = plan.get("baseline_2r") if plan else None
    if labels is None:
        lab = label(planned, fut, tf, cost_r)
        b = brain._simulate_planned_r(base, fut, tf, HORIZON[tf], cost_r) if isinstance(base, dict) else None
        baseline = b[1] if b else None
    else:
        lab, baseline = labels

    def fv(k):
        return (feats.get(k) or {}).get("value")

    blocked = plan.get("blocked_reason") if plan else None
    return (run_id, SOURCE, venue, sym, name, ev.get("strategy_version"), ev.get("config_hash"), tf, close,
            ev["side"], ev["entry"], ev["SL"], ev["TP"], "blocked" if blocked else "ready", blocked,
            plan.get("room_to_run_r") if plan else None,
            fv("atr"), fv("atr_regime"), fv("er_h4"), fv("bandwidth"), fv("utc_session"), fv("macro_safe"),
            fv("currency_strength"), fv("btc_correlation"), fv("cost_to_risk"), cost_src, None,
            lab[0] if lab else None, lab[1] if lab else None, lab[2] if lab else None, lab[3] if lab else None,
            HORIZON[tf], baseline, 0, None if beta is None else int(beta), gap_policy, region, None,
            close // 86400, execution_entry)


def run_mexc(args):
    """One MEXC symbol, all 4 strategies; series are loaded once per worker."""
    path, sym, since, run_id = args
    data = load_mexc(path, since)
    times = {k: [c.time for c in v] for k, v in data.items()}
    # beta series: (close_ts, close) per symbol/tf
    bseries = {(s, tf): [(c.time + tf, c.close) for c in v] for (s, tf), v in data.items()}
    btimes = {k: [t for t, _ in v] for k, v in bseries.items()}
    rows_out, cov = [], {}
    for name, cfg in FWD1_CONFIGS.items():
        tf = FWD1_TIMEFRAMES[name][0]
        series, tms = data[(sym, tf)], times[(sym, tf)]
        c_key = ("mexc", sym, name, tf)
        cov[c_key] = dict(closes=0, warmup=0, market_closed=0, unavailable=0, no_signal=0, ready=0)
        h4s, h4t = data[(sym, H4)], times[(sym, H4)]
        d1s, d1t = data[(sym, D1)], times[(sym, D1)]
        need = 90 * 86400 // tf + 1
        for bar in series:
            close = bar.time + tf
            cc = cov[c_key]
            cc["closes"] += 1
            rows = window(series, tms, close, MEXC_BARS)
            if len(rows) < MIN_BARS[name]:
                cc["warmup"] += 1
                continue
            ctx = {"as_of": close, "interval": tf, "position": "flat", "size": 1.0, "bars_held": 0, "config": cfg}
            ev = strategies.evaluate(rows, ctx)
            if ev["state"] == "no_signal":
                cc["no_signal"] += 1
                continue
            if ev["state"] != "ready":
                cc["unavailable"] += 1
                continue
            cc["ready"] += 1
            beta_map = {}
            for s in {x[0] for x in bseries}:
                lst, ts = bseries[(s, tf)], btimes[(s, tf)]
                hi = bisect.bisect_right(ts, close)
                beta_map[s] = lst[max(0, hi - need):hi]
            h4_rows = rows if tf == H4 else window(h4s, h4t, close, MEXC_BARS)
            feats = brain.compute_brain_features(venue="mexc", symbol=sym, as_of=close, timeframe=tf,
                                                 eval_candles=rows, h4_candles=h4_rows, beta_candles=beta_map)
            d1_rows = None if tf == D1 else window(d1s, d1t, close, 120)
            plan = build_execution_plan(strategy=name, side=ev["side"], entry=ev["entry"], stop=ev["SL"],
                                        target=ev.get("TP"), as_of=close, candles_htf=rows, candles_d1=d1_rows,
                                        policy=DEFAULT_POLICIES.get(name))
            beta = btc_beta(sym, beta_map, close, tf)
            region = "pre_exposed" if close < EXPOSED_FROM["mexc"] else "exposed"
            rows_out.append(_row(run_id, "mexc", sym, name, tf, close, ev, plan, feats, "mexc_modeled_cost", beta,
                                 "contiguous", region, future(series, tms, close)))
    return rows_out, cov


def q2a_for(sym, bid_at):
    """Approximate quote->USD conversion for the commission term only (live uses the broker rate)."""
    quote = sym[3:]
    if quote == "USD" or sym == "XAUUSD":
        return 1.0
    if quote == "GBP":
        return bid_at("GBPUSD")
    px = bid_at(CCY_USD.get(quote, ""))
    return 1.0 / px if px else None


def exness_label(planned, bid_bars, ask_bars, as_of, tf, extra_cost, symbol="XAUUSD"):
    """Simulate only complete H4 trading buckets; regular closures do not consume horizon."""
    count = HORIZON[tf] * (tf // H4)
    bids = {c.time: c for c in bid_bars}
    asks = {c.time: c for c in ask_bars}
    paired = []
    t = as_of
    while len(paired) < count:
        if not _closed_bucket(t, H4, symbol):
            b, a = bids.get(t), asks.get(t)
            if not valid_quote_pair(b, a):
                return None
            paired.append((b, a))
        t += H4
    side, entry, stop, target = (planned.get(k) for k in ("side", "entry", "stop", "target"))
    if side not in ("long", "short") or entry is None or stop is None:
        return None
    risk = abs(entry - stop)
    if (not math.isfinite(risk) or risk <= 0 or
            (side == "long" and (stop >= entry or (target is not None and target <= entry))) or
            (side == "short" and (stop <= entry or (target is not None and target >= entry)))):
        return None
    sign = 1 if side == "long" else -1
    for i, (bid, ask) in enumerate(paired):
        bar = bid if side == "long" else ask
        sl = bar.low <= stop if side == "long" else bar.high >= stop
        tp = target is not None and (bar.high >= target if side == "long" else bar.low <= target)
        if sl or tp:
            level, reason = (stop, "shadow_sl") if sl else (target, "shadow_tp")
            # Stop gaps execute at the adverse opening quote; favorable TP gaps at the limit.
            px = min(level, bar.open) if sl and side == "long" else max(level, bar.open) if sl else level
            return (sign * (px - entry) / risk - extra_cost / risk, reason,
                    bar.time + H4, i // (tf // H4) + 1)
        if i == len(paired) - 1:
            return (sign * (bar.close - entry) / risk - extra_cost / risk, "horizon_close",
                    bar.time + H4, HORIZON[tf])
    return None


def valid_quote_pair(bid, ask):
    if bid is None or ask is None or bid.time != ask.time:
        return False
    values = [getattr(c, k) for c in (bid, ask) for k in ("open", "high", "low", "close")]
    if any(not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0 for v in values):
        return False
    return (bid.low <= min(bid.open, bid.close) <= max(bid.open, bid.close) <= bid.high
            and ask.low <= min(ask.open, ask.close) <= max(ask.open, ask.close) <= ask.high
            and bid.open <= ask.open and bid.close <= ask.close)


def run_exness(args):
    path, sym, since, run_id = args
    data = load_exness(path, since)
    symbols = sorted({s for s, _ in data})
    bid = {s: data[(s, "bid")] for s in symbols}
    bt = {s: [c.time for c in bid[s]] for s in symbols}
    ask = {s: data[(s, "ask")] for s in symbols}
    ask_by_time = {s: {c.time: c for c in ask[s]} for s in symbols}
    at = {s: [c.time for c in ask[s]] for s in symbols}
    rows_out, cov = [], {}

    def prep(s, tf, close):
        n = EXNESS_RAW_H4 if tf == H4 else EXNESS_RAW_D1
        return prepare_forex_candles(window(bid[s], bt[s], close, n), tf, close, s, verified_gaps=[])

    def bid_at(s, close):
        w = window(bid.get(s, []), bt.get(s, []), close, 1) if s in bid else []
        return w[-1].close if w and w[-1].time + H4 == close else None

    for name, cfg in FWD1_CONFIGS.items():
        tf = FWD1_TIMEFRAMES[name][0]
        c_key = ("exness", sym, name, tf)
        cov[c_key] = dict(closes=0, warmup=0, market_closed=0, unavailable=0, no_signal=0, ready=0)
        cc = cov[c_key]
        cc.update(missing_entry_quote=0, entry_mismatch=0, censored_horizon=0, missing_conversion=0, invalid_entry=0)
        closes = [c.time + H4 for c in bid[sym] if (c.time + H4) % tf == 0]
        for close in closes:
            cc["closes"] += 1
            rows = prep(sym, tf, close)
            if rows is None:
                cc["market_closed"] += 1
                continue
            if len(rows) < MIN_BARS[name]:
                cc["warmup"] += 1
                continue
            ctx = {"as_of": close, "interval": tf, "position": "flat", "size": 1.0, "bars_held": 0, "config": cfg}
            ev = strategies.evaluate(rows, ctx)
            if ev["state"] == "no_signal":
                cc["no_signal"] += 1
                continue
            if ev["state"] != "ready":
                cc["unavailable"] += 1
                continue
            cc["ready"] += 1
            fx_map = {}
            for s in symbols:
                p = prep(s, H4, close)
                if p:
                    fx_map[s] = p
            h4_rows = rows if tf == H4 else fx_map.get(sym, [])
            last = window(bid[sym], bt[sym], close, 1)[-1]
            ask_bar = ask_by_time[sym].get(last.time)
            quote = ({"bid": last.close, "ask": ask_bar.close, "time": close}
                     if last.time + H4 == close and valid_quote_pair(last, ask_bar) else None)
            q2a = q2a_for(sym, lambda s: bid_at(s, close))
            comm = 0.0 if sym == "XAUUSD" else 0.00007 / q2a if q2a and q2a > 0 else None
            feats = brain.compute_brain_features(venue="exness", symbol=sym, as_of=close, timeframe=tf,
                                                 eval_candles=rows, h4_candles=h4_rows, quote=quote,
                                                 commission_price=comm or 0.0, fee_rate=0.0, slip_rate=0.0001,
                                                 fx_h4_by_symbol=fx_map)
            d1_rows = None if tf == D1 else prepare_forex_candles(
                window(bid[sym], bt[sym], close, 720), D1, close, sym, verified_gaps=[])
            plan = build_execution_plan(strategy=name, side=ev["side"], entry=ev["entry"], stop=ev["SL"],
                                        target=ev.get("TP"), as_of=close, candles_htf=rows, candles_d1=d1_rows,
                                        policy=DEFAULT_POLICIES.get(name))
            # Signal uses closed bid bars; execution uses the next scheduled H4 open.
            lab, baseline, entry = None, None, None
            entry_time = close
            while _closed_bucket(entry_time, H4, sym):
                entry_time += H4
            pos = bisect.bisect_left(bt[sym], entry_time)
            entry_bid = bid[sym][pos] if pos < len(bid[sym]) and bid[sym][pos].time == entry_time else None
            entry_ask = ask_by_time[sym].get(entry_time)
            if not valid_quote_pair(entry_bid, entry_ask):
                cc["missing_entry_quote"] += 1
            elif comm is None:
                cc["missing_conversion"] += 1
                feats.pop("cost_to_risk", None)
            else:
                proposed = entry_ask.open if ev["side"] == "long" else entry_bid.open
                stop, target = ev["SL"], ev["TP"]
                if (not isinstance(stop, (int, float)) or not isinstance(target, (int, float)) or
                        not math.isfinite(stop) or not math.isfinite(target) or ev["side"] not in ("long", "short") or
                        (ev["side"] == "long" and not stop < proposed < target) or
                        (ev["side"] == "short" and not target < proposed < stop)):
                    cc["invalid_entry"] += 1
                else:
                    entry = proposed
                    planned = {"side": ev["side"], "entry": entry, "stop": stop, "target": target}
                    extra_cost = comm + 2 * entry_bid.open * 0.0001
                    # Bound reads by the number of available bars; label checks every scheduled bucket.
                    count = HORIZON[tf] * (tf // H4)
                    bi = bisect.bisect_left(bt[sym], entry_time)
                    ai = bisect.bisect_left(at[sym], entry_time)
                    fut_bid = bid[sym][bi:bi + count]
                    fut_ask = ask[sym][ai:ai + count]
                    lab = exness_label(planned, fut_bid, fut_ask, entry_time, tf, extra_cost, sym)
                    if lab is None:
                        cc["censored_horizon"] += 1
                    base = plan.get("baseline_2r") if plan else None
                    if isinstance(base, dict):
                        base_target = entry + (2 if ev["side"] == "long" else -2) * abs(entry - base["stop"])
                        result = exness_label({**base, "entry": entry, "target": base_target}, fut_bid, fut_ask,
                                              entry_time, tf, extra_cost, sym)
                        baseline = result[0] if result else None
            region = "pre_exposed" if close < EXPOSED_FROM["exness"] else "exposed"
            rows_out.append(_row(run_id, "exness", sym, name, tf, close, ev, plan, feats,
                                 "candle_close_approx" if quote else None, False,
                                 "no_unverified_bridge", region, [], labels=(lab, baseline), execution_entry=entry))
    return rows_out, cov


def assign_clusters(rows):
    """cluster_id per research_validation.cluster_decisions (per venue; research count only, costs not complete)."""
    stats = {}
    for venue in ("mexc", "exness"):
        idx = [i for i, r in enumerate(rows) if r["venue"] == venue]
        decisions = []
        for i in idx:
            r = rows[i]
            tf = r["timeframe"]
            end = r["label_closed_at"] if r["label_r"] is not None else r["as_of"] + HORIZON[tf] * tf
            decisions.append(Decision(r["strategy"], r["strategy_version"] or "1.0.0", r["symbol"],
                                      1 if r["side"] == "long" else -1, r["as_of"], r["as_of"], end,
                                      is_btc_beta=None if r["is_btc_beta"] is None else bool(r["is_btc_beta"]),
                                      outcome="closed" if r["label_r"] is not None else "censored",
                                      costs_complete=True, r_multiple=r["label_r"], fold=r["as_of"] // 86400))
        for k, cl in enumerate(cluster_decisions(decisions)):
            for m in cl.members:
                rows[idx[m]]["cluster_id"] = f"{venue}|{cl.strategy_id}|{k}"
            key = (venue, cl.strategy_id)
            s = stats.setdefault(key, {"clusters": 0, "closed": 0, "excluded": 0})
            s["clusters"] += 1
            s["closed"] += int(cl.counts)
            s["excluded"] += int(not cl.counts)
    return stats


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def code_hash():
    h = hashlib.sha256()
    for p in [Path(__file__), ROOT / "backend/app/brain.py", ROOT / "backend/app/execution_policy.py",
              *sorted((ROOT / "backend/app/strategies").glob("*.py"))]:
        h.update(p.read_bytes())
    return h.hexdigest()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--since", default="2021-01-01")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--venue", choices=("mexc", "exness", "both"), default="both")
    ap.add_argument("--symbols", default="")
    a = ap.parse_args(argv)
    d = Path(os.environ["RESEARCH_DATA_DIR"])
    since = int(time.mktime(time.strptime(a.since, "%Y-%m-%d"))) - time.timezone
    out = Path(a.out)
    if out.exists():
        raise SystemExit(f"refuse to overwrite {out}")
    run_id = time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]
    mp, ep = d / "mexc-public.sqlite", d / "exness-public.sqlite"
    only = set(filter(None, a.symbols.split(",")))
    jobs = []
    if a.venue in ("mexc", "both"):
        jobs += [(run_mexc, (str(mp), s, since, run_id)) for s in sorted(
            {r[0] for r in _ro(mp).execute("select distinct symbol from candles")}) if not only or s in only]
    if a.venue in ("exness", "both"):
        jobs += [(run_exness, (str(ep), s, since, run_id)) for s in sorted(
            {r[0] for r in _ro(ep).execute("select distinct symbol from candles where tf='H4'")})
            if not only or s in only]
    t0 = time.time()
    rows_all, cov_all = [], {}
    with ProcessPoolExecutor(a.workers) as ex:
        for rws, cov in [f.result() for f in [ex.submit(fn, arg) for fn, arg in jobs]]:
            rows_all += rws
            cov_all.update(cov)
    rows = [dict(zip(ROW_COLS, r)) for r in rows_all]
    stats = assign_clusters(rows)
    db = sqlite3.connect(out)
    db.executescript(SCHEMA)
    try:
        git_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except Exception:
        git_sha = None
    params = {"horizon": {"H4": 30, "D1": 5}, "windows": {"mexc": MEXC_BARS, "exness_h4": EXNESS_RAW_H4,
              "exness_d1": EXNESS_RAW_D1}, "since": a.since, "configs": FWD1_CONFIGS, "cost": "modeled, uncalibrated",
              "exposed_from": EXPOSED_FROM}
    db.execute("insert into replay_runs values (?,?,?,?,?,?,?)", (
        run_id, int(time.time()), git_sha, code_hash(),
        json.dumps({p.name: sha256_file(p) for p in (mp, ep) if p.exists()}), json.dumps(params),
        "RESEARCH ONLY. replay_historical labels, cost uncalibrated; not gate evidence."))
    db.executemany(f"insert into replay_rows({','.join(ROW_COLS)}) values ({','.join('?' * len(ROW_COLS))})",
                   [tuple(r[c] for c in ROW_COLS) for r in rows])
    db.executemany("insert into replay_coverage values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   [(run_id, v, s, n, tf, c["closes"], c["warmup"], c["market_closed"], c["unavailable"],
                     c["no_signal"], c["ready"], c.get("missing_entry_quote", 0), c.get("entry_mismatch", 0),
                     c.get("censored_horizon", 0), c.get("missing_conversion", 0), c.get("invalid_entry", 0)) for (v, s, n, tf), c in cov_all.items()])
    db.commit()
    db.close()
    print(json.dumps({"run_id": run_id, "rows": len(rows), "seconds": round(time.time() - t0),
                      "clusters": {f"{v}|{s}": x for (v, s), x in sorted(stats.items())}}, indent=1))


if __name__ == "__main__":
    main()
