#!/usr/bin/env python3
"""RULE1: hard-rule analysis on replay-labels.sqlite. Local, read-only, stdlib only.

  analyze_replay_rules.py config   OUT_DIR   # freeze split + hypotheses (no R touched), writes rule1-config.json
  analyze_replay_rules.py train    OUT_DIR   # descriptives (train-region R only), CV, bootstrap, DSR/PBO
  analyze_replay_rules.py holdout  OUT_DIR   # ONE-SHOT: refuses to run twice (rule1-holdout.consumed)
  analyze_replay_rules.py selfcheck

Labels are NOT cost-calibrated: research only, not gate evidence.
"""
import hashlib
import json
import os
import random
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app.research_validation import (Trial, TrialLog, cluster_decisions,  # noqa: E402,F401
                                             deflated_sharpe, pbo_cscv)

DB = Path(os.environ.get("RESEARCH_DATA_DIR", "/Users/louis/Development/bot-trading-data/research")) / "replay-labels.sqlite"
DAY = 86400
BOUNDARY = {"mexc": int(datetime(2025, 11, 12, tzinfo=timezone.utc).timestamp()),
            "exness": int(datetime(2026, 8, 1, tzinfo=timezone.utc).timestamp())}
PURGE = 5 * DAY  # purge + embargo = horizon 5d
BLOCK = 7 * DAY  # bootstrap / independence unit (>= horizon)
SESSIONS = ["asia", "london", "ny", "overlap"]
# Pre-registered hypotheses: id -> (feature, physical rationale, population, candidate params). Veto semantics below.
HYP = {
    "H1_session": ("f_utc_session", "illiquid/trend-hostile session: veto one session", "ready", SESSIONS),
    "H2_room": ("room_to_run_r", "target too close to nearest obstacle: veto room < t (R)", "all", [0.6, 0.8, 1.0, 1.2, 1.5, 2.0]),
    "H3_macro": ("f_macro_safe", "within +-4h of high-impact news: veto macro_safe == 0", "ready", ["unsafe"]),
    "H4_atr_regime": ("f_atr_regime", "volatility regime: veto one regime", "ready", ["expansion", "contraction"]),
    "H5_er": ("f_er_h4", "choppy market (low efficiency ratio): veto er_h4 < t; trend strategies only", "ready_trend", [0.1, 0.2, 0.3, 0.4]),
}
NOT_TESTED = ["atr", "bandwidth", "btc_correlation", "funding", "cost_to_risk", "currency_strength"]
BOOT = 2000
SEED = 20261210


def sha(o):
    return hashlib.sha256(json.dumps(o, sort_keys=True).encode()).hexdigest()


def load():
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    rows = [dict(r) for r in c.execute("select * from replay_rows")]
    for r in rows:
        r["closed"] = r["label_closed_at"] if r["label_closed_at"] is not None else r["as_of"] + (r["horizon_bars"] or 30) * r["timeframe"]
    return rows


def split(r):
    b = BOUNDARY[r["venue"]]
    if r["as_of"] >= b + PURGE:
        return "train"
    if r["as_of"] >= b:
        return "embargo"
    return "holdout" if r["closed"] < b - PURGE else "purged"


def mean(x):
    return sum(x) / len(x) if x else None


def vetoed(rule, p, r):
    f = HYP[rule][0]
    v = r[f]
    if rule == "H1_session" or rule == "H4_atr_regime":
        return v == p
    if rule == "H2_room":
        return v < p
    if rule == "H3_macro":
        return v == 0
    if rule == "H5_er":
        return v < p
    raise KeyError(rule)


def applicable(rule, r):
    pop = HYP[rule][2]
    f = r[HYP[rule][0]]
    if r["label_r"] is None or f is None:
        return False
    if pop == "ready" or pop == "ready_trend":
        if r["state"] != "ready":
            return False
    if pop == "ready_trend" and r["strategy"] == "rsi2_mean_reversion":
        return False
    return True


