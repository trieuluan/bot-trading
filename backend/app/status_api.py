"""Operational status; returns `unavailable` until runner/C3 telemetry exists."""

import os
import time
from datetime import datetime, timezone

from fastapi import APIRouter
from sqlalchemy import func, select

from . import risk_caps
from .db import (
    EquitySnapshot,
    ExnessExecutionState,
    ForexGapAudit,
    MarketCandle,
    PaperTrade,
    PaperWallet,
    RiskCapEpoch,
    RiskHaltState,
    RunnerEvaluation,
    RunnerHeartbeat,
    RunnerPosition,
    Session,
    Workspace,
    WorkspaceCandle,
)
from .paper import portfolio as mexc_portfolio
from .risk_admission import Exposure, btc_beta

router = APIRouter(prefix="/api")


def unavailable(source, reason):
    return {"value": None, "status": "unavailable", "source": source, "reason": reason}


def _observed(value, source, as_of, reason="observed"):
    return {"value": value, "status": "observed", "source": source, "as_of": as_of, "reason": reason}


@router.get("/risk/status")
def risk_status():
    now = int(time.time())
    today = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    with Session() as session:
        has_beat = session.scalar(select(func.count()).select_from(RunnerHeartbeat)) > 0
        snap = session.get(EquitySnapshot, today) or session.scalar(
            select(EquitySnapshot).order_by(EquitySnapshot.as_of.desc()).limit(1)
        )
        active = session.scalars(
            select(RunnerPosition).where(RunnerPosition.status.in_(("pending", "open", "closing")))
        ).all()
        halt = session.get(RiskHaltState, 1)
        ep = session.scalar(
            select(RiskCapEpoch)
            .where(RiskCapEpoch.environment == "futures_paper")
            .order_by(RiskCapEpoch.id.desc())
            .limit(1)
        )
        caps = risk_caps.from_row(ep) if ep else risk_caps.DEFAULTS

        # Preserve fail-closed unavailable semantics when no telemetry/state has been recorded yet.
        halt_touched = halt is not None and (bool(halt.halted) or int(halt.version or 0) > 0)
        if not has_beat and snap is None and not active and not halt_touched:
            return {
                key: unavailable("C3 risk engine", "C3 not available")
                for key in ("daily_loss", "btc_beta_cluster", "gross_notional", "halt_latch")
            }

        try:
            cash, unrealized, _ = mexc_portfolio(session)
            current_equity = cash + unrealized
        except Exception:
            current_equity = None

        if snap is not None and current_equity is not None and float(snap.equity) > 0:
            base_eq = float(snap.equity)
            dd_pct = round((base_eq - current_equity) / base_eq * 100.0, 2)
            daily_loss = _observed(dd_pct, snap.source, now, f"Limit {caps.daily_loss * 100:.1f}% ({caps.daily_loss_mode})")
        elif snap is not None:
            daily_loss = _observed(0.0, snap.source, snap.as_of, "Baseline recorded; live mark unavailable")
        else:
            daily_loss = unavailable("equity_snapshots", "Daily baseline unavailable")

        mexc_eq = current_equity if current_equity and current_equity > 0 else 10000.0
        gross_val = sum(float(p.notional or 0.0) for p in active)
        gross_ratio = round(gross_val / mexc_eq, 3) if active else 0.0
        gross_field = _observed(
            gross_ratio,
            "runner_positions",
            now,
            f"Limit {caps.gross_max:.2f}x equity (active={len(active)})",
        )

        # Count maximum directional exposures in cluster
        exp_list = [Exposure(p.symbol, p.side, p.risk, p.notional) for p in active]
        beta_long = sum(1 for e in exp_list if e.side == "long" and (e.symbol == "BTC_USDT" or btc_beta(e.symbol, {}, now, 14400)))
        beta_short = sum(1 for e in exp_list if e.side == "short" and (e.symbol == "BTC_USDT" or btc_beta(e.symbol, {}, now, 14400)))
        cluster_field = _observed(
            max(beta_long, beta_short),
            "risk_admission",
            now,
            f"long={beta_long}, short={beta_short}, cap={caps.beta_max}",
        )

        halt_field = _observed(
            bool(halt.halted) if halt else True,
            "risk_halt_state",
            now,
            (halt.reason if halt and halt.reason else ("HALT latched" if halt and halt.halted else "Cleared")),
        )
        return {
            "daily_loss": daily_loss,
            "btc_beta_cluster": cluster_field,
            "gross_notional": gross_field,
            "halt_latch": halt_field,
        }


