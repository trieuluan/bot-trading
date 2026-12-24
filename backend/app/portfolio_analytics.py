"""Read-only portfolio and closed-trade analytics; mount under the app's auth middleware."""

import math
from typing import Literal

from fastapi import APIRouter
from sqlalchemy import select

from . import risk_caps
from .db import (
    EvaluationTrace,
    ExnessDeal,
    ExnessExecutionState,
    PaperTrade,
    PaperWallet,
    RiskCapEpoch,
    RunnerPosition,
    Session,
)
from .exness import ExnessError
from .exness_execution import execution_account_rows
from .exness_mode import demo_account_id, live_account_id, live_risk_limits
from .forex_position_groups import position_groups
from .futures_symbols import SYMBOLS as FUTURES_SYMBOLS

router = APIRouter(prefix="/api", tags=["portfolio", "analytics"])
Environment = Literal["all", "paper", "shadow", "demo", "live"]


def number(value):
    try:
        result = float(value) if not isinstance(value, bool) and value is not None else None
        return result if result is not None and math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def metrics(
    trades,
    balance=None,
    baseline=None,
    *,
    equity=None,
    equity_provenance="unavailable_without_fresh_marks",
):
    pnls = [number(t.get("pnl")) for t in trades]
    rs = [number(t.get("r")) for t in trades]
    fees = [number(t.get("fee")) for t in trades]
    known_r = [r for r in rs if r is not None]
    complete_pnl = bool(trades) and all(p is not None for p in pnls)
    complete_fees = bool(trades) and all(f is not None for f in fees)
    curve = None
    drawdown = None
    if baseline is not None and all(p is not None and t.get("time") is not None for p, t in zip(pnls, trades)):
        curve_equity = peak = baseline
        curve = [{"time": None, "equity": curve_equity}]
        drawdown = 0.0
        for trade in sorted(trades, key=lambda t: t["time"]):
            curve_equity += number(trade["pnl"])
            peak = max(peak, curve_equity)
            drawdown = max(drawdown, peak - curve_equity)
            curve.append({"time": trade["time"], "equity": curve_equity})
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
        "equity": equity,
        "equity_curve": curve,
        "max_drawdown": drawdown,
        "provenance": {
            "equity": equity_provenance if equity is not None else "unavailable_without_fresh_marks",
            "equity_curve": "closed_trade_balance_only" if curve is not None else "unavailable",
            "fee_drag": "recorded_costs" if complete_fees else "incomplete_costs",
            "expectancy_r": "closed_trade_recorded_net_r",
            "low_sample": "independence_unverified",
        },
    }


def _exness_state_mode(meta: dict) -> str | None:
    if meta.get("account_mode") == "real" and meta.get("verified_at"):
        return "live"
    if meta.get("demo_verified") is True or meta.get("demo_cutover_flat_at"):
        return "demo"
    return None


def _risk_budget_amounts(base_cap: float | None, risk_per_trade_pct: float, risk_cap_pct: float):
    if base_cap is None:
        return None, None
    return (
        round(base_cap * risk_per_trade_pct / 100.0, 2),
        round(base_cap * risk_cap_pct / 100.0, 2),
    )


def _extract_exness_account_capital(
    state: ExnessExecutionState | None,
    fallback_account_id: str | None,
    risk_per_trade_pct: float,
    risk_cap_pct: float,
    env_key: str,
) -> dict:
    meta = (state.snapshot if state else None) or {}
    broker = meta.get("broker") if isinstance(meta.get("broker"), dict) else {}
    acct_state = broker.get("account_state") if isinstance(broker.get("account_state"), dict) else {}
    positions = broker.get("positions") if isinstance(broker.get("positions"), list) else []

    account_id = state.account if state else (fallback_account_id or None)
    currency = acct_state.get("currency") or "USD"
    balance = number(acct_state.get("balance"))
    equity = number(acct_state.get("equity"))
    used_margin = number(acct_state.get("used_margin"))
    raw_free = number(acct_state.get("free_margin"))
    free_margin = (
        raw_free
        if raw_free is not None
        else ((equity - used_margin) if (equity is not None and used_margin is not None) else None)
    )
    unrealized_pnl = (
        (equity - balance)
        if (equity is not None and balance is not None)
        else number(acct_state.get("floating_pnl") or acct_state.get("unrealized_pnl"))
    )
    synced_at = meta.get("verified_at") or meta.get("heartbeat")
    equity_provenance = (
        "broker_account_state_snapshot" if equity is not None else "unavailable_without_fresh_marks"
    )
    base_cap = equity if equity is not None else balance
    risk_amt, cap_amt = _risk_budget_amounts(base_cap, risk_per_trade_pct, risk_cap_pct)
    return {
        "environment": env_key,
        "account_id": account_id,
        "currency": currency,
        "balance": balance,
        "equity": equity,
        "initial_balance": None,
        "unrealized_pnl": unrealized_pnl,
        "used_margin": used_margin,
        "free_margin": free_margin,
        "open_positions": len(positions),
        "risk_per_trade_pct": risk_per_trade_pct,
        "risk_cap_pct": risk_cap_pct,
        "risk_per_trade_amount": risk_amt,
        "risk_cap_amount": cap_amt,
        "synced_at": synced_at,
        "equity_provenance": equity_provenance,
    }