def diff_stats(rows, rule, p):
    """kept-minus-vetoed mean R (D>0 => veto helps) with counts."""
    k = [r["label_r"] for r in rows if not vetoed(rule, p, r)]
    v = [r["label_r"] for r in rows if vetoed(rule, p, r)]
    return {"n_kept": len(k), "n_veto": len(v), "mean_kept": mean(k), "mean_veto": mean(v),
            "D": (mean(k) - mean(v)) if k and v else None}


def week(r):
    return r["as_of"] // BLOCK


def boot_ci(rows, rule, p, rng, reps=BOOT):
    """Week-block bootstrap of D (resample 7d blocks; absorbs cross-symbol correlation)."""
    blocks = defaultdict(lambda: [0.0, 0, 0.0, 0])
    for r in rows:
        b = blocks[week(r)]
        if vetoed(rule, p, r):
            b[2] += r["label_r"]; b[3] += 1
        else:
            b[0] += r["label_r"]; b[1] += 1
    arr = list(blocks.values())
    if len(arr) < 4:
        return None
    out = []
    for _ in range(reps):
        sk = nk = sv = nv = 0
        for _ in arr:
            b = arr[rng.randrange(len(arr))]
            sk += b[0]; nk += b[1]; sv += b[2]; nv += b[3]
        if nk and nv:
            out.append(sk / nk - sv / nv)
    if len(out) < reps * 0.8:
        return None
    out.sort()
    return [out[int(0.025 * len(out))], out[int(0.975 * len(out)) - 1], len(arr)]


