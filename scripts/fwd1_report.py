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

PLUGINS = ("donchian_ts_momentum", "ema_pullback", "bb_squeeze_breakout", "rsi2_mean_reversion")

def report(positions, traces, events, *, start_at, now, capital=10000.0, costs_provenance=False):
    """positions: runner_positions joined with `trade_net_pnl` (paper_trades.net_pnl); traces: (strategy, state, reason);
    events: (kind, message)."""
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
    for strategy, state, reason in traces:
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
    would = [m for k, m in events if k == "would_halt"]
    return {"label": "exploratory / paper_only", "start_at": start_at, "forward_days": days,
            "wallet": {"trades": len(closed), "net_pnl": sum(p["pnl"] for p in closed), "net_pct": sum(p["pnl"] for p in closed) / capital,
                       "mean_r": mean_r, "max_dd_pct_realised": dd["value"],
                       "open_positions": sum(1 for p in positions if p["status"] in ("open", "closing", "pending")),
                       "clusters_counted": sum(1 for c in clusters if c.counts)},
            "plugins": plugins,
            "would_halt": {"days": len(would), "events": would,
                           "no_baseline_days": sum(1 for k, _ in events if k == "daily_loss_nobase")},
            "ops_only_before_days": 30, "gate": gate}

def load(start_at):
    with db.Session() as s:
        pos = [dict(r) for r in s.execute(
            select(RunnerPosition.__table__, PaperTrade.net_pnl.label("trade_net_pnl"))
            .join(PaperTrade, PaperTrade.id == RunnerPosition.broker_order_id.cast(db.Integer), isouter=True)
            .where(RunnerPosition.venue == "mexc", RunnerPosition.strategy.in_(PLUGINS))).mappings()]
        traces = [(t.strategy, t.snapshot.get("state"), t.snapshot.get("blocked_reason")) for t in s.scalars(
            select(EvaluationTrace).where(EvaluationTrace.market == "mexc", EvaluationTrace.as_of >= start_at))]
        events = [(e.kind, e.message) for e in s.scalars(select(Event).where(Event.kind.in_(("would_halt", "daily_loss_nobase"))))]
    return pos, traces, events

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start-at", type=int, required=True)
    ap.add_argument("--capital", type=float, default=10000.0)
    ap.add_argument("--costs-provenance", action="store_true")
    a = ap.parse_args()
    pos, traces, events = load(a.start_at)
    print(json.dumps(report(pos, traces, events, start_at=a.start_at, now=time.time(), capital=a.capital,
                            costs_provenance=a.costs_provenance), indent=2, default=str))

if __name__ == "__main__":
    main()
