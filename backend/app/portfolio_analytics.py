"""Read-only portfolio and closed-trade analytics; mount under the app's auth middleware."""

import math
from typing import Literal

from fastapi import APIRouter
from sqlalchemy import select

from .db import (
    EvaluationTrace,
    ExnessDeal,
    ExnessExecutionState,
    PaperTrade,
    PaperWallet,
    RunnerPosition,
    Session,
)
from .exness_execution import execution_account_rows
from .forex_position_groups import position_groups

router = APIRouter(prefix="/api", tags=["portfolio", "analytics"])
Environment = Literal["all", "paper", "shadow", "demo", "live"]


def number(value):
    try:
        result = float(value) if not isinstance(value, bool) and value is not None else None
        return result if result is not None and math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def metrics(trades, balance=None, baseline=None):
    pnls = [number(t.get("pnl")) for t in trades]
    rs = [number(t.get("r")) for t in trades]
    fees = [number(t.get("fee")) for t in trades]
    known_r = [r for r in rs if r is not None]
    complete_pnl = bool(trades) and all(p is not None for p in pnls)
    complete_fees = bool(trades) and all(f is not None for f in fees)
    curve = None
    drawdown = None
    if baseline is not None and all(p is not None and t.get("time") is not None for p, t in zip(pnls, trades)):
        equity = peak = baseline
        curve = [{"time": None, "equity": equity}]
        drawdown = 0.0
        for trade in sorted(trades, key=lambda t: t["time"]):
            equity += number(trade["pnl"])
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
            curve.append({"time": trade["time"], "equity": equity})
    return {
        "closed_trades": len(trades),
        "low_sample": True,
        "independent_sample_count": None,
        "expectancy_r": sum(known_r) / len(known_r) if known_r else None,
        "r_sample_count": len(known_r),
        "realized_pnl": sum(pnls) if complete_pnl else None,
        "fee_drag": sum(fees) if complete_fees else None,
        "fee_sample_count": sum(f is not None for f in fees),
        "balance": balance,
        "equity": None,
        "equity_curve": curve,
        "max_drawdown": drawdown,
        "provenance": {
            "equity": "unavailable_without_fresh_marks",
            "equity_curve": "closed_trade_balance_only" if curve is not None else "unavailable",
            "fee_drag": "recorded_costs" if complete_fees else "incomplete_costs",
            "expectancy_r": "closed_trade_recorded_net_r",
            "low_sample": "independence_unverified",
        },
    }


