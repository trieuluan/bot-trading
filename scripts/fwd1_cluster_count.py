"""FWD1: count independent event clusters of Donchian trades from the PORT1 snapshot (MEXC, equal, same run as PORT2 pnl-mexc).

usage: PORT1_DIR=<dir with portfolio-manifest-B.json + snapshot> python -m scripts.fwd1_cluster_count out.json
Exploratory / paper_only. Clusters follow research_validation.cluster_decisions (c0-decisions):
 - `beta`: every symbol treated as BTC-beta (what the gate does when correlation is missing; the gate's own rule).
 - `per_symbol` (is_btc_beta=False): upper bound, clusters per symbol only. Not the gate rule.
"""
# ruff: noqa: I001  (portfolio_run import must precede app.* imports: it sets sys.path)
import gzip
import hashlib
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from scripts import portfolio_run as pr  # also puts backend/ on sys.path (modules imported as `app.*`)
from app.portfolio_research import BetaView, run_portfolio
from app.research_validation import Decision, cluster_decisions

STRATEGY = "donchian_ts_momentum"

def trades():
    src = Path(os.environ["PORT1_DIR"])
    b = json.loads((src / "portfolio-manifest-B.json").read_text())
    rows, digest = [], hashlib.sha256()
    with gzip.open(src / b["snapshot_file"], "rb") as f:
        for line in f:
            digest.update(line)
            rows.append(json.loads(line))
    if digest.hexdigest() != b["snapshot_stream_sha256"]:
        raise SystemExit("snapshot hash mismatch")
    d = pr.build_mexc(rows)
    res = run_portfolio(d["bars"], d["carry"], "equal", 0, BetaView(d["beta"]), bar_seconds=pr.H4, listing_start=d["listing"],
                        grid="full", halt_on_missing_mark=False, regime_daily=d["regime"], max_age=0)
    return [t for t in res["trades"] if t["strategy"] == STRATEGY], b["snapshot_stream_sha256"]

def count(rows, beta):
    ds = [Decision(STRATEGY, "1.0.0", t["symbol"], 1 if t["side"] == "long" else -1, t["opened_at"], t["opened_at"],
                   t["closed_at"], is_btc_beta=beta, outcome="closed", costs_complete=True,
                   r_multiple=t["pnl"] / t["risk"] if t["risk"] else None) for t in rows]
    cl = cluster_decisions(ds)
    per_year = Counter(datetime.fromtimestamp(c.start, timezone.utc).year for c in cl)
    spans = sorted((c.end - c.start) / 86400 for c in cl)
    return {"clusters": len(cl), "counted": sum(c.counts for c in cl), "per_year": dict(sorted(per_year.items())),
            "median_span_days": spans[len(spans) // 2] if spans else None, "max_span_days": spans[-1] if spans else None}

def main(out):
    rows, sha = trades()
    years = (max(t["closed_at"] for t in rows) - min(t["opened_at"] for t in rows)) / 86400 / 365.25
    res = {"label": "exploratory / paper_only", "snapshot_stream_sha256": sha, "trades": len(rows), "years": round(years, 2),
           "beta_gate_rule": count(rows, None), "per_symbol_upper_bound": count(rows, False)}
    for k in ("beta_gate_rule", "per_symbol_upper_bound"):
        res[k]["clusters_per_year"] = round(res[k]["clusters"] / years, 1)
    text = json.dumps(res, indent=1)
    Path(out).write_text(text + "\n")
    print(text)

if __name__ == "__main__":
    main(sys.argv[1])