def _runtime_risk_percentages(session):
    def _env_pct(env_name: str):
        ep = session.scalar(
            select(RiskCapEpoch)
            .where(RiskCapEpoch.environment == env_name)
            .order_by(RiskCapEpoch.id.desc())
            .limit(1)
        )
        caps = risk_caps.from_row(ep) if ep else risk_caps.defaults_for(env_name)
        return round(caps.risk_per_trade * 100.0, 4), round(caps.risk_total * 100.0, 4)

    paper_risk_pct, paper_cap_pct = _env_pct("futures_paper")
    demo_risk_pct, demo_cap_pct = _env_pct("forex_demo")
    fallback_live_risk, fallback_live_cap = _env_pct("forex_live")
    try:
        setup, total, _ = live_risk_limits()
        live_risk_pct, live_cap_pct = float(setup), float(total)
    except ExnessError:
        live_risk_pct, live_cap_pct = fallback_live_risk, fallback_live_cap
    return paper_risk_pct, paper_cap_pct, demo_risk_pct, demo_cap_pct, live_risk_pct, live_cap_pct


def _unpack_risk_percentages(session):
    raw = _runtime_risk_percentages(session)
    if len(raw) == 4:
        paper_r, paper_c, live_r, live_c = raw
        return paper_r, paper_c, paper_r, paper_c, live_r, live_c
    return raw


def _read_paper_capital(session, paper_risk_pct, paper_cap_pct):
    wallet = session.get(PaperWallet, 1)
    open_rows = session.scalars(select(PaperTrade).where(PaperTrade.exit_time.is_(None))).all()
    all_wallets = session.scalars(select(PaperWallet)).all()
    marks = {
        FUTURES_SYMBOLS[w.id - 1]: number((w.quote or {}).get("fairPrice"))
        for w in all_wallets
        if w.quote and 1 <= w.id <= len(FUTURES_SYMBOLS)
    }

    paper_balance = number(wallet.balance) if wallet else None
    paper_initial = number(wallet.initial_balance) if wallet else None
    if wallet is None or paper_balance is None:
        paper_equity = None
        paper_unrealized = None
        paper_used_margin = None
        paper_free_margin = None
        paper_prov = "unavailable_without_fresh_marks"
    else:
        paper_used_margin = sum(
            (number(t.entry) or 0.0) * (number(t.quantity) or 0.0) / (t.leverage or 1)
            for t in open_rows
        )
        if not open_rows:
            paper_unrealized = 0.0
            paper_equity = paper_balance
            paper_prov = "wallet_balance_flat"
        elif all(marks.get(t.symbol) is not None for t in open_rows):
            paper_unrealized = sum(
                (1 if t.side == "long" else -1)
                * (number(t.quantity) or 0.0)
                * (marks[t.symbol] - (number(t.entry) or 0.0))
                for t in open_rows
            )
            paper_equity = paper_balance + paper_unrealized
            paper_prov = "wallet_plus_marked_open_positions"
        else:
            paper_unrealized = None
            paper_equity = paper_balance
            paper_prov = "wallet_balance_unmarked_positions"
        paper_free_margin = max(0.0, paper_equity - paper_used_margin) if paper_equity is not None else None

    paper_base = paper_equity if paper_equity is not None else paper_balance
    paper_risk_amt, paper_cap_amt = _risk_budget_amounts(paper_base, paper_risk_pct, paper_cap_pct)
    paper_cap = {
        "environment": "futures_paper",
        "account_id": "1" if wallet is not None else None,
        "currency": "USDT",
        "balance": paper_balance,
        "equity": paper_equity,
        "initial_balance": paper_initial,
        "unrealized_pnl": paper_unrealized,
        "used_margin": paper_used_margin,
        "free_margin": paper_free_margin,
        "open_positions": len(open_rows),
        "risk_per_trade_pct": paper_risk_pct,
        "risk_cap_pct": paper_cap_pct,
        "risk_per_trade_amount": paper_risk_amt,
        "risk_cap_amount": paper_cap_amt,
        "synced_at": (
            (wallet.quote or {}).get("time")
            if wallet and isinstance(wallet.quote, dict)
            else None
        ),
        "equity_provenance": paper_prov,
    }

    return paper_cap


