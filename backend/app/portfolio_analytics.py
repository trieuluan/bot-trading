"""Read-only portfolio and closed-trade analytics; mount under the app's auth middleware."""

import math
from typing import Literal

from fastapi import APIRouter
from sqlalchemy import select

from .db import ExnessDeal, ExnessExecutionState, ForexPaperAccount, ForexPaperTrade, PaperTrade, PaperWallet, Session
from .forex_position_groups import position_groups
from .exness_execution import execution_account_rows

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
    # ponytail: independence is unverified; replace with event-level identity when available.
    return {
        "closed_trades": len(trades), "low_sample": True, "independent_sample_count": None,
        "expectancy_r": sum(known_r) / len(known_r) if known_r else None,
        "r_sample_count": len(known_r), "realized_pnl": sum(pnls) if complete_pnl else None,
        "fee_drag": sum(fees) if complete_fees else None, "fee_sample_count": sum(f is not None for f in fees),
        "balance": balance, "equity": None, "equity_curve": curve, "max_drawdown": drawdown,
        "provenance": {"equity": "unavailable_without_fresh_marks", "equity_curve": "closed_trade_balance_only" if curve is not None else "unavailable",
                       "fee_drag": "recorded_costs" if complete_fees else "incomplete_costs", "expectancy_r": "closed_trade_recorded_net_r_not_trace",
                       "low_sample": "independence_unverified"},
    }


def collect(environment):
    results = []
    with Session() as session:
        if environment in ("all", "paper"):
            wallet = session.get(PaperWallet, 1)
            rows = session.scalars(select(PaperTrade).where(PaperTrade.exit_time.is_not(None))).all()
            trades = []
            for row in rows:
                # Current stop may have moved; it is not the original risk.
                monitoring = row.monitoring or {}
                fee = None if monitoring.get("realized_net") is not None else number(row.entry_fee)
                exit_fee = number(row.exit_fee)
                trades.append({"time": row.exit_time, "pnl": row.net_pnl, "r": None,
                               "fee": fee + exit_fee if fee is not None and exit_fee is not None else None})
            pnls = [number(t["pnl"]) for t in trades]
            baseline = wallet.initial_balance if wallet and all(p is not None for p in pnls) and math.isclose(wallet.initial_balance + sum(pnls), wallet.balance, abs_tol=0.01) else None
            results.append({"environment": "paper", "account": "mexc_futures", "currency": "USDT", "cost_basis": "modeled_exchange_fees_excludes_funding_and_slippage",
                            **metrics(trades, wallet.balance if wallet else None, baseline)})
        if environment in ("all", "shadow"):
            accounts = session.scalars(select(ForexPaperAccount)).all()
            for account in accounts:
                rows = session.scalars(select(ForexPaperTrade).where(ForexPaperTrade.workspace_id == account.workspace_id,
                                                                       ForexPaperTrade.channel == account.channel)).all()
                closed = [row.snapshot for row in rows if row.snapshot.get("status") == "resolved"]
                trades = [{"time": t.get("exit_time"), "pnl": t.get("pnl"), "r": t.get("net_r"),
                           "fee": t.get("commission_usd") if t.get("commission_verified") else None} for t in closed]
                pnls = [number(t["pnl"]) for t in trades]
                # Starting balance is a simulator constant, not an observed account value.
                from .forex_paper import STARTING_BALANCE
                baseline = STARTING_BALANCE if all(p is not None for p in pnls) and math.isclose(STARTING_BALANCE + sum(pnls), account.balance, abs_tol=0.01) else None
                results.append({"environment": "shadow", "account": f"{account.workspace_id}:{account.channel}", "currency": "USD",
                                "cost_basis": "verified_commission_only_excludes_slippage_and_swap",
                                **metrics(trades, account.balance, baseline)})
        if environment in ("all", "demo", "live"):
            states = session.scalars(select(ExnessExecutionState)).all()
            for state in states:
                meta = state.snapshot or {}
                mode = "demo" if meta.get("demo_verified") is True or meta.get("demo_cutover_flat_at") else "live" if meta.get("account_mode") == "real" and meta.get("verified_at") else None
                if not mode or environment not in ("all", mode):
                    continue
                snapshots = session.scalars(select(ExnessDeal.snapshot).where(ExnessDeal.account == state.account)).all()
                symbols = {deal.get("instrument") for deal in snapshots if isinstance(deal, dict) and deal.get("instrument")}
                trades = []
                for symbol in sorted(symbols):
                    _, _, _, rows = execution_account_rows(state.account, symbol)
                    for group in position_groups(rows):
                        if group["status"] != "closed" or group["history_incomplete"] or not group["ownership_verified"]:
                            continue
                        profits = [deal.get("profit") for leg in group["legs"] for deal in leg["deals"] if deal.get("type") == "close"]
                        currencies = {p.get("currency") if isinstance(p, dict) else None for p in profits}
                        currency = next(iter(currencies)) if len(currencies) == 1 and None not in currencies else None
                        trades.append({"time": max((leg.get("close_time") or 0 for leg in group["legs"]), default=0),
                                       "pnl": group["realized_pnl"] if currency else None, "r": None, "fee": None, "currency": currency})
                for currency in sorted({t["currency"] for t in trades}, key=lambda c: c or "") or [None]:
                    selected = [t for t in trades if t["currency"] == currency]
                    results.append({"environment": mode, "account": state.account[-4:], "currency": currency,
                                    "cost_basis": "broker_costs_unavailable", **metrics(selected)})
    return results


@router.get("/portfolio/overview")
def portfolio_overview(environment: Environment = "all"):
    return {"environment": environment, "accounts": collect(environment), "aggregation": "segregated_by_account_and_currency"}


@router.get("/analytics/summary")
def analytics_summary(environment: Environment = "all"):
    return {"environment": environment, "accounts": collect(environment), "low_sample_threshold": 100,
            "aggregation": "independent_accounts_not_combined"}
