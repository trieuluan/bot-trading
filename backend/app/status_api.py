"""Read-only operational status; missing future components remain unavailable."""

from fastapi import APIRouter
from sqlalchemy import func, select

from .db import ExnessExecutionState, ForexGapAudit, MarketCandle, Session, Workspace, WorkspaceCandle

router = APIRouter(prefix="/api")


def unavailable(source, reason):
    return {"value": None, "status": "unavailable", "source": source, "reason": reason}


@router.get("/risk/status")
def risk_status():
    # ponytail: C3 owns the durable latch and calculations; expose them when implemented.
    return {key: unavailable("C3 risk engine", "C3 not available") for key in (
        "daily_loss", "btc_beta_cluster", "gross_notional", "halt_latch"
    )}


@router.get("/data/coverage")
def data_coverage():
    with Session() as session:
        market = session.execute(select(
            MarketCandle.source, MarketCandle.symbol, MarketCandle.timeframe,
            func.min(MarketCandle.time), func.max(MarketCandle.time), func.count(),
        ).group_by(MarketCandle.source, MarketCandle.symbol, MarketCandle.timeframe)
          .order_by(MarketCandle.source, MarketCandle.symbol, MarketCandle.timeframe)).all()
        workspace = session.execute(select(
            Workspace.venue, WorkspaceCandle.workspace_id, WorkspaceCandle.symbol,
            WorkspaceCandle.timeframe, WorkspaceCandle.price_type,
            func.min(WorkspaceCandle.time), func.max(WorkspaceCandle.time), func.count(),
        ).join(Workspace, Workspace.id == WorkspaceCandle.workspace_id)
          .group_by(Workspace.venue, WorkspaceCandle.workspace_id, WorkspaceCandle.symbol,
                    WorkspaceCandle.timeframe, WorkspaceCandle.price_type)
          .order_by(Workspace.venue, WorkspaceCandle.workspace_id, WorkspaceCandle.symbol,
                    WorkspaceCandle.timeframe, WorkspaceCandle.price_type)).all()
        gaps = session.execute(select(
            ForexGapAudit.workspace_id, ForexGapAudit.symbol, func.count(),
            func.max(ForexGapAudit.checked_at),
        ).group_by(ForexGapAudit.workspace_id, ForexGapAudit.symbol)
          .order_by(ForexGapAudit.workspace_id, ForexGapAudit.symbol)).all()
    return {
        "candles": [
            {"source": source, "symbol": symbol, "timeframe": timeframe,
             "min_time": start, "max_time": end, "count": count, "provenance": "market_candles"}
            for source, symbol, timeframe, start, end, count in market
        ] + [
            {"source": venue, "workspace_id": workspace_id, "symbol": symbol, "timeframe": timeframe,
             "price_type": price_type, "min_time": start, "max_time": end, "count": count,
             "provenance": "workspace_candles"}
            for venue, workspace_id, symbol, timeframe, price_type, start, end, count in workspace
        ],
        "gaps": {"audits": [{"workspace_id": workspace_id, "symbol": symbol, "count": count,
                              "last_checked_at": checked} for workspace_id, symbol, count, checked in gaps],
                 "source": "forex_gap_audits", "note": "Audit records, not a complete gap count; session calendars apply."},
        "funding": unavailable("market funding history", "No verified market funding history"),
        "spread": unavailable("historical tick spread", "Bid/ask candles do not establish tick spread history"),
        "swap": unavailable("historical swap", "Current instrument snapshots are not historical swap"),
    }


@router.get("/system/runner")
def runner_status():
    # ponytail: legacy feed heartbeats are not the H4/D1 runner; connect R telemetry when available.
    return {key: unavailable("R runner", "R telemetry not available") for key in (
        "heartbeat", "candle_lag", "stale_quote", "missing_candle", "queue", "worker_status"
    )}


@router.get("/system/demo-health")
def demo_health():
    with Session() as session:
        states = session.scalars(select(ExnessExecutionState)).all()
        demos = [state for state in states if state.snapshot.get("account_mode") == "demo"
                 and state.snapshot.get("demo_verified") is True]
        stop = unavailable("exness_execution_state.snapshot", "No uniquely verified Demo snapshot")
        if len(demos) == 1:
            snapshot = demos[0].snapshot
            value = snapshot.get("stop_management_available")
            if isinstance(value, bool) and snapshot.get("verified_at") is not None:
                stop = {"value": value, "status": "observed", "source": "exness_execution_state.snapshot",
                        "as_of": snapshot["verified_at"],
                        "reason": "Historical observation; not proof of current stop management"}
    return {
        "stop_management_available": stop,
        # Intent rows lack immutable Demo/Live provenance; account IDs can be reused across modes.
        "intent_cancellation_rate": unavailable("exness_entry_intents", "Intent environment is not recorded per intent"),
        "entry_authorized": False,
        "entry_authorization_reason": "Demo health and C6 verification are not established by this read-only snapshot",
    }
