"""FWD1 forward report (exploratory / paper_only). Read-only: prints JSON.

4 plugins trade one shared MEXC paper wallet. Plugin tag = runner_positions.strategy, joined to paper_trades by
broker_order_id (no schema change). Net PnL comes from paper_trades (fees + slippage + MEXC funding as simulated).
usage (repo root): python -m scripts.fwd1_report --start-at EPOCH [--capital 10000] [--costs-provenance]
DSR/PBO need many trials, so they are `unavailable` (never pass) for this single fixed config.
"""
import argparse
import json
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone

from sqlalchemy import select

from backend.app import db
from backend.app.db import EvaluationTrace, Event, PaperTrade, RunnerPosition
from backend.app.research_validation import (
    Decision,
    GateSpec,
    cluster_decisions,
    evaluate_gate,
    max_drawdown_pct,
    spec_hash,
)
from scripts.forward_cluster_count import require_research_costs

PLUGINS = ("donchian_ts_momentum", "ema_pullback", "bb_squeeze_breakout", "rsi2_mean_reversion")

def report(positions, traces, events, *, start_at, now, capital=10000.0, costs_provenance=False,
           epochs=None, run_seconds=None):
    """positions: runner_positions joined with `trade_net_pnl` (paper_trades.net_pnl); traces: (strategy, state, reason);
    events: (kind, message). UI1: with `epochs` (list of dicts, id ascending) and `run_seconds` ({epoch_id: s}) the
    result adds `epochs` (per-epoch tables), gate/forward_days use the CURRENT epoch, and every epoch is 1 trial.
    Without them: legacy single-epoch behaviour (calendar days)."""
    require_research_costs(positions)
    if epochs:
        cur = epochs[-1]["id"]
        def sub(rows, i):
            return [r for r in rows if (r.get("epoch_id") or 1) == i]
        per_epoch = []
        for e in epochs:
            sec = (run_seconds or {}).get(e["id"], 0)
            sub_r = report([p for p in sub(positions, e["id"])], [t for t in traces if (t[3] if len(t) > 3 else 1) == e["id"]],
                           [(k, m) for k, m, *x in events if (x[0] if x else 1) == e["id"]],
                           start_at=start_at, now=start_at + sec, capital=capital, costs_provenance=costs_provenance)
            per_epoch.append({"epoch": e, "forward_days": sub_r["forward_days"], "wallet": sub_r["wallet"],
                              "plugins": sub_r["plugins"], "would_halt": sub_r["would_halt"]})
        top = report(sub(positions, cur), [t for t in traces if (t[3] if len(t) > 3 else 1) == cur],
                     [(k, m) for k, m, *x in events if (x[0] if x else 1) == cur],
                     start_at=start_at, now=start_at + (run_seconds or {}).get(cur, 0), capital=capital,
                     costs_provenance=costs_provenance)
        top["gate"]["n_trials"] = len(epochs)  # each epoch = 1 trial for DSR/PBO
        top["spec_hash_check"] = spec_hash_warning(epochs, start_at)
        return {**top, "current_epoch": cur, "n_trials": len(epochs), "epochs": per_epoch,
                "forward_days_note": "running time only; stops do not count"}
    closed = sorted((p for p in positions if p["status"] == "closed" and p["opened_at"] and p["opened_at"] >= start_at),
                    key=lambda p: p["closed_at"])
    for p in closed:
        pnl = p["trade_net_pnl"] if p.get("trade_net_pnl") is not None else p["net_pnl"]
        p["pnl"], p["r"] = pnl, (pnl / p["risk"] if pnl is not None and p["risk"] else None)
    closed = [p for p in closed if p["pnl"] is not None]
    by = defaultdict(list)
    for p in closed:
        by[p["strategy"]].append(p)
    blocked = defaultdict(Counter)
    for strategy, state, reason, *_ in traces:
        if state == "blocked":
            blocked[strategy][reason or "unknown"] += 1
    plugins = {}
    for name in PLUGINS:
        rows = by.get(name, [])
        rs = [p["r"] for p in rows if p["r"] is not None]
        plugins[name] = {"trades": len(rows), "net_pnl": sum(p["pnl"] for p in rows),
                         "mean_r": sum(rs) / len(rs) if rs else None,
                         "win_rate": sum(p["pnl"] > 0 for p in rows) / len(rows) if rows else None,
                         "open": sum(1 for p in positions if p["strategy"] == name and p["status"] in ("open", "closing", "pending")),
                         "blocked_by_cap": sum(blocked[name].values()), "blocked_reasons": dict(blocked[name])}
    decisions = [Decision(p["strategy"], "1.0.0", p["symbol"], 1 if p["side"] == "long" else -1,
                          p["opened_at"] // 14400 * 14400, p["opened_at"], p["closed_at"], outcome="closed",
                          costs_complete=costs_provenance, r_multiple=p["r"]) for p in closed if p["r"] is not None]
    clusters = cluster_decisions(decisions)
    equity, curve = capital, [capital]
    for p in closed:  # ponytail: realised-only DD; open marks need quote history. Upgrade: equity_snapshots.
        equity += p["pnl"]
        curve.append(equity)
    dd = max_drawdown_pct(curve)
    days = max(0, int((now - start_at) // 86400))
    rs_all = [p["r"] for p in closed if p["r"] is not None]
    mean_r = sum(rs_all) / len(rs_all) if rs_all else None
    spec = GateSpec(universe="MEXC 10 perp, 4 plugins, shared wallet", data_version="forward",
                    cost_profile="paper fee_bps/slippage_bps + MEXC funding", calendar="UTC")
    gate = evaluate_gate(spec=spec, locked_hash=spec_hash(spec), results={
        "mean_r": {"value": mean_r, "costs_provenance": costs_provenance},
        "independent_events": {"count": sum(1 for c in clusters if c.counts)},
        "phases": {"forward": {"status": dd["status"], "max_dd_pct": dd["value"]}},
        "dsr": {"status": "unavailable"}, "pbo": {"status": "unavailable"}, "holdout_runs": 1, "forward_days": days})
    def _day(msg):  # events carry "{YYYY-MM-DD} at=..." / "{YYYY-MM-DD} opening snapshot missing..."
        return msg[:10] if len(msg) >= 10 and msg[4] == "-" and msg[7] == "-" else None
    events = [e for e in events if _day(e[1]) is None or _day(e[1]) >= datetime.fromtimestamp(start_at, timezone.utc).date().isoformat()]
    would = [e[1] for e in events if e[0] == "would_halt"]
    return {"label": "exploratory / paper_only", "start_at": start_at, "forward_days": days,
            "spec_hash": study_spec_hash_now(start_at),
            "wallet": {"trades": len(closed), "net_pnl": sum(p["pnl"] for p in closed), "net_pct": sum(p["pnl"] for p in closed) / capital,
                       "mean_r": mean_r, "max_dd_pct_realised": dd["value"],
                       "open_positions": sum(1 for p in positions if p["status"] in ("open", "closing", "pending")),
                       "clusters_counted": sum(1 for c in clusters if c.counts)},
            "plugins": plugins,
            "would_halt": {"days": len(would), "events": would,
                           "no_baseline_days": sum(1 for e in events if e[0] == "daily_loss_nobase")},
            "ops_only_before_days": 30, "gate": gate}

def load_epochs():
    from sqlalchemy import select as sel
    with db.Session() as s:
        ep = [{"id": e.id, "created_at": e.created_at.isoformat(), "reason": e.reason, "above_default": e.above_default,
               "spec_hash_at_create": e.spec_hash_at_create,
               "caps": {c: getattr(e, c) for c in ("risk_per_trade", "risk_per_pair", "risk_total", "beta_max",
                                                    "gross_max", "daily_loss", "daily_loss_mode")}}
              for e in s.scalars(sel(db.RiskCapEpoch).order_by(db.RiskCapEpoch.id))]
        runs = {}
        for r in s.scalars(sel(db.RiskCapEpochRuntime)):
            runs[r.epoch_id] = runs.get(r.epoch_id, 0) + max(0, r.ended_at - r.started_at)
    return ep, runs

def load(start_at, venue="mexc"):
    with db.Session() as s:
        if venue == "mexc":
            pos = [dict(r) for r in s.execute(
                select(RunnerPosition.__table__, PaperTrade.net_pnl.label("trade_net_pnl"))
                .join(PaperTrade, PaperTrade.id == RunnerPosition.broker_order_id.cast(db.Integer), isouter=True)
                .where(RunnerPosition.venue == "mexc", RunnerPosition.strategy.in_(PLUGINS))).mappings()]
        else:
            pos = [dict(r) for r in s.execute(
                select(RunnerPosition.__table__)
                .where(RunnerPosition.venue == venue, RunnerPosition.strategy.in_(PLUGINS))).mappings()]
        trace_rows = s.scalars(
            select(EvaluationTrace).where(EvaluationTrace.market == venue, EvaluationTrace.as_of >= start_at)).all()
        traces = [(t.strategy, t.snapshot.get("state"), t.snapshot.get("blocked_reason"), t.epoch_id or 1) for t in trace_rows]
        events = [(e.kind, e.message, e.epoch_id or 1) for e in s.scalars(
            select(Event).where(Event.kind.in_(("would_halt", "daily_loss_nobase"))))]
    return pos, traces, events, trace_rows

def brain_diagnostics(trace_rows):
    would_block = Counter()
    shadow_rs = []
    for t in trace_rows:
        for reason in (t.snapshot or {}).get("would_block") or []:
            would_block[reason] += 1
        lbl = t.label or {}
        if lbl.get("source") == "shadow_counterfactual" and lbl.get("r_multiple") is not None:
            shadow_rs.append(float(lbl["r_multiple"]))
    return {
        "would_block_counts": dict(would_block),
        "shadow_counterfactual": {
            "count": len(shadow_rs),
            "mean_r": sum(shadow_rs) / len(shadow_rs) if shadow_rs else None,
            "win_rate": sum(r > 0 for r in shadow_rs) / len(shadow_rs) if shadow_rs else None,
        },
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start-at", type=int, required=True)
    ap.add_argument("--venue", choices=("mexc", "exness"), default="mexc")
    ap.add_argument("--capital", type=float, default=10000.0)
    ap.add_argument("--costs-provenance", action="store_true")
    a = ap.parse_args()
    pos, traces, events, trace_rows = load(a.start_at, venue=a.venue)
    ep, runs = load_epochs()
    out = report(pos, traces, events, start_at=a.start_at, now=time.time(), capital=a.capital,
                 costs_provenance=a.costs_provenance, epochs=ep, run_seconds=runs)
    out["venue"] = a.venue
    out["brain_diagnostics"] = brain_diagnostics(trace_rows)
    print(json.dumps(out, indent=2, default=str))

if __name__ == "__main__":
    main()


def study_spec_hash_now(start_at, commit=None):
    """Current study identity (UI1): plugin params, universe, timeframes, first start_at, commit code. No caps/epochs."""
    import subprocess

    from backend.app import risk_caps
    from bot.runner_worker import FWD1_CONFIGS, FWD1_TIMEFRAMES
    if commit is None:
        try:
            commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, timeout=5).strip()
        except Exception:
            commit = "unknown"
    return risk_caps.study_spec_hash(configs=FWD1_CONFIGS, universe="MEXC 10 perp, 4 plugins, shared wallet",
                                     timeframes=FWD1_TIMEFRAMES, start_at=start_at, commit=commit)

def spec_hash_warning(epochs, start_at):
    """Epochs stored the study hash at create; a moved hash means code/universe/start_at changed -> re-lock the study."""
    now = study_spec_hash_now(start_at)
    moved = [e["id"] for e in epochs if e.get("spec_hash_at_create") and e["spec_hash_at_create"] != now]
    return {"current": now, "moved_epochs": moved, "warning": ("spec_hash moved since epoch(s) %s: study inputs changed"
                                                               % moved) if moved else None}
