"""Read-only cluster counting for pre-collapsed forward decisions.

Inputs must establish decision identity, information horizon, mode and costs;
orders or fills alone are not independent decisions.
"""
from collections import defaultdict
from datetime import datetime, timezone
import json
import math
import sys

from backend.app.research_validation import Decision, cluster_decisions

FORWARD_START = int(datetime(2026, 12, 10, tzinfo=timezone.utc).timestamp())

SQL = """
SELECT json_build_object(
 'plugin', t.strategy, 'venue', t.market,
 'mode', CASE WHEN t.label::jsonb->>'source' = 'shadow_counterfactual' THEN 'shadow' ELSE t.mode END,
 'decision_id', t.id, 'version', e.strategy_version, 'symbol', t.symbol,
 'evaluation_id', e.id, 'idempotency_key', e.idempotency_key,
 'position_id', p.id, 'position_trace_id', p.trace_id, 'order_id', p.order_id,
 'exness_legs', p.execution_plan::jsonb->'exness_legs',
 'side', t.snapshot::jsonb->>'side', 'candle_close', e.candle_close,
 'information_start', t.snapshot::jsonb->>'information_start',
 'strategy_information_start', t.snapshot::jsonb->>'strategy_information_start',
 'information_missing', t.snapshot::jsonb->'information_missing',
 'broker_closed_at', t.snapshot::jsonb->>'broker_closed_at',
 'status', p.status, 'closed_at', CASE WHEN t.label::jsonb->>'source' = 'shadow_counterfactual'
   THEN t.label::jsonb->>'closed_at' ELSE p.closed_at::text END,
 'position_linked', p.id IS NOT NULL AND e.position_id = p.id,
 'risk', p.risk, 'r_multiple', t.label::jsonb->>'r_multiple',
 'deals', CASE WHEN p.venue = 'exness' THEN (
   SELECT json_agg(json_build_object('type', d.snapshot::jsonb->>'type',
     'profit', d.snapshot::jsonb->'profit', 'commission', d.snapshot::jsonb->'commission',
     'swap', d.snapshot::jsonb->'swap')) FROM exness_deals d
   WHERE d.account = p.account AND d.position_id = p.broker_order_id) END)
FROM evaluation_traces t
LEFT JOIN runner_evaluations e ON e.id = t.id
LEFT JOIN runner_positions p ON p.trace_id = t.id
WHERE t.as_of >= extract(epoch FROM timestamptz '2026-12-10 00:00+00')
 AND (t.snapshot::jsonb->>'state' = 'ready' OR t.label::jsonb->>'source' = 'shadow_counterfactual')
"""


def research_exness_pnl(deals):
    if not deals or not any(deal.get("type") == "open" for deal in deals) or not any(
        deal.get("type") == "close" for deal in deals
    ):
        return None
    total = 0.0
    for deal in deals:
        if deal.get("type") not in ("open", "close"):
            return None
        for field in ("commission", "swap", "profit"):
            raw = deal.get(field)
            if isinstance(raw, dict):
                raw = raw.get("amount")
            if raw is None and field == "profit" and deal["type"] == "open":
                continue
            if raw is None or isinstance(raw, bool):
                return None
            try:
                amount = float(raw)
            except (TypeError, ValueError):
                return None
            if not math.isfinite(amount):
                return None
            total += amount
    return total


def require_research_costs(positions):
    if any(position.get("venue") == "exness" for position in positions):
        raise ValueError("Exness research costs unavailable: runtime PnL lacks verified full-cost provenance")