def collect(environment):
    results = []
    with Session() as session:
        if environment in ("all", "paper"):
            wallet = session.get(PaperWallet, 1)
            rows = session.scalars(select(PaperTrade).where(PaperTrade.exit_time.is_not(None))).all()
            runner_map = {
                str(rp.broker_order_id): rp
                for rp in session.scalars(select(RunnerPosition).where(RunnerPosition.venue == "mexc")).all()
                if rp.broker_order_id
            }
            trades = []
            for row in rows:
                monitoring = row.monitoring or {}
                fee = None if monitoring.get("realized_net") is not None else number(row.entry_fee)
                exit_fee = number(row.exit_fee)
                rp = runner_map.get(str(row.id))
                r_val = (number(row.net_pnl) / number(rp.risk)) if rp and rp.risk and row.net_pnl is not None else None
                trades.append(
                    {
                        "time": row.exit_time,
                        "pnl": row.net_pnl,
                        "r": r_val,
                        "fee": fee + exit_fee if fee is not None and exit_fee is not None else None,
                    }
                )
            pnls = [number(t["pnl"]) for t in trades]
            baseline = (
                wallet.initial_balance
                if wallet
                and all(p is not None for p in pnls)
                and math.isclose(wallet.initial_balance + sum(pnls), wallet.balance, abs_tol=0.01)
                else None
            )
            results.append(
                {
                    "environment": "paper",
                    "account": "mexc_futures",
                    "currency": "USDT",
                    "cost_basis": "modeled_exchange_fees_excludes_slippage_uncertainty",
                    **metrics(trades, wallet.balance if wallet else None, baseline),
                }
            )
        if environment in ("all", "shadow"):
            traces = session.scalars(select(EvaluationTrace).where(EvaluationTrace.order_id.is_(None))).all()
            by_venue: dict[str, list[dict]] = {}
            for tr in traces:
                lbl = tr.label or {}
                if lbl.get("source") != "shadow_counterfactual":
                    continue
                by_venue.setdefault(tr.market, []).append(
                    {"time": lbl.get("closed_at"), "pnl": None, "r": lbl.get("r_multiple"), "fee": None}
                )
            for venue, trades in sorted(by_venue.items()):
                results.append(
                    {
                        "environment": "shadow",
                        "account": f"brain:{venue}",
                        "currency": "USDT" if venue == "mexc" else "USD",
                        "cost_basis": "counterfactual_modeled_costs_not_broker_fill",
                        **metrics(trades, None, None),
                    }
                )
        if environment in ("all", "demo", "live"):
            states = session.scalars(select(ExnessExecutionState)).all()
            for state in states:
                meta = state.snapshot or {}
                mode = (
                    "demo"
                    if meta.get("demo_verified") is True or meta.get("demo_cutover_flat_at")
                    else "live"
                    if meta.get("account_mode") == "real" and meta.get("verified_at")
                    else None
                )
                if not mode or environment not in ("all", mode):
                    continue
                snapshots = session.scalars(select(ExnessDeal.snapshot).where(ExnessDeal.account == state.account)).all()
                symbols = {deal.get("instrument") for deal in snapshots if isinstance(deal, dict) and deal.get("instrument")}
                trades = []
                for symbol in sorted(symbols):
                    _, _, runner_rows, rows = execution_account_rows(state.account, symbol)
                    risk_by_pid = {
                        str(rp.broker_order_id): rp.risk for rp in runner_rows if rp.broker_order_id and rp.risk
                    }
                    for group in position_groups(rows):
                        if group["status"] != "closed" or group["history_incomplete"]:
                            continue
                        profits = [
                            deal.get("profit")
                            for leg in group["legs"]
                            for deal in leg["deals"]
                            if deal.get("type") == "close"
                        ]
                        currencies = {p.get("currency") if isinstance(p, dict) else None for p in profits}
                        currency = next(iter(currencies)) if len(currencies) == 1 and None not in currencies else None
                        pid = str(group["legs"][0]["position_id"])
                        risk = risk_by_pid.get(pid)
                        pnl_val = group["realized_pnl"] if currency and group["ownership_verified"] else None
                        r_val = (pnl_val / risk) if pnl_val is not None and risk else None
                        trades.append(
                            {
                                "time": max((leg.get("close_time") or 0 for leg in group["legs"]), default=0),
                                "pnl": pnl_val,
                                "r": r_val,
                                "fee": None,
                                "currency": currency,
                            }
                        )
                for currency in sorted({t["currency"] for t in trades}, key=lambda c: c or "") or [None]:
                    selected = [t for t in trades if t["currency"] == currency]
                    results.append(
                        {
                            "environment": mode,
                            "account": state.account[-4:],
                            "currency": currency,
                            "cost_basis": "broker_deals_net_profit_commission_swap"
                            if mode == "demo"
                            else "broker_costs_unavailable",
                            **metrics(selected),
                        }
                    )
    return results


@router.get("/portfolio/overview")
def portfolio_overview(environment: Environment = "all"):
    return {"environment": environment, "accounts": collect(environment), "aggregation": "segregated_by_account_and_currency"}


@router.get("/analytics/summary")
def analytics_summary(environment: Environment = "all"):
    return {
        "environment": environment,
        "accounts": collect(environment),
        "low_sample_threshold": 100,
        "aggregation": "independent_accounts_not_combined",
    }