@router.get("/data/coverage")
def data_coverage():
    with Session() as session:
        market = session.execute(
            select(
                MarketCandle.source,
                MarketCandle.symbol,
                MarketCandle.timeframe,
                func.min(MarketCandle.time),
                func.max(MarketCandle.time),
                func.count(),
            )
            .group_by(MarketCandle.source, MarketCandle.symbol, MarketCandle.timeframe)
            .order_by(MarketCandle.source, MarketCandle.symbol, MarketCandle.timeframe)
        ).all()
        workspace = session.execute(
            select(
                Workspace.venue,
                WorkspaceCandle.workspace_id,
                WorkspaceCandle.symbol,
                WorkspaceCandle.timeframe,
                WorkspaceCandle.price_type,
                func.min(WorkspaceCandle.time),
                func.max(WorkspaceCandle.time),
                func.count(),
            )
            .join(Workspace, Workspace.id == WorkspaceCandle.workspace_id)
            .group_by(
                Workspace.venue,
                WorkspaceCandle.workspace_id,
                WorkspaceCandle.symbol,
                WorkspaceCandle.timeframe,
                WorkspaceCandle.price_type,
            )
            .order_by(
                Workspace.venue,
                WorkspaceCandle.workspace_id,
                WorkspaceCandle.symbol,
                WorkspaceCandle.timeframe,
                WorkspaceCandle.price_type,
            )
        ).all()
        gaps = session.execute(
            select(
                ForexGapAudit.workspace_id,
                ForexGapAudit.symbol,
                func.count(),
                func.max(ForexGapAudit.checked_at),
            )
            .group_by(ForexGapAudit.workspace_id, ForexGapAudit.symbol)
            .order_by(ForexGapAudit.workspace_id, ForexGapAudit.symbol)
        ).all()
    return {
        "candles": [
            {
                "source": source,
                "symbol": symbol,
                "timeframe": timeframe,
                "min_time": start,
                "max_time": end,
                "count": count,
                "provenance": "market_candles",
            }
            for source, symbol, timeframe, start, end, count in market
        ]
        + [
            {
                "source": venue,
                "workspace_id": workspace_id,
                "symbol": symbol,
                "timeframe": timeframe,
                "price_type": price_type,
                "min_time": start,
                "max_time": end,
                "count": count,
                "provenance": "workspace_candles",
            }
            for venue, workspace_id, symbol, timeframe, price_type, start, end, count in workspace
        ],
        "gaps": {
            "audits": [
                {
                    "workspace_id": workspace_id,
                    "symbol": symbol,
                    "count": count,
                    "last_checked_at": checked,
                }
                for workspace_id, symbol, count, checked in gaps
            ],
            "source": "forex_gap_audits",
            "note": "Audit records, not a complete gap count; session calendars apply.",
        },
        "funding": unavailable("market funding history", "No verified market funding history"),
        "spread": unavailable("historical tick spread", "Bid/ask candles do not establish tick spread history"),
        "swap": unavailable("historical swap", "Current instrument snapshots are not historical swap"),
    }


def _runner_accounts(session):
    """Accounts whose heartbeats are live: mexc paper + the Exness account the runner trades now.
    Mirrors ExnessRuntimeController.sync_targets: shadow/incomplete creds -> exness_shadow."""
    from .exness_mode import active_credentials, active_mode

    if os.getenv("RUNNER_EXNESS_MODE", "").strip().lower() == "shadow":
        return {"mexc_paper", "exness_shadow"}
    key, priv, acct, _ = active_credentials(active_mode(session))
    return {"mexc_paper", acct if key and priv and acct else "exness_shadow"}


def _worker_account(worker):
    # heartbeat worker = f"{worker}:{account}:{symbol}" (bot/runner_worker.py tick)
    parts = worker.split(":")
    return parts[1] if len(parts) > 1 else ""


@router.get("/system/runner")
def runner_status():
    now = int(time.time())
    with Session() as session:
        accounts = _runner_accounts(session)
        beats = [b for b in session.scalars(select(RunnerHeartbeat)).all() if _worker_account(b.worker) in accounts]
        if not beats:
            return {
                key: unavailable("R runner", "R telemetry not available")
                for key in ("heartbeat", "candle_lag", "stale_quote", "missing_candle", "queue", "worker_status")
            }
        max_beat = max(int(b.beat_at) for b in beats)
        lags = [int(b.lag_seconds) for b in beats if b.lag_seconds is not None]
        max_lag = max(lags) if lags else 0
        stale_quotes = sum(1 for b in beats if "stale_quote" in (b.issues or []))
        working_cnt = session.scalar(
            select(func.count()).select_from(RunnerEvaluation).where(RunnerEvaluation.status == "working")
        )
        missing_cnt = session.scalar(
            select(func.count())
            .select_from(RunnerEvaluation)
            .where(RunnerEvaluation.outcome.like("missing_candle%"))
        )
        online = now - max_beat <= 120
        return {
            "heartbeat": _observed(max_beat, "runner_heartbeats", max_beat, f"{len(beats)} targets"),
            "candle_lag": _observed(max_lag, "runner_heartbeats", max_beat, "max lag seconds"),
            "stale_quote": _observed(stale_quotes, "runner_heartbeats", max_beat, f"{stale_quotes} targets stale"),
            "missing_candle": _observed(int(missing_cnt or 0), "runner_evaluations", max_beat, "outbox missing_candle count"),
            "queue": _observed(int(working_cnt or 0), "runner_evaluations", max_beat, "active leases"),
            "worker_status": _observed("online" if online else "stale", "runner_heartbeats", max_beat, f"age {now - max_beat}s"),
        }


@router.get("/system/demo-health")
def demo_health():
    with Session() as session:
        states = session.scalars(select(ExnessExecutionState)).all()
        demos = [
            state
            for state in states
            if state.snapshot.get("account_mode") == "demo" and state.snapshot.get("demo_verified") is True
        ]
        stop = unavailable("exness_execution_state.snapshot", "No uniquely verified Demo snapshot")
        if len(demos) == 1:
            snapshot = demos[0].snapshot
            value = snapshot.get("stop_management_available")
            if isinstance(value, bool) and snapshot.get("verified_at") is not None:
                stop = {
                    "value": value,
                    "status": "observed",
                    "source": "exness_execution_state.snapshot",
                    "as_of": snapshot["verified_at"],
                    "reason": "Historical observation; not proof of current stop management",
                }
        _ = (session.get(PaperWallet, 1), session.scalar(select(func.count()).select_from(PaperTrade)))
    return {
        "stop_management_available": stop,
        "intent_cancellation_rate": unavailable("runner_evaluations", "Use EvaluationTrace telemetry"),
        "entry_authorized": False,
        "entry_authorization_reason": "Demo health and C6 verification are checked dynamically by the runner worker",
    }
