"""FWD1: independent-cluster count for the 4 plugins in ONE shared wallet, under the CURRENT admission rules.

Rules: per_plugin positions (one per (symbol, plugin), opposite sides allowed), risk 0.5%/trade (RISK = 0.005, not the
PORT /4), total risk 4%, <=3 same-direction per BTC-beta cluster, gross <= 2x, daily-loss latch OFF (observe-only),
cross margin (margin = equity: margin_rate 0). Data: PORT1 snapshot (MEXC H4, funding from 2025-06-16, costs estimated).
Exploratory / paper_only. Runs several full replays: slow (minutes each); run it detached.

usage: PORT1_DIR=<dir> python -m scripts.fwd1_cluster_shared out.json
"""
# ruff: noqa: I001  (portfolio_run import must precede app.* imports: it sets sys.path)
import gzip
import hashlib
import json
import os
import sys
import time
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from scripts import portfolio_run as pr
from app.portfolio_research import TRADERS, BetaView, decisions, run_portfolio
from app.research_validation import cluster_decisions

CLUSTER_RULE = "beta_gate_rule: every symbol is BTC-beta (research_validation.cluster_decisions with is_btc_beta=None)"

def load():
    src = Path(os.environ["PORT1_DIR"])
    b = json.loads((src / "portfolio-manifest-B.json").read_text())
    rows, digest = [], hashlib.sha256()
    with gzip.open(src / b["snapshot_file"], "rb") as f:
        for line in f:
            digest.update(line)
            rows.append(json.loads(line))
    if digest.hexdigest() != b["snapshot_stream_sha256"]:
        raise SystemExit("snapshot hash mismatch")
    return pr.build_mexc(rows), b["snapshot_stream_sha256"]

def run(data, selector, **extra):
    # cross margin: margin_rate ~0 (validator rejects exactly 0) so the isolated-margin check never binds;
    # the real limits (0.5% / 4% / beta 3 / gross 2x) stay in check_admission.
    bars = [replace(b, margin_rate=1e-9) for b in data["bars"]]
    return run_portfolio(bars, data["carry"], selector, 0, BetaView(data["beta"]), bar_seconds=pr.H4,
                         listing_start=data["listing"], grid="full", halt_on_missing_mark=False,
                         regime_daily=data["regime"], max_age=0, **extra)

def summarize(res, data, years, only=None):
    decs = [d for d in decisions(res, pr.H4, data["complete_from"]) if only is None or d.strategy_id == only]
    cl = cluster_decisions(decs)
    by_plugin = {}
    for name in sorted({d.strategy_id for d in decs}):
        sub = [d for d in decs if d.strategy_id == name]
        c = cluster_decisions(sub)
        by_plugin[name] = {"trades": len(sub), "clusters": len(c), "clusters_per_year": round(len(c) / years, 1)}
    per_year = Counter(datetime.fromtimestamp(c.start, timezone.utc).year for c in cl)
    rej = res.get("rejections_by_plugin", {})
    return {"trades": len(decs), "clusters": len(cl), "clusters_per_year": round(len(cl) / years, 1),
            "per_year": dict(sorted(per_year.items())), "by_plugin_when_clustered_alone": by_plugin,
            "median_span_days": round(sorted((c.end - c.start) / 86400 for c in cl)[len(cl) // 2], 1) if cl else None,
            "net_return": round((res["cash"] - 10000.0) / 10000.0, 4), "rejections_by_plugin": rej}

def main(out):
    t0 = time.time()
    data, sha = load()
    first = min(b.timestamp for b in data["bars"])
    last = max(b.timestamp for b in data["bars"])
    years = (last - first) / 86400 / 365.25
    common = dict(per_plugin=True, risk=0.005, daily_loss_limit=1.0)
    res = {"label": "exploratory / paper_only", "snapshot_stream_sha256": sha, "years": round(years, 2),
           "rules": {"per_plugin": True, "risk_per_trade": 0.005, "total_risk_cap": 0.04, "beta_limit": 3,
                     "gross_cap": 2.0, "daily_loss_latch": "off (observe)", "margin": "cross (equity), no liquidation",
                     "cluster_counting": CLUSTER_RULE},
           "costs": "estimated: MEXC 8 bps/side, 2 bps slippage, funding from 2025-06-16 (zero before)"}
    shared = run(data, "equal", **common)
    res["shared_wallet_4_plugins"] = summarize(shared, data, years)
    # Sub-clusters per plugin when sharing the wallet (what each plugin contributes), and the ward-off baseline:
    # each plugin ALONE in the account under the same rules (shows how much sharing/cap contention removes).
    res["alone_same_rules"] = {}
    for name in TRADERS:
        solo = run(data, f"only:{name}", **common)
        res["alone_same_rules"][name] = summarize(solo, data, years, only=name)
        print(name, "alone done", round(time.time() - t0), "s", flush=True)
    # Reference: the Donchian-alone count measured earlier used PORT1 sizing (risk /4) and the one-per-pair rule.
    res["reference_donchian_port1_rules"] = {"clusters_per_year": 25.1, "source": "fwd1-cluster-count.json (risk 0.125%, one position per pair)"}
    Path(out).write_text(json.dumps(res, indent=1, default=str) + "\n")
    print(json.dumps({k: res[k] for k in ("years", "shared_wallet_4_plugins")}, indent=1, default=str), flush=True)
    print("done", round(time.time() - t0), "s", flush=True)

if __name__ == "__main__":
    main(sys.argv[1])
