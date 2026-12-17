"""Operational status; returns `unavailable` until runner/C3 telemetry exists."""

import hashlib
import os
import re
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
from .exness_mode import demo_account_id, live_account_id
from .paper import portfolio as mexc_portfolio
from .portfolio_analytics import read_account_capitals
from .risk_admission import Exposure, btc_beta, currency_legs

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
        snap = session.get(EquitySnapshot, ("mexc", "mexc_paper", today))
        active = session.scalars(
            select(RunnerPosition).where(
                RunnerPosition.venue == "mexc",
                RunnerPosition.status.in_(("pending", "open", "closing")),
            )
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


def _position_matches_env(pos: RunnerPosition, env_id: str, demo_acct: str, live_acct: str) -> bool:
    if env_id == "futures_paper":
        return pos.venue == "mexc"
    if pos.venue != "exness":
        return False
    if env_id == "forex_live":
        return bool(live_acct and pos.account == live_acct)
    # forex_demo: match configured demo account, or any non-live non-shadow exness account
    if demo_acct:
        return pos.account == demo_acct
    return pos.account != "exness_shadow" and (not live_acct or pos.account != live_acct)


@router.get("/risk/environments")
def risk_environments():
    now = int(time.time())
    today = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    demo_acct = demo_account_id()
    live_acct = live_account_id()

    with Session() as session:
        capitals = read_account_capitals(session)
        all_positions = session.scalars(
            select(RunnerPosition).where(
                RunnerPosition.status.in_(("staging", "pending", "open", "closing"))
            )
        ).all()
        halt = session.get(RiskHaltState, 1)
        exness_states = session.scalars(select(ExnessExecutionState)).all()
        demo_snapshot = next(
            (
                s.snapshot
                for s in exness_states
                if isinstance(s.snapshot, dict)
                and s.snapshot.get("account_mode") == "demo"
                and s.snapshot.get("demo_verified") is True
            ),
            None,
        )
        demo_stop_mgmt = (
            demo_snapshot.get("stop_management_available")
            if isinstance(demo_snapshot, dict)
            and isinstance(demo_snapshot.get("stop_management_available"), bool)
            else None
        )

        result: dict[str, dict] = {}
        for env_id in risk_caps.CAPS_ENVIRONMENTS:
            ep = session.scalar(
                select(RiskCapEpoch)
                .where(RiskCapEpoch.environment == env_id)
                .order_by(RiskCapEpoch.id.desc())
                .limit(1)
            )
            caps = risk_caps.from_row(ep) if ep else risk_caps.defaults_for(env_id)
            cap_info = capitals.get(env_id, {})
            currency = cap_info.get("currency") or ("USDT" if env_id == "futures_paper" else "USD")
            equity = cap_info.get("equity")
            if equity is None:
                equity = cap_info.get("balance")

            env_rows = [p for p in all_positions if _position_matches_env(p, env_id, demo_acct, live_acct)]
            active_rows = [p for p in env_rows if p.status in ("pending", "open", "closing")]
            open_count = sum(1 for p in active_rows if p.status in ("open", "closing"))
            pending_count = sum(1 for p in active_rows if p.status == "pending")
            staging_count = sum(1 for p in env_rows if p.status == "staging")

            risk_amount = sum(float(p.risk or 0.0) for p in active_rows)
            risk_used_pct = (
                round((risk_amount / float(equity)) * 100.0, 2)
                if equity is not None and float(equity) > 0
                else 0.0
            )
            notional_amount = sum(float(p.notional or 0.0) for p in active_rows)
            notional_ratio = (
                round(notional_amount / float(equity), 2)
                if equity is not None and float(equity) > 0
                else 0.0
            )

            # Group active exposures by symbol
            pair_map: dict[str, dict] = {}
            for p in active_rows:
                entry = pair_map.setdefault(
                    p.symbol,
                    {
                        "symbol": p.symbol,
                        "sides": set(),
                        "risk_amount": 0.0,
                        "count": 0,
                        "stop_on_broker": True,
                    },
                )
                entry["sides"].add(p.side.upper())
                entry["risk_amount"] += float(p.risk or 0.0)
                entry["count"] += 1
                entry["stop_on_broker"] = entry["stop_on_broker"] and bool(p.stop_on_broker)

            pair_breakdown = [
                {
                    "symbol": sym,
                    "side": "/".join(sorted(info["sides"])),
                    "risk_amount": round(info["risk_amount"], 2),
                    "risk_pct": (
                        round((info["risk_amount"] / float(equity)) * 100.0, 2)
                        if equity is not None and float(equity) > 0
                        else 0.0
                    ),
                    "count": info["count"],
                    "stop_on_broker": info["stop_on_broker"],
                }
                for sym, info in pair_map.items()
            ]
            pair_breakdown.sort(key=lambda item: (-item["risk_pct"], item["symbol"]))

            # Daily loss & baseline per environment
            scope = ("mexc", "mexc_paper") if env_id == "futures_paper" else (
                "exness", demo_acct if env_id == "forex_demo" else live_acct
            )
            snap = session.get(EquitySnapshot, (*scope, today)) if scope[1] else None
            if snap is not None and float(snap.equity) > 0:
                baseline_eq = float(snap.equity)
                baseline_source = f"Snapshot {snap.utc_day} ({snap.source})"
            elif env_id == "futures_paper":
                if cap_info.get("initial_balance") is not None:
                    baseline_eq = float(cap_info["initial_balance"])
                    baseline_source = "Mốc khởi tạo phiên (chưa có snapshot 00:00 UTC)"
                else:
                    baseline_eq = float(equity) if equity is not None else None
                    baseline_source = "Mốc đầu phiên (Paper)"
            else:
                if cap_info.get("initial_balance") is not None and float(cap_info["initial_balance"]) > 0:
                    baseline_eq = float(cap_info["initial_balance"])
                    baseline_source = "Số dư đầu phiên Exness"
                elif cap_info.get("balance") is not None and float(cap_info["balance"]) > 0:
                    baseline_eq = float(cap_info["balance"])
                    baseline_source = "Số dư hiện tại Exness"
                else:
                    baseline_eq = float(equity) if equity is not None else None
                    baseline_source = "Mốc đầu phiên"

            if baseline_eq is not None and baseline_eq > 0 and equity is not None:
                daily_loss_pct = round((baseline_eq - float(equity)) / baseline_eq * 100.0, 2)
            else:
                daily_loss_pct = 0.0

            # Cluster breakdown: btc_beta for Futures, currency_legs for Forex
            if env_id == "futures_paper":
                beta_long = sum(
                    1
                    for p in active_rows
                    if p.side == "long" and (p.symbol == "BTC_USDT" or btc_beta(p.symbol, {}, now, 14400))
                )
                beta_short = sum(
                    1
                    for p in active_rows
                    if p.side == "short" and (p.symbol == "BTC_USDT" or btc_beta(p.symbol, {}, now, 14400))
                )
                cluster_data = {
                    "kind": "btc_beta",
                    "beta_long": beta_long,
                    "beta_short": beta_short,
                    "beta_max": caps.beta_max,
                    "currency_legs": [],
                }
            else:
                leg_counts: dict[tuple[str, str], int] = {}
                for p in active_rows:
                    legs = currency_legs(p.symbol)
                    if not legs:
                        continue
                    pos_sign = 1 if p.side == "long" else -1
                    for ccy, leg_sign in legs:
                        dir_label = "Long" if leg_sign * pos_sign > 0 else "Short"
                        key = (ccy, dir_label)
                        leg_counts[key] = leg_counts.get(key, 0) + 1
                currency_leg_list = [
                    {"currency": ccy, "direction": direction, "count": cnt, "cap": caps.beta_max}
                    for (ccy, direction), cnt in sorted(
                        leg_counts.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1])
                    )
                ]
                cluster_data = {
                    "kind": "currency",
                    "beta_long": 0,
                    "beta_short": 0,
                    "beta_max": caps.beta_max,
                    "currency_legs": currency_leg_list,
                }

            sl_covered = sum(1 for p in active_rows if p.stop_on_broker)
            result[env_id] = {
                "environment": env_id,
                "account_id": cap_info.get("account_id") or (demo_acct if env_id == "forex_demo" else live_acct if env_id == "forex_live" else "1"),
                "currency": currency,
                "equity": float(equity) if equity is not None else None,
                "baseline_equity": baseline_eq,
                "baseline_source": baseline_source,
                "epoch_id": ep.id if ep else None,
                "caps": {
                    "risk_per_trade_pct": round(caps.risk_per_trade * 100.0, 2),
                    "risk_per_pair_pct": round(caps.risk_per_pair * 100.0, 2),
                    "risk_total_pct": round(caps.risk_total * 100.0, 2),
                    "beta_max": caps.beta_max,
                    "gross_max": round(caps.gross_max, 2),
                    "daily_loss_pct": round(caps.daily_loss * 100.0, 2),
                    "daily_loss_mode": caps.daily_loss_mode,
                },
                "open_count": open_count,
                "pending_count": pending_count,
                "staging_count": staging_count,
                "risk_used_amount": round(risk_amount, 2),
                "risk_used_pct": risk_used_pct,
                "daily_loss_pct": daily_loss_pct,
                "notional_amount": round(notional_amount, 2),
                "notional_ratio": notional_ratio,
                "pair_breakdown": pair_breakdown,
                "cluster": cluster_data,
                "c6": {
                    "stop_management_available": demo_stop_mgmt if env_id == "forex_demo" else None,
                    "sl_covered_count": sl_covered,
                    "active_count": len(active_rows),
                },
            }

        return {
            "as_of": now,
            "halted": bool(halt.halted) if halt else False,
            "environments": result,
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
        positions = session.scalars(select(RunnerPosition).where(
            RunnerPosition.account.in_(accounts), RunnerPosition.venue == "exness", RunnerPosition.status == "open"
        )).all()
        stop_alerts = []
        for pos in positions:
            plan = pos.execution_plan or {}
            for pid, kinds in (plan.get("exness_stop_alerts") or {}).items():
                item = (plan.get("exness_stop_intents") or {}).get(pid)
                if not item or not isinstance(kinds, dict):
                    continue
                seen = (plan.get("exness_stop_seen") or {}).get(pid, {})
                from .runner_stop import age_ref
                ref = age_ref(item, seen)
                if not isinstance(ref, (int, float)):
                    continue
                token_hash = hashlib.sha256(str(item.get("token", "")).encode()).hexdigest()
                for kind, alert in kinds.items():
                    if (kind in ("no_opid", "trail_stall") and isinstance(alert, dict)
                            and alert.get("token_hash") == token_hash):
                        stop_alerts.append({"symbol": pos.symbol, "pid": pid, "kind": kind, "age_s": max(0, int(now - ref))})
        beats = [b for b in session.scalars(select(RunnerHeartbeat)).all() if _worker_account(b.worker) in accounts]
        if not beats:
            result = {
                key: unavailable("R runner", "R telemetry not available")
                for key in ("heartbeat", "candle_lag", "stale_quote", "missing_candle", "missing_candle_details", "queue", "worker_status")
            }
            result["stop_alerts"] = stop_alerts
            return result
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
        missing_rows = session.scalars(
            select(RunnerEvaluation).where(
                RunnerEvaluation.outcome.like("missing_candle%"),
                RunnerEvaluation.candle_close >= now - 86400,
                RunnerEvaluation.candle_close <= now,
            ).order_by(RunnerEvaluation.candle_close.desc())
        ).all()
        details = []
        for row in missing_rows:
            outcome = row.outcome or ""
            reason = outcome.partition(":")[2].partition(" ")[0] or "unknown"
            gap_match = re.search(r"gaps=\[([\d, ]*)\]", outcome)
            gaps = [int(value) for value in re.findall(r"\d+", gap_match.group(1))] if gap_match else []
            details.append({"symbol": row.symbol, "timeframe": row.timeframe, "reason": reason,
                            "candle_close": row.candle_close, "missing_candles": gaps})
        online = now - max_beat <= 120
        return {
            "stop_alerts": stop_alerts,
            "heartbeat": _observed(max_beat, "runner_heartbeats", max_beat, f"{len(beats)} targets"),
            "candle_lag": _observed(max_lag, "runner_heartbeats", max_beat, "max lag seconds"),
            "stale_quote": _observed(stale_quotes, "runner_heartbeats", max_beat, f"{stale_quotes} targets stale"),
            "missing_candle": _observed(int(missing_cnt or 0), "runner_evaluations", max_beat, "outbox missing_candle count"),
            "missing_candle_details": _observed(details, "runner_evaluations", now, "24h by candle close; detection time unavailable; gap list limited to recorded values"),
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
        "as_of": None,
    }
