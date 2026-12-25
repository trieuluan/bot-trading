"""Read-only normalized order history across paper futures, Exness demo/live broker, and brain shadow traces."""

import math
import os
import time
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func, select

from .db import (
    EvaluationTrace,
    ExnessDeal,
    ExnessExecutionState,
    ForexInstrumentState,
    MarketCandle,
    PaperTrade,
    PaperWallet,
    RunnerPosition,
    Session,
    WorkspaceCandle,
)
from .execution_policy import leg_never_opened, take_profit_labels, take_profits
from .exness_execution import execution_account_rows
from .exness_feed import LIVE_WORKSPACE, WORKSPACE
from .exness_mode import active_account_id, active_mode, demo_account_id, live_account_id
from .forex_costs import account_tag
from .futures_symbols import SYMBOLS as FUTURES_SYMBOLS

router = APIRouter(prefix="/api/orders/unified", tags=["orders"])
FIELDS = (
    "ticket",
    "symbol",
    "market",
    "environment",
    "side",
    "status",
    "strategy",
    "entry",
    "exit",
    "stop",
    "target",
    "size",
    "fee",
    "funding",
    "slippage",
    "net_pnl",
    "r_multiple",
    "opened_at",
    "closed_at",
    "reason",
)


def _num(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        res = float(value)
        return res if math.isfinite(res) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _runner_close_fields(position, broker_positions):
    if position is None:
        return {"runner_position_id": None}
    plan = position.execution_plan or {}
    check = plan.get("manual_recheck") or {}
    legs = plan.get("exness_legs") or {}
    labels = take_profit_labels([part for part in take_profits(plan) if part["name"] in legs])
    parts = []
    for name, leg in legs.items():
        if leg_never_opened(leg):
            continue
        pid = str(leg.get("pid") or "")
        observed = broker_positions.get((position.account, pid))
        if not pid or name in (check.get("unresolved") or []):
            state = "unknown"
        elif check.get("state") in ("open", "used") and check.get("open_ids") is not None:
            state = "open" if pid in check.get("open_ids", []) else "closed"
        else:
            state = "open" if observed else "unknown"
        volume = _num((observed or {}).get("volume"))
        parts.append({"name": name, "label": labels.get(name, name), "ticket": pid or None, "size": volume, "unit": "lot", "status": state})
    attempts = plan.get("close_attempts") or {}
    submitted = [attempt.get("submitted_at") for attempt in attempts.values()
                 if isinstance(attempt, dict) and isinstance(attempt.get("submitted_at"), (int, float))]
    return {"runner_position_id": position.id, "split_parts": parts,
            "manual_close": {"requested_at": (plan.get("manual_close_request") or {}).get("requested_at"),
                             "closing_since": plan.get("closing_since"),
                             "missing_close_costs": plan.get("missing_close_costs"),
                             "submitted_at": max(submitted) if submitted else None,
                             "retry_pending": bool((plan.get("manual_retry") or {}).get("pending_ids")),
                             "recheck": {key: check.get(key) for key in ("state", "checked_at", "token", "open_lots", "unresolved")}}}


def _latest_open_marks(session, futures_syms: set[str], forex_syms: set[str], workspace_id=WORKSPACE, account=None):
    """Fetch latest bid/ask/fair marks per symbol without N+1 queries.

    Returns forex marks with their source as a fourth element.
    """
    from .exness_quotes import quotes

    marks: dict[tuple[str, str], tuple] = {}
    if futures_syms:
        for wallet in session.scalars(select(PaperWallet)).all():
            if not (1 <= wallet.id <= len(FUTURES_SYMBOLS)):
                continue
            sym = FUTURES_SYMBOLS[wallet.id - 1]
            if sym not in futures_syms or not isinstance(wallet.quote, dict):
                continue
            fair = _num(wallet.quote.get("fairPrice")) or _num(wallet.quote.get("lastPrice"))
            bid = _num(wallet.quote.get("bid1")) or fair
            ask = _num(wallet.quote.get("ask1")) or fair
            ts = wallet.quote.get("time")
            mark_time = int(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else None
            if bid is not None and ask is not None:
                marks[("futures", sym)] = (bid, ask, mark_time)
            elif fair is not None:
                marks[("futures", sym)] = (fair, fair, mark_time)
        missing_fut = futures_syms - {sym for market, sym in marks if market == "futures"}
        for sym in missing_fut:
            variants = tuple({sym, sym.replace("_", "/") + ":USDT"})
            candle = session.scalar(
                select(MarketCandle)
                .where(
                    MarketCandle.source == "mexc_futures",
                    MarketCandle.symbol.in_(variants),
                    MarketCandle.timeframe == "15m",
                )
                .order_by(MarketCandle.time.desc())
                .limit(1)
            )
            if candle is not None:
                close_px = _num(candle.close)
                if close_px is not None:
                    marks[("futures", sym)] = (close_px, close_px, int(candle.time))

    # Preload common USD quote legs so cross pairs (EURJPY, EURGBP, GBPJPY) can convert PnL to USD.
    fx_lookup_syms = set(forex_syms)
    for s in list(forex_syms):
        if len(s) == 6 and s.isalpha() and not s.endswith("USD"):
            q_ccy = s[3:]
            fx_lookup_syms.add(f"USD{q_ccy}")
            fx_lookup_syms.add(f"{q_ccy}USD")

    if fx_lookup_syms:
        for sym in list(fx_lookup_syms):
            generation = quotes._account_generation
            mode = "real" if workspace_id == LIVE_WORKSPACE else "demo"
            snap = quotes.snapshot(sym) if account and quotes.active_account == account and quotes._active_mode == mode else {}
            if quotes.active_account != account or quotes._active_mode != mode or quotes._account_generation != generation:
                snap = {}
            q = snap.get("quote") if isinstance(snap, dict) else None
            if isinstance(q, dict):
                bid = _num(q.get("bid"))
                ask = _num(q.get("ask"))
                px_b = bid
                px_a = ask
                ts = q.get("time")
                mark_time = int(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else None
                if px_b is not None and px_a is not None:
                    marks[("forex", sym)] = (px_b, px_a, mark_time, "tick")

        missing_fx = fx_lookup_syms - {sym for market, sym in marks if market == "forex"}
        if missing_fx:
            latest_times = (
                select(
                    WorkspaceCandle.symbol.label("sym"),
                    func.max(WorkspaceCandle.time).label("max_t"),
                )
                .where(
                    WorkspaceCandle.workspace_id == workspace_id,
                    WorkspaceCandle.symbol.in_(tuple(missing_fx)),
                    WorkspaceCandle.timeframe == "15m",
                    WorkspaceCandle.price_type == "bid",
                )
                .group_by(WorkspaceCandle.symbol)
                .subquery()
            )
            fx_rows = session.scalars(
                select(WorkspaceCandle).join(
                    latest_times,
                    (WorkspaceCandle.symbol == latest_times.c.sym)
                    & (WorkspaceCandle.time == latest_times.c.max_t),
                ).where(
                    WorkspaceCandle.workspace_id == workspace_id,
                    WorkspaceCandle.timeframe == "15m",
                )
            ).all()
            by_sym_pt: dict[str, dict[str, WorkspaceCandle]] = {}
            for candle in fx_rows:
                by_sym_pt.setdefault(candle.symbol, {})[candle.price_type] = candle
            for sym, pts in by_sym_pt.items():
                b_c = pts.get("bid")
                a_c = pts.get("ask")
                b_px = _num(b_c.close) if b_c else None
                a_px = _num(a_c.close) if a_c else None
                t_val = int((b_c or a_c).time) if (b_c or a_c) else None
                if b_px is not None and a_px is not None:
                    marks[("forex", sym)] = (b_px, a_px, t_val, "candle_15m")
    return marks


def _fx_quote_to_usd(symbol: str, marks: dict, fallback_px: float | None = None) -> float | None:
    if not isinstance(symbol, str) or len(symbol) != 6:
        return None
    base, q_ccy = symbol[:3].upper(), symbol[3:].upper()
    if q_ccy == "USD":
        return 1.0
    if base == "USD":
        ref = marks.get(("forex", symbol))
        px = ((ref[0] + ref[1]) / 2.0) if ref else fallback_px
        return (1.0 / px) if px and px > 0 else None
    direct = marks.get(("forex", f"{q_ccy}USD"))
    if direct:
        return (direct[0] + direct[1]) / 2.0
    inv = marks.get(("forex", f"USD{q_ccy}"))
    if inv and (inv[0] + inv[1]) > 0:
        return 2.0 / (inv[0] + inv[1])
    return None


def normalized(source, identity, values, *, extra=None):
    result = {field: values.get(field) for field in FIELDS}
    result.update(
        id=source + ":" + ":".join(quote(str(part), safe="") for part in identity),
        source=source,
        provenance={field: source if result[field] is not None else "unavailable" for field in FIELDS},
    )
    if extra:
        result.update(extra)
    return result


def orders():
    selected_mode = active_mode()
    demo_acc, live_acc = demo_account_id(), live_account_id()
    active = active_account_id(selected_mode)
    account_workspaces = {account: workspace for account, workspace in ((demo_acc, WORKSPACE), (live_acc, LIVE_WORKSPACE)) if account}
    if demo_acc and demo_acc == live_acc:
        if os.getenv("EXNESS_ENVIRONMENT", "").strip().lower() == "real" and not os.getenv("EXNESS_LIVE_ACCOUNT_ID", "").strip():
            account_workspaces[demo_acc] = LIVE_WORKSPACE
        else:
            account_workspaces.pop(demo_acc, None)
    previous = os.getenv("EXNESS_PREVIOUS_DEMO_ACCOUNT_ID", "").strip()
    if previous and previous not in account_workspaces and previous != live_acc:
        account_workspaces[previous] = WORKSPACE
    with Session() as session:
        futures = session.scalars(select(PaperTrade)).all()
        runner_rows = session.scalars(select(RunnerPosition)).all()
        shadow_traces = session.scalars(
            select(EvaluationTrace)
            .where(EvaluationTrace.order_id.is_(None))
            .order_by(EvaluationTrace.as_of.desc())
            .limit(400)
        ).all()
        states = session.scalars(select(ExnessExecutionState)).all()
        deals = session.scalars(select(ExnessDeal)).all()
        fx_instruments = session.scalars(select(ForexInstrumentState).where(ForexInstrumentState.workspace_id.in_((WORKSPACE, LIVE_WORKSPACE)))).all()
        fx_contract_sizes: dict[tuple[str, str], tuple[float, str | None]] = {}
        for inst in fx_instruments:
            snap = inst.snapshot if isinstance(inst.snapshot, dict) else {}
            cs = _num(snap.get("contract_size") or (snap.get("trading_conditions") or {}).get("contract_size"))
            if cs and cs > 0:
                fx_contract_sizes[(inst.workspace_id, inst.symbol)] = (cs, snap.get("account_tag"))

        exness_open_meta: dict[tuple[str, str], dict] = {}
        broker_positions = {}
        for state in states:
            for bpos in (state.snapshot or {}).get("broker", {}).get("positions", []):
                bpid = str(bpos.get("position_id") or "")
                if not bpid:
                    continue
                exness_open_meta[(state.account, bpid)] = {
                    "commission": _num(bpos.get("commission")),
                    "swap": _num(bpos.get("swap")),
                }
                broker_positions[(state.account, bpid)] = bpos

        mexc_by_trade_id = {
            str(rp.broker_order_id): rp for rp in runner_rows if rp.venue == "mexc" and rp.broker_order_id
        }
        exness_by_pid = {
            (rp.account, str(rp.broker_order_id)): rp
            for rp in runner_rows
            if rp.venue == "exness" and rp.broker_order_id
        }
        for rp in runner_rows:
            if rp.venue == "exness":
                for leg in ((rp.execution_plan or {}).get("exness_legs") or {}).values():
                    if leg.get("pid"):
                        exness_by_pid[(rp.account, str(leg["pid"]))] = rp
        fut_syms_needed = {t.symbol for t in futures if t.exit_time is None} | {
            t.symbol
            for t in shadow_traces
            if (t.label or {}).get("closed_at") is None and t.market in ("mexc", "futures")
        }
        fx_syms_needed = {
            p.symbol for p in runner_rows if p.venue == "exness" and p.status in ("open", "closing")
        } | {
            t.symbol
            for t in shadow_traces
            if (t.label or {}).get("closed_at") is None and t.market in ("exness", "forex")
        }
        for state in states:
            for pos in (state.snapshot or {}).get("broker", {}).get("positions", []):
                if pos.get("instrument"):
                    fx_syms_needed.add(pos["instrument"])

        live_marks = _latest_open_marks(session, fut_syms_needed, fx_syms_needed, LIVE_WORKSPACE if selected_mode == "real" else WORKSPACE, active if active in account_workspaces else None)
        marks_by_account = {
            account: _latest_open_marks(session, set(), fx_syms_needed, workspace, account)
            for account, workspace in account_workspaces.items()
        }

        rows = []
        order_key_by_row_id = {}
        for trade in futures:
            rp = mexc_by_trade_id.get(str(trade.id))
            is_open = trade.exit_time is None
            qty = _num(trade.quantity) or 0.0
            entry_fee = _num(trade.entry_fee) or 0.0
            funding_cost = _num(trade.funding_cost) or 0.0
            risk_amt = _num(rp.risk) if rp and rp.risk else None
            risk_dist = _num((trade.monitoring or {}).get("risk"))
            has_initial_risk = risk_amt is not None or (risk_dist is not None and risk_dist > 0)
            if risk_amt is None and qty > 0 and risk_dist is not None and risk_dist > 0:
                risk_amt = risk_dist * qty + abs(entry_fee)
            fut_mark_tuple = live_marks.get(("futures", trade.symbol)) if is_open else None
            mark_px = None
            if fut_mark_tuple is not None:
                mark_px = fut_mark_tuple[0] if trade.side == "long" else fut_mark_tuple[1]
            floating_pnl = None
            floating_r = None
            if is_open and mark_px is not None and trade.entry and qty > 0:
                sign = 1.0 if trade.side == "long" else -1.0
                gross = sign * qty * (mark_px - float(trade.entry))
                floating_pnl = round(gross - entry_fee - funding_cost, 4)
                if risk_amt and risk_amt > 0:
                    floating_r = round(floating_pnl / risk_amt, 3)

            row = normalized(
                "futures_paper",
                (trade.id,),
                {
                    "ticket": str(trade.id),
                    "symbol": trade.symbol,
                    "market": "futures",
                    "environment": "paper",
                    "side": trade.side,
                    "status": "closed" if trade.exit_time is not None else "open",
                    "strategy": rp.strategy if rp else None,
                    "entry": trade.entry,
                    "exit": trade.exit,
                    "stop": trade.stop,
                    "target": trade.target,
                    "size": trade.quantity,
                    "fee": trade.entry_fee + trade.exit_fee if trade.exit_time is not None else trade.entry_fee,
                    "funding": trade.funding_cost,
                    "net_pnl": trade.net_pnl,
                    "r_multiple": trade.net_pnl / risk_amt if has_initial_risk and trade.net_pnl is not None and risk_amt and risk_amt > 0 else None,
                    "opened_at": trade.entry_time,
                    "closed_at": trade.exit_time,
                    "reason": trade.exit_reason,
                },
                extra={
                    "trace_id": rp.trace_id if rp else None,
                    "risk_amount": round(risk_amt, 4) if risk_amt is not None else None,
                    "usd_per_price_unit": round(qty, 8) if qty > 0 else None,
                    "commission": round(-entry_fee, 4) if is_open else None,
                    "swap": round(-funding_cost, 4) if is_open else None,
                    "current_price": mark_px,
                    "mark_updated_at": fut_mark_tuple[2] if fut_mark_tuple else None,
                    "size_unit": "coin",
                    **_runner_close_fields(rp, broker_positions),
                    "floating_pnl": floating_pnl,
                    "floating_r": floating_r,
                },
            )
            rows.append(row)
            if rp and rp.order_id:
                order_key_by_row_id[rp.order_id] = row["id"]

        shadow_marks = live_marks
        for trace in shadow_traces:
            snap = trace.snapshot or {}
            planned = snap.get("planned") or {}
            if trace.mode != "shadow" and not planned:
                continue
            label = trace.label or {}
            market_name = (
                "forex"
                if trace.market == "exness"
                else "futures"
                if trace.market == "mexc"
                else trace.market
            )
            side_val = snap.get("side") or planned.get("side")
            entry_val = _num(snap.get("entry") if snap.get("entry") is not None else planned.get("entry"))
            stop_val = _num(snap.get("stop") if snap.get("stop") is not None else planned.get("stop"))
            target_val = _num(snap.get("target") if snap.get("target") is not None else planned.get("target"))

            raw_c2r = _num(((snap.get("features") or {}).get("cost_to_risk") or {}).get("value"))
            if raw_c2r is None and market_name == "futures" and entry_val and stop_val and abs(entry_val - stop_val) > 0:
                cost_to_risk_r = round((2.0 * entry_val * 0.0012) / abs(entry_val - stop_val), 4)
            else:
                cost_to_risk_r = round(raw_c2r, 4) if raw_c2r is not None else None

            is_open_shadow = label.get("closed_at") is None
            mark_price = None
            floating_r = None
            if is_open_shadow:
                mark_pair = shadow_marks.get((market_name, trace.symbol))
                if mark_pair is not None:
                    cand_bid, cand_ask, cand_ts = mark_pair[:3]
                    cand_px = cand_ask if side_val == "short" else cand_bid
                    if cand_ts is None or cand_ts >= (trace.as_of or 0):
                        mark_price = cand_px
                if (
                    mark_price is not None
                    and entry_val is not None
                    and stop_val is not None
                    and side_val in ("long", "short")
                    and abs(entry_val - stop_val) > 0
                ):
                    sign = 1.0 if side_val == "long" else -1.0
                    gross_r = sign * (mark_price - entry_val) / abs(entry_val - stop_val)
                    floating_r = round(gross_r - (cost_to_risk_r or 0.0), 3)

            rows.append(
                normalized(
                    "brain_shadow",
                    (trace.id,),
                    {
                        "ticket": trace.id[:12],
                        "symbol": trace.symbol,
                        "market": market_name,
                        "environment": "shadow",
                        "side": side_val,
                        "status": "resolved" if not is_open_shadow else snap.get("state"),
                        "strategy": trace.strategy,
                        "entry": entry_val,
                        "exit": label.get("exit_price"),
                        "stop": stop_val,
                        "target": target_val,
                        "size": snap.get("size"),
                        "net_pnl": None,
                        "r_multiple": label.get("r_multiple"),
                        "opened_at": trace.as_of,
                        "closed_at": label.get("closed_at"),
                        "reason": label.get("reason")
                        or snap.get("blocked_reason")
                        or (", ".join(snap.get("would_block") or []) or None),
                    },
                    extra={
                        "current_price": mark_price,
                        "floating_r": floating_r,
                        "cost_to_risk_r": cost_to_risk_r,
                        "is_shadow_tracking": is_open_shadow,
                        "trace_id": trace.id,
                    },
                )
            )

        accounts = {account: "live" if workspace == LIVE_WORKSPACE else "demo" for account, workspace in account_workspaces.items()}
        symbols = {account: set() for account in accounts}
        for deal in deals:
            if deal.account in symbols and (deal.snapshot or {}).get("instrument"):
                symbols[deal.account].add(deal.snapshot["instrument"])
        for state in states:
            if state.account in symbols:
                broker = (state.snapshot or {}).get("broker", {})
                symbols[state.account].update(p["instrument"] for p in broker.get("positions", []) if p.get("instrument"))

        seen_exness_pids = set()
        matched_runner_ids = set()
        for account, environment in accounts.items():
            for symbol in symbols[account]:
                _, _, _, positions = execution_account_rows(account, symbol)
                for position in sorted(positions, key=lambda row: row.get("status") != "open"):
                    pid = str(position["position_id"])
                    rp_fx = exness_by_pid.get((account, pid))
                    matched_by_pid = rp_fx is not None
                    if rp_fx is None:
                        pos_side = {"buy": "long", "sell": "short"}.get(position.get("side"), position.get("side"))
                        pos_open = position.get("open_time")
                        rp_fx = next(
                            (
                                rp
                                for rp in runner_rows
                                if rp.id not in matched_runner_ids
                                and rp.venue == "exness"
                                and rp.account == account
                                and rp.symbol == symbol
                                and rp.side == pos_side
                                and rp.status in ("open", "closing", "closed")
                                and (not rp.broker_order_id or str(rp.broker_order_id).startswith("pending:"))
                                and rp.opened_at is not None
                                and pos_open is not None
                                and abs(int(rp.opened_at) - int(pos_open)) <= 3600
                            ),
                            None,
                        )
                    if environment == "live" and position.get("status") != "closed" and rp_fx and rp_fx.status == "closed":
                        continue
                    seen_exness_pids.add((account, pid))
                    if rp_fx and rp_fx.id in matched_runner_ids and rp_fx.status in ("open", "closing"):
                        continue
                    if rp_fx is not None:
                        matched_runner_ids.add(rp_fx.id)
                    pos_side_val = {"buy": "long", "sell": "short"}.get(position.get("side"), position.get("side"))
                    pos_entry = _num(position.get("open_price"))
                    pos_stop = _num(position.get("stop")) or (rp_fx.stop if rp_fx else None)
                    pos_target = _num(position.get("target")) or (rp_fx.target if rp_fx else None)
                    lots = _num(position.get("volume"))
                    account_marks = marks_by_account[account]
                    contract = fx_contract_sizes.get((account_workspaces[account], symbol))
                    contract_sz = contract[0] if contract and contract[1] == account_tag(account) else None
                    q2usd = _fx_quote_to_usd(symbol, account_marks)
                    usd_per_price_unit = (
                        round(lots * contract_sz * q2usd, 4)
                        if lots is not None and lots > 0 and contract_sz is not None and q2usd is not None and q2usd > 0
                        else None
                    )
                    meta_costs = exness_open_meta.get((account, pid), {})
                    fx_comm = meta_costs.get("commission")
                    fx_swap = meta_costs.get("swap")

                    fx_risk_amt = _num(rp_fx.risk) if rp_fx else None
                    initial_stop = _num((rp_fx.execution_plan or {}).get("initial_stop")) if rp_fx else None
                    initial_dist = abs(pos_entry - initial_stop) if pos_entry is not None and initial_stop is not None else None

                    fx_mark_tuple = account_marks.get(("forex", symbol)) if position.get("status") == "open" else None
                    fx_mark = None
                    if fx_mark_tuple is not None:
                        fx_mark = fx_mark_tuple[1] if pos_side_val == "short" else fx_mark_tuple[0]

                    fx_floating_r = None
                    fx_floating_pnl = None
                    if (
                        position.get("status") == "open"
                        and fx_mark is not None
                        and pos_entry is not None
                        and pos_side_val in ("long", "short")
                    ):
                        sign = 1.0 if pos_side_val == "long" else -1.0
                        if usd_per_price_unit is not None and fx_comm is not None and fx_swap is not None:
                            fx_floating_pnl = round(sign * (fx_mark - pos_entry) * usd_per_price_unit + fx_comm + fx_swap, 2)
                            if fx_risk_amt and fx_risk_amt > 0:
                                fx_floating_r = round(fx_floating_pnl / fx_risk_amt, 3)
                        elif initial_dist and initial_dist > 0:
                            fx_floating_r = round(sign * (fx_mark - pos_entry) / initial_dist, 3)

                    row = normalized(
                        "forex_broker",
                        (account, pid),
                        {
                            "ticket": pid,
                            "symbol": symbol,
                            "market": "forex",
                            "environment": environment,
                            "side": pos_side_val,
                            "status": rp_fx.status if rp_fx and rp_fx.status == "closing" else position.get("status"),
                            "strategy": position.get("strategy") or (rp_fx.strategy if rp_fx else None),
                            "entry": pos_entry,
                            "exit": position.get("close_price"),
                            "stop": pos_stop,
                            "target": pos_target,
                            "size": position.get("volume"),
                            # Keep live read-only with net_pnl=None; demo uses deal-verified net PnL.
                            "net_pnl": position.get("pnl") if environment == "demo" and position.get("status") == "closed" else None,
                            "r_multiple": position.get("pnl") / fx_risk_amt if environment == "demo" and position.get("status") == "closed" and position.get("pnl") is not None and fx_risk_amt and fx_risk_amt > 0 else None,
                            "opened_at": position.get("open_time"),
                            "closed_at": position.get("close_time"),
                            "reason": (((rp_fx.execution_plan or {}).get("notification_close_reason") or position.get("close_reason"))
                                       if rp_fx and rp_fx.status == "closed" else position.get("close_reason")),
                        },
                        extra={
                            "trace_id": rp_fx.trace_id if rp_fx else None,
                            "risk_amount": round(fx_risk_amt, 2) if fx_risk_amt is not None else None,
                            "usd_per_price_unit": usd_per_price_unit,
                            "commission": round(fx_comm, 2) if fx_comm is not None else None,
                            "swap": round(fx_swap, 2) if fx_swap is not None else None,
                            "current_price": fx_mark,
                            "mark_updated_at": fx_mark_tuple[2] if fx_mark_tuple else None,
                            "mark_source": fx_mark_tuple[3] if fx_mark_tuple and len(fx_mark_tuple) > 3 else None,
                            "size_unit": "lot",
                            **_runner_close_fields(rp_fx if matched_by_pid else None, broker_positions),
                            "floating_pnl": fx_floating_pnl,
                            "floating_r": fx_floating_r,
                            "cost_complete": position.get("cost_complete"),
                            "cost_missing": position.get("cost_missing", []),
                        },
                    )
                    parts = row.get("split_parts") or []
                    if len(parts) > 1 and rp_fx and rp_fx.status in ("open", "closing"):
                        open_parts = [part for part in parts if part["status"] == "open"]
                        row["size"] = (sum(part["size"] for part in open_parts)
                                       if all(part["status"] != "unknown" and
                                              (part["status"] != "open" or part["size"] is not None)
                                              for part in parts) else None)
                        values = []
                        for part in open_parts:
                            observed = broker_positions.get((account, part["ticket"])) or {}
                            part_entry, part_comm, part_swap = (_num(observed.get(field)) for field in ("open_price", "commission", "swap"))
                            if None in (part["size"], part_entry, part_comm, part_swap, fx_mark, q2usd, contract_sz):
                                values = []
                                break
                            sign = 1.0 if pos_side_val == "long" else -1.0
                            part["floating_pnl"] = round(sign * (fx_mark - part_entry) * part["size"] * contract_sz * q2usd + part_comm + part_swap, 2)
                            values.append(part["floating_pnl"])
                        row["floating_pnl"] = round(sum(values), 2) if values and len(values) == len(open_parts) else None
                        row["floating_r"] = round(row["floating_pnl"] / fx_risk_amt, 3) if row["floating_pnl"] is not None and fx_risk_amt and fx_risk_amt > 0 else None
                    rows.append(row)
                    if rp_fx and rp_fx.order_id:
                        order_key_by_row_id[rp_fx.order_id] = row["id"]

        for rp in runner_rows:
            if rp.venue != "exness":
                continue
            if rp.id in matched_runner_ids:
                continue
            if rp.broker_order_id and (rp.account, str(rp.broker_order_id)) in seen_exness_pids:
                continue
            fx_r_risk = _num(rp.risk)
            account_marks = marks_by_account.get(rp.account, {})
            fx_r_tuple = account_marks.get(("forex", rp.symbol)) if rp.status in ("open", "closing") else None
            fx_r_mark = (fx_r_tuple[1] if rp.side == "short" else fx_r_tuple[0]) if fx_r_tuple else None
            fx_r_units = _num(rp.size)
            fx_r_q2usd = _fx_quote_to_usd(rp.symbol, account_marks)
            fx_r_usd_unit = (
                round(fx_r_units * fx_r_q2usd, 4)
                if fx_r_units is not None and fx_r_units > 0 and fx_r_q2usd is not None and fx_r_q2usd > 0
                else None
            )
            fx_r_float_r = None
            fx_r_float_pnl = None
            fx_initial_stop = _num((rp.execution_plan or {}).get("initial_stop"))
            if (
                rp.status in ("open", "closing")
                and fx_r_mark is not None
                and rp.entry is not None
                and rp.side in ("long", "short")
            ):
                sign = 1.0 if rp.side == "long" else -1.0
                if fx_r_usd_unit is not None:
                    fx_r_float_pnl = round(sign * (fx_r_mark - float(rp.entry)) * fx_r_usd_unit, 2)
                    if fx_r_risk and fx_r_risk > 0:
                        fx_r_float_r = round(fx_r_float_pnl / fx_r_risk, 3)
                elif fx_initial_stop is not None and abs(float(rp.entry) - fx_initial_stop) > 0:
                    fx_r_float_r = round(sign * (fx_r_mark - float(rp.entry)) / abs(float(rp.entry) - fx_initial_stop), 3)

            row = normalized(
                "forex_demo_runner",
                (rp.id,),
                {
                    "ticket": str(rp.broker_order_id or rp.id[:12]),
                    "symbol": rp.symbol,
                    "market": "forex",
                    "environment": accounts.get(rp.account, "unknown"),
                    "side": rp.side,
                    "status": rp.status,
                    "strategy": rp.strategy,
                    "entry": rp.entry,
                    "exit": None,
                    "stop": rp.stop,
                    "target": rp.target,
                    "size": rp.size,
                    "net_pnl": rp.net_pnl if rp.status == "closed" else None,
                    "r_multiple": (rp.net_pnl / rp.risk) if rp.net_pnl is not None and rp.risk else None,
                    "opened_at": rp.opened_at,
                    "closed_at": rp.closed_at,
                    "reason": (rp.execution_plan or {}).get("notification_close_reason") if rp.status == "closed" else rp.status,
                },
                extra={
                    "trace_id": rp.trace_id,
                    "risk_amount": round(fx_r_risk, 2) if fx_r_risk is not None else None,
                    "usd_per_price_unit": fx_r_usd_unit,
                    "commission": None,
                    "swap": None,
                    "current_price": fx_r_mark,
                    "mark_updated_at": fx_r_tuple[2] if fx_r_tuple else None,
                    "mark_source": fx_r_tuple[3] if fx_r_tuple and len(fx_r_tuple) > 3 else None,
                    "size_unit": "units",
                    **_runner_close_fields(rp, broker_positions),
                    "floating_pnl": fx_r_float_pnl if rp.status == "open" else None,
                    "floating_r": fx_r_float_r if rp.status == "open" else None,
                },
            )
            rows.append(row)
            if rp.order_id:
                order_key_by_row_id[rp.order_id] = row["id"]

        closed = {
            row["id"]: row
            for row in rows
            if row["status"] in ("closed", "resolved") and row["closed_at"] is not None
        }
        if closed:
            labels = {}
            lookup_ids = set(closed) | set(order_key_by_row_id)
            traces = session.scalars(select(EvaluationTrace).where(EvaluationTrace.order_id.in_(lookup_ids))).all()
            for trace in traces:
                target_id = trace.order_id if trace.order_id in closed else order_key_by_row_id.get(trace.order_id)
                if not target_id or target_id not in closed:
                    continue
                label = trace.label or {}
                row = closed[target_id]
                value = label.get("r_multiple")
                if (
                    label.get("closed_at") == row["closed_at"]
                    and type(value) in (int, float)
                    and math.isfinite(value)
                    and label.get("source")
                ):
                    labels.setdefault(target_id, set()).add(value)
            for oid, values in labels.items():
                if len(values) == 1 and closed[oid]["r_multiple"] is None:
                    closed[oid]["r_multiple"] = values.pop()
                    closed[oid]["provenance"]["r_multiple"] = "evaluation_trace"
    return rows


def _matches_status(row: dict, status: str | None) -> bool:
    if status is None:
        return True
    row_status = (row.get("status") or "").lower()
    want = status.lower()
    if row_status == want:
        return True
    if want == "closed":
        return row_status in ("closed", "resolved", "cancelled", "canceled")
    if want == "pending":
        return row_status in ("pending", "staging", "waiting", "queued")
    if want == "open":
        return row_status in ("open", "active", "closing") or (
            row.get("environment") == "shadow" and row.get("closed_at") is None
        )
    return False


@router.get("")
def list_orders(
    symbol: str | None = None,
    market: str | None = None,
    environment: str | None = None,
    side: str | None = None,
    status: str | None = None,
    strategy: str | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=200),
):
    filters = {
        "symbol": symbol,
        "market": market,
        "environment": environment,
        "side": side,
        "strategy": strategy,
    }
    rows = [
        row
        for row in orders()
        if _matches_status(row, status)
        and all(value is None or row[key] == value for key, value in filters.items())
    ]
    rows.sort(key=lambda row: (row["opened_at"] or 0, row["id"]), reverse=True)
    return {"items": rows[offset : offset + limit], "total": len(rows), "offset": offset, "limit": limit}


@router.get("/{order_id}/candles")
def order_candles(order_id: str):
    selected_mode = active_mode()
    order = next((row for row in orders() if row["id"] == order_id), None)
    if not order:
        raise HTTPException(404, "Order not found")
    anchor = order["opened_at"]
    if anchor is None:
        return {"candles": [], "source": "unavailable", "timeframe": "15m"}
    anchor = int(anchor) // 900 * 900
    end = max(anchor, int(order["closed_at"] or time.time()) // 900 * 900)
    if order["closed_at"] is not None:
        end += 12 * 900
    with Session() as session:
        if order["market"] == "futures":
            model = MarketCandle
            sym = order["symbol"]
            sym_variants = tuple({sym, sym.replace("_", "/") + ":USDT"})
            conditions = (model.source == "mexc_futures", model.symbol.in_(sym_variants), model.timeframe == "15m")
            source = "mexc_futures"
        else:
            if order["environment"] not in ("demo", "live", "shadow"):
                return {"candles": [], "source": "unavailable", "timeframe": "15m"}
            workspace_id = LIVE_WORKSPACE if order["environment"] == "live" or (order["environment"] == "shadow" and selected_mode == "real") else WORKSPACE
            model = WorkspaceCandle
            conditions = (
                model.workspace_id == workspace_id,
                model.symbol == order["symbol"],
                model.timeframe == "15m",
                model.price_type == "bid",
            )
            source = f"{workspace_id}_bid"
        candles = session.scalars(
            select(model).where(*conditions, model.time >= anchor - 24 * 900, model.time <= end).order_by(model.time)
        ).all()
        candle_list = [
            {key: getattr(candle, key) for key in ("time", "open", "high", "low", "close")}
            for candle in candles
        ]
        return {
            "candles": candle_list,
            "current_price": candle_list[-1]["close"] if candle_list else None,
            "source": source,
            "timeframe": "15m",
        }