def tertiles(rows):
    d = sorted({r["as_of"] // DAY for r in rows})
    lo, hi = d[0], d[-1] + 1
    edges = [lo + (hi - lo) * i // 3 for i in range(4)]
    return [(edges[i] * DAY, edges[i + 1] * DAY) for i in range(3)]


def in_fold(r, lo, hi):  # purged: no overlap with neighbours
    return r["as_of"] >= lo + PURGE and r["closed"] <= hi


MINN = 10


def cv_score(train, rule, p):
    """per venue mean of fold D over 3 purged temporal folds; score = min across venues."""
    per = {}
    for v in ("mexc", "exness"):
        rv = [r for r in train if r["venue"] == v and applicable(rule, r)]
        if not rv:
            return None, {}
        ds = []
        for lo, hi in tertiles([r for r in train if r["venue"] == v]):
            s = diff_stats([r for r in rv if in_fold(r, lo, hi)], rule, p)
            ds.append(s["D"] if s["n_kept"] >= MINN and s["n_veto"] >= MINN else None)
        per[v] = ds
    means = []
    for v in per:
        ok = [d for d in per[v] if d is not None]
        if not ok:
            return None, per
        means.append(sum(ok) / len(ok))
    return min(means), per


# ------------------------------------------------------------------ stages
def cmd_config(out):
    cfg = {"db": str(DB), "boundary_utc": {v: datetime.fromtimestamp(b, timezone.utc).isoformat() for v, b in BOUNDARY.items()},
           "boundary_epoch": BOUNDARY, "purge_embargo_days": 5, "bootstrap_block_days": 7, "bootstrap_reps": BOOT, "seed": SEED,
           "split_rule": {"holdout": "as_of < boundary-5d AND label_closed_at < boundary-5d (pre-exposure region, opened once at the end)",
                          "purged": "pre-boundary rows whose label closes within 5d of boundary (dropped)",
                          "embargo": "boundary <= as_of < boundary+5d (dropped)",
                          "train": "as_of >= boundary+5d (exposed region); 3 contiguous time tertiles per venue = periods/folds"},
           "population": "label_r not null (censored dropped); rules H1,H3,H4,H5 on state=ready; H2 on all states with room_to_run_r",
           "keep_criteria": "D>0 in both venues, >=2/3 periods D>0 per venue (each fold >=10 kept & >=10 vetoed), pooled-venue block-bootstrap CI reported",
           "hypotheses": {k: {"feature": v[0], "why": v[1], "population": v[2], "params": v[3]} for k, v in HYP.items()},
           "trials_registered": sum(len(v[3]) for v in HYP.values()), "not_tested": NOT_TESTED,
           "disclosure": "before this freeze the agent ran an exploratory aggregate query showing mean label_r by venue/strategy/side/state and pooled by utc_session over ALL regions (incl. holdout region). No threshold/rule was derived from it; hypotheses are physical priors."}
    cfg["hash"] = sha(cfg)
    Path(out, "rule1-config.json").write_text(json.dumps(cfg, indent=1, default=str))
    print("config frozen", cfg["hash"], "trials", cfg["trials_registered"])


def need_cfg(out):
    p = Path(out, "rule1-config.json")
    if not p.exists():
        sys.exit("run config first")
    cfg = json.loads(p.read_text())
    h = cfg.pop("hash")
    if sha(cfg) != h:
        sys.exit("config hash mismatch")
    return cfg


def indep_count(rows):
    """overlap-bridged clusters over all symbols (strategy+venue+side); 7d blocks with signals."""
    spans = sorted((r["as_of"], r["closed"]) for r in rows)
    n, cur = 0, None
    for a, e in spans:
        if cur is not None and a <= cur:
            cur = max(cur, e)
        else:
            n += 1; cur = e
    return n, len({week(r) for r in rows})


def descriptives(rows, with_r, label):
    g = defaultdict(list)
    for r in rows:
        g[(r["venue"], r["strategy"], r["side"])].append(r)
    out = []
    for k in sorted(g):
        rs = g[k]
        cl = len({r["cluster_id"] for r in rs if r["state"] == "ready"})
        d = {"venue": k[0], "strategy": k[1], "side": k[2], "signals": len(rs), "ready": sum(r["state"] == "ready" for r in rs),
             "store_clusters_ready": cl, "bridged_all_symbols": indep_count([r for r in rs if r["state"] == "ready"])[0] if cl else 0,
             "week_blocks": indep_count([r for r in rs if r["state"] == "ready"])[1] if cl else 0,
             "session": {s: sum(r["f_utc_session"] == s for r in rs) for s in SESSIONS},
             "regime": {s: sum(r["f_atr_regime"] == s for r in rs) for s in ("expansion", "contraction")}}
        if with_r:
            lab = [r["label_r"] for r in rs if r["label_r"] is not None and r["state"] == "ready"]
            d["mean_R_ready"] = mean(lab); d["win_ready"] = mean([x > 0 for x in lab]) if lab else None
            d["n_ready_labeled"] = len(lab)
            d["R_by_session"] = {s: mean([r["label_r"] for r in rs if r["state"] == "ready" and r["label_r"] is not None and r["f_utc_session"] == s]) for s in SESSIONS}
            d["R_by_regime"] = {s: mean([r["label_r"] for r in rs if r["state"] == "ready" and r["label_r"] is not None and r["f_atr_regime"] == s]) for s in ("expansion", "contraction")}
            d["R_by_year"] = {y: mean([r["label_r"] for r in rs if r["state"] == "ready" and r["label_r"] is not None and datetime.fromtimestamp(r["as_of"], timezone.utc).year == y]) for y in sorted({datetime.fromtimestamp(r["as_of"], timezone.utc).year for r in rs})}
        out.append(d)
    return out


def cmd_train(out):
    need_cfg(out)
    rows = load()
    for r in rows:
        r["split"] = split(r)
    train = [r for r in rows if r["split"] == "train" and r["label_r"] is not None]
    cnt = defaultdict(int)
    for r in rows:
        cnt[(r["venue"], r["split"])] += 1
    res = {"split_counts": {f"{k[0]}|{k[1]}": v for k, v in sorted(cnt.items())}}
    # counts-only for ALL regions (no R); R stats for train only
    res["desc_counts_all_regions"] = descriptives(rows, False, "all")
    res["desc_train"] = descriptives(train, True, "train")
    res["desc_counts_holdout_region"] = descriptives([r for r in rows if r["split"] == "holdout"], False, "hold")
    rng = random.Random(SEED)
    trials, matrix, chosen, rule_res = [], {}, {}, {}
    weeks = sorted({week(r) for r in train})
    log_entries = []
    for rule, (feat, why, pop, params) in HYP.items():
        scored = []
        for p in params:
            s, per = cv_score(train, rule, p)
            scored.append((p, s, per))
        valid = [x for x in scored if x[1] is not None]
        best = max(valid, key=lambda x: x[1]) if valid else None
        rule_res[rule] = {"scored": [{"p": p, "cv_score": s, "fold_D": per} for p, s, per in scored], "chosen": best[0] if best else None}
        for p in params:
            sub = [r for r in train if applicable(rule, r)]
            kept_by_week = defaultdict(list)
            for r in sub:
                if not vetoed(rule, p, r):
                    kept_by_week[week(r)].append(r["label_r"])
            ret = [mean(kept_by_week[w]) if kept_by_week.get(w) else 0.0 for w in weeks]
            log_entries.append(Trial(trial_id=f"{rule}:{p}", config_hash=sha([rule, p]), oos_returns=tuple(ret), periods_per_year=52.0))
        if not best:
            rule_res[rule]["verdict"] = "no valid param (insufficient data per fold)"
            continue
        p = best[0]
        sub = [r for r in train if applicable(rule, r)]
        ven = {v: diff_stats([r for r in sub if r["venue"] == v], rule, p) for v in ("mexc", "exness")}
        for v in ven:
            rv = [r for r in sub if r["venue"] == v]
            ven[v]["ci95"] = boot_ci(rv, rule, p, rng)
            pdn = []
            for lo, hi in tertiles([r for r in train if r["venue"] == v]):
                s = diff_stats([r for r in rv if in_fold(r, lo, hi)], rule, p)
                pdn.append(s["D"] if s["n_kept"] >= MINN and s["n_veto"] >= MINN else None)
            ven[v]["period_D"] = pdn
            ven[v]["periods_pos"] = sum(1 for d in pdn if d is not None and d > 0)
        pooled = diff_stats(sub, rule, p)
        pooled["ci95"] = boot_ci(sub, rule, p, rng)
        reasons = []
        for v in ven:
            if ven[v]["D"] is None or ven[v]["D"] <= 0:
                reasons.append(f"{v} D<=0/undefined")
            if ven[v]["periods_pos"] < 2:
                reasons.append(f"{v} periods_pos={ven[v]['periods_pos']}<2/3")
        rule_res[rule].update({"venue": ven, "pooled": pooled, "keep": not reasons, "reject_reasons": reasons})
        # per-strategy sign (secondary)
        rule_res[rule]["by_strategy_D"] = {s: diff_stats([r for r in sub if r["strategy"] == s], rule, p)["D"]
                                           for s in sorted({r["strategy"] for r in sub})}
        if rule_res[rule]["keep"]:
            chosen[rule] = p
    log = TrialLog(log_entries)
    log.lock()
    dsr = {}
    for rule, r in rule_res.items():
        if r.get("chosen") is not None:
            try:
                dsr[rule] = deflated_sharpe(log, selected_id=f"{rule}:{r['chosen']}")
            except Exception as e:  # noqa: BLE001
                dsr[rule] = {"status": "error", "reason": str(e)}
    nb = 12
    mat = []
    for t in log:
        rs = list(t.oos_returns)
        step = max(1, len(rs) // nb)
        mat.append([mean(rs[i * step:(i + 1) * step]) for i in range(nb)])
    res.update({"rules": rule_res, "dsr": dsr, "pbo": pbo_cscv(mat), "n_trials": len(log), "n_weeks_train": len(weeks),
                "kept_rules": chosen, "trial_log_hash": log.locked_hash})
    Path(out, "rule1-train.json").write_text(json.dumps(res, indent=1, default=str))
    print(json.dumps({"kept": chosen, "n_trials": len(log), "pbo": res["pbo"]}, default=str))


def cmd_holdout(out):
    cfg = need_cfg(out)
    tr = json.loads(Path(out, "rule1-train.json").read_text())
    flag = Path(out, "rule1-holdout.consumed")
    if flag.exists():
        sys.exit("HOLDOUT ALREADY CONSUMED; refusing")
    kept = tr["kept_rules"]
    if not kept:
        print("no rule kept on train: holdout NOT opened (nothing to test; stays unconsumed)")
        return
    flag.write_text(datetime.now(timezone.utc).isoformat())
    rows = [r for r in load() if True]
    for r in rows:
        r["split"] = split(r)
    hold = [r for r in rows if r["split"] == "holdout" and r["label_r"] is not None]
    rng = random.Random(SEED + 1)
    res = {"rules": {}}
    for rule, p in kept.items():
        sub = [r for r in hold if applicable(rule, r)]
        e = {"p": p, "pooled": diff_stats(sub, rule, p), "ci95": boot_ci(sub, rule, p, rng), "venue": {}, "year": {}}
        for v in ("mexc", "exness"):
            rv = [r for r in sub if r["venue"] == v]
            e["venue"][v] = dict(diff_stats(rv, rule, p), ci95=boot_ci(rv, rule, p, rng))
        for y in sorted({datetime.fromtimestamp(r["as_of"], timezone.utc).year for r in sub}):
            e["year"][y] = diff_stats([r for r in sub if datetime.fromtimestamp(r["as_of"], timezone.utc).year == y], rule, p)
        res["rules"][rule] = e
    Path(out, "rule1-holdout.json").write_text(json.dumps(res, indent=1, default=str))
    print(json.dumps(res, default=str)[:2000])


def selfcheck():
    mk = lambda **k: dict({"venue": "mexc", "strategy": "x", "state": "ready", "label_r": 0.0, "as_of": 0, "closed": 0,
                           "f_utc_session": "asia", "f_atr_regime": "expansion", "f_er_h4": .5, "f_macro_safe": 1,
                           "room_to_run_r": 2.0}, **k)
    rs = [mk(label_r=-1.0, f_utc_session="asia", as_of=i * BLOCK) for i in range(20)] + [mk(label_r=1.0, f_utc_session="ny", as_of=i * BLOCK) for i in range(20)]
    s = diff_stats(rs, "H1_session", "asia")
    assert s["D"] == 2.0 and s["n_veto"] == 20
    ci = boot_ci(rs, "H1_session", "asia", random.Random(1), 200)
    assert ci and ci[0] > 0
    assert split(mk(as_of=BOUNDARY["mexc"] - 40 * DAY, closed=BOUNDARY["mexc"] - 30 * DAY)) == "holdout"
    assert split(mk(as_of=BOUNDARY["mexc"] - 2 * DAY, closed=BOUNDARY["mexc"] + DAY)) == "purged"
    assert split(mk(as_of=BOUNDARY["mexc"] + DAY)) == "embargo"
    assert split(mk(as_of=BOUNDARY["mexc"] + 6 * DAY)) == "train"
    assert not applicable("H5_er", mk(strategy="rsi2_mean_reversion"))
    print("selfcheck ok")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["selfcheck"]:
        selfcheck()
    elif len(a) == 2 and a[0] in ("config", "train", "holdout"):
        {"config": cmd_config, "train": cmd_train, "holdout": cmd_holdout}[a[0]](a[1])
    else:
        sys.exit(__doc__)