def _read_exness_capitals(session, demo_risk_pct, demo_cap_pct, live_risk_pct, live_cap_pct, environment=None):
    states = session.scalars(select(ExnessExecutionState)).all()
    demo_id = demo_account_id() or None
    live_id = live_account_id() or None

    demo_state = next(
        (
            s
            for s in states
            if demo_id and s.account == demo_id
            and _exness_state_mode(s.snapshot if isinstance(s.snapshot, dict) else {}) != "live"
        ),
        None,
    ) or next((s for s in states if _exness_state_mode(s.snapshot if isinstance(s.snapshot, dict) else {}) == "demo"), None)

    live_state = next(
        (s for s in states if live_id and s.account == live_id),
        None,
    ) or next((s for s in states if _exness_state_mode(s.snapshot if isinstance(s.snapshot, dict) else {}) == "live"), None)

    result = {}
    if environment in (None, "forex", "forex_demo"):
        result["forex_demo"] = _extract_exness_account_capital(
            demo_state, demo_id, demo_risk_pct, demo_cap_pct, "forex_demo"
        )
    if environment in (None, "forex", "forex_live"):
        result["forex_live"] = _extract_exness_account_capital(
            live_state, live_id, live_risk_pct, live_cap_pct, "forex_live"
        )
    return result


def read_account_capitals(session, environment=None) -> dict[str, dict]:
    (paper_risk_pct, paper_cap_pct, demo_risk_pct, demo_cap_pct,
     live_risk_pct, live_cap_pct) = _unpack_risk_percentages(session)
    result = {}
    if environment in (None, "futures_paper"):
        result["futures_paper"] = _read_paper_capital(session, paper_risk_pct, paper_cap_pct)
    if environment in (None, "forex", "forex_demo", "forex_live"):
        result.update(_read_exness_capitals(session, demo_risk_pct, demo_cap_pct, live_risk_pct, live_cap_pct, environment))
    return result


def collect(environment):
    results = []
    with Session() as session:
        capitals = read_account_capitals(session)
        _, _, demo_risk_pct, demo_cap_pct, live_risk_pct, live_cap_pct = _unpack_risk_percentages(session)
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
            paper_cap = capitals["futures_paper"]
            results.append(
                {
                    "environment": "paper",
                    "account": "mexc_futures",
                    "account_id": paper_cap["account_id"],
                    "currency": "USDT",
                    "cost_basis": "modeled_exchange_fees_excludes_slippage_uncertainty",
                    **metrics(
                        trades,
                        paper_cap["balance"],
                        baseline,
                        equity=paper_cap["equity"],
                        equity_provenance=paper_cap["equity_provenance"],
                    ),
                    "initial_balance": paper_cap["initial_balance"],
                    "unrealized_pnl": paper_cap["unrealized_pnl"],
                    "used_margin": paper_cap["used_margin"],
                    "free_margin": paper_cap["free_margin"],
                    "open_positions": paper_cap["open_positions"],
                    "synced_at": paper_cap["synced_at"],
                    "risk_per_trade_pct": paper_cap["risk_per_trade_pct"],
                    "risk_cap_pct": paper_cap["risk_cap_pct"],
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
            active_ids = {acc for acc in (demo_account_id(), live_account_id()) if acc}
            states = sorted(
                session.scalars(select(ExnessExecutionState)).all(),
                key=lambda s: (s.account not in active_ids if active_ids else False, s.account),
            )
            for state in states:
                meta = state.snapshot or {}
                mode = _exness_state_mode(meta)
                if not mode or environment not in ("all", mode):
                    continue
                is_active = (state.account in active_ids) if active_ids else True
                cap = _extract_exness_account_capital(
                    state,
                    state.account,
                    live_risk_pct if mode == "live" else demo_risk_pct,
                    live_cap_pct if mode == "live" else demo_cap_pct,
                    f"forex_{mode}",
                )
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
                default_ccy = cap["currency"] or "USD"
                currencies = (
                    sorted({t["currency"] for t in trades}, key=lambda c: c or "")
                    if trades
                    else [default_ccy]
                )
                for currency in currencies:
                    selected = [t for t in trades if t["currency"] == currency]
                    attach_cap = currency == default_ccy or len(currencies) == 1
                    results.append(
                        {
                            "environment": mode,
                            "account": state.account[-4:],
                            "account_id": state.account,
                            "is_active_account": is_active,
                            "currency": currency,
                            "cost_basis": "broker_deals_net_profit_commission_swap"
                            if mode == "demo"
                            else "broker_costs_unavailable",
                            **metrics(
                                selected,
                                balance=cap["balance"] if attach_cap else None,
                                equity=cap["equity"] if attach_cap else None,
                                equity_provenance=cap["equity_provenance"]
                                if attach_cap
                                else "unavailable_without_fresh_marks",
                            ),
                            "initial_balance": None,
                            "unrealized_pnl": cap["unrealized_pnl"] if attach_cap else None,
                            "used_margin": cap["used_margin"] if attach_cap else None,
                            "free_margin": cap["free_margin"] if attach_cap else None,
                            "open_positions": cap["open_positions"] if attach_cap else 0,
                            "synced_at": cap["synced_at"] if attach_cap else None,
                            "risk_per_trade_pct": cap["risk_per_trade_pct"],
                            "risk_cap_pct": cap["risk_cap_pct"],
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