def read_forward(rows, *, boundary_verified=False):
    groups = defaultdict(list)
    for row in rows:
        groups[(row.get("plugin"), row.get("venue"), row.get("mode"))].append(row)
    output = []
    for key, group in sorted(groups.items(), key=lambda item: tuple(str(value) for value in item[0])):
        reasons = set()
        decisions = []
        close_time_sources = defaultdict(int)
        for row in group:
            missing = []
            for field, source in (("version", "runner_evaluations.strategy_version"),
                                  ("candle_close", "runner_evaluations.candle_close"),
                                  ("information_start", "evaluation_traces.snapshot.information_start"),
                                  ("side", "evaluation_traces.snapshot.side")):
                if row.get(field) is None:
                    missing.append(source)
            if row.get("mode") != "shadow" and not row.get("position_linked"):
                missing.append("runner_evaluations.position_id / runner_positions.trace_id")
            if row.get("evaluation_id") and row["evaluation_id"] != row.get("decision_id"):
                missing.append("trace/evaluation identity mismatch")
            if row.get("mode") != "shadow" and row.get("idempotency_key") and row.get("order_id") != row["idempotency_key"]:
                missing.append("evaluation idempotency key / position order_id mismatch")
            if row.get("mode") == "shadow":
                missing.append("shadow cost provenance and complete signal/decision mapping")
            elif row.get("status") != "closed" or not row.get("closed_at"):
                missing.append("runner_positions.closed_at (open or unresolved)")
            if missing:
                reasons.update(missing)
                reasons.update(f"information window unavailable: {name}" for name in row.get("information_missing") or [])
                continue
            try:
                close_time = row.get("broker_closed_at") or row["closed_at"]
                direction = {"long": 1, "short": -1, "buy": 1, "sell": -1}[row["side"].lower()]
                decision = Decision(key[0], row["version"], row["symbol"], direction,
                                    int(row["candle_close"]), int(row["information_start"]),
                                    int(close_time), costs_complete=False, r_multiple=None)
                if not decision.start <= decision.candle_close <= decision.end:
                    raise ValueError("decision outside information/holding horizon")
            except (KeyError, ValueError, TypeError):
                reasons.add("invalid decision fields or information/holding horizon")
                continue
            decisions.append({"plugin": key[0], "venue": key[1], "mode": key[2],
                              "decision_id": row.get("decision_id"), "decision": decision})
            close_time_sources["broker" if row.get("broker_closed_at") else "observed"] += 1
        if not boundary_verified:
            reasons.add("pre-forward overlap and complete signal/legs/retry mapping unverified: "
                        "execution_plan.exness_legs, legacy split leg IDs and broker deal coverage")
        result = {"plugin": key[0], "venue": key[1], "mode": key[2], "records": len(group),
                  "strategy_start_available": sum(row.get("strategy_information_start") is not None for row in group),
                  "close_time_sources": dict(close_time_sources),
                  "status": "independence_unverified", "clusters": None, "reasons": sorted(reasons)}
        if not reasons:
            counts = count_forward(decisions).get(key)
            if counts is None:
                result["reasons"] = ["no verified forward decisions"]
            elif counts["status"] != "counted":
                result["reasons"] = [counts["reason"]]
            else:
                result.update(counts)
        if key[1] == "exness" and key[2] != "shadow":
            closed = [row for row in group if row.get("status") == "closed"]
            result["broker_cost_net_available"] = sum(research_exness_pnl(row.get("deals")) is not None for row in closed)
            result["broker_cost_net_total"] = len(closed)
            result["research_cost_status"] = "unavailable: broker costs or spread/slippage provenance unverified"
        output.append(result)
    return output


def count_forward(records):
    groups = defaultdict(list)
    for record in records:
        key = (record.get("plugin"), record.get("venue"), record.get("mode"))
        groups[key].append(record)
    results = {}
    for key, rows in groups.items():
        reason = None
        decisions = []
        ids = set()
        if not all(key) or key[2] not in ("paper", "demo", "shadow"):
            reason = "plugin, venue or paper/demo/shadow mode missing"
        for row in rows:
            try:
                decision = row["decision"]
                identity = row["decision_id"]
                if not isinstance(decision, Decision) or decision.strategy_id != key[0] or not identity or identity in ids:
                    raise ValueError("decision identity missing, duplicated or inconsistent")
                ids.add(identity)
                if decision.candle_close >= FORWARD_START:
                    decisions.append(decision)
            except (KeyError, ValueError) as exc:
                reason = str(exc)
        if reason:
            results[key] = {"status": "independence_unverified", "reason": reason}
            continue
        clusters = cluster_decisions(decisions)
        results[key] = {"status": "counted", "clusters": len(clusters),
                        "cost_complete_closed": sum(c.counts and c.r_multiple is not None for c in clusters)}
    return results


if __name__ == "__main__":
    if sys.argv[1:] == ["--sql"]:
        print(SQL)
    elif sys.argv[1:] == ["--read"]:
        print(json.dumps(read_forward(json.loads(line) for line in sys.stdin if line.strip()), indent=2))
    else:
        raise SystemExit("usage: python -m scripts.forward_cluster_count --sql|--read")
