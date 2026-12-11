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
    MarketCandle,
    PaperTrade,
    PaperWallet,
    RunnerPosition,
    Session,
    WorkspaceCandle,
)
from .exness_execution import execution_account_rows
from .exness_mode import live_mode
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


def _latest_open_marks(session, futures_syms: set[str], forex_syms: set[str]):
    """Fetch latest bid/fair/close mark per symbol without N+1 queries."""
    from .exness_quotes import quotes

    marks: dict[tuple[str, str], tuple[float, int | None]] = {}
    if futures_syms:
        for wallet in session.scalars(select(PaperWallet)).all():
            if not (1 <= wallet.id <= len(FUTURES_SYMBOLS)):
                continue
            sym = FUTURES_SYMBOLS[wallet.id - 1]
            if sym not in futures_syms or not isinstance(wallet.quote, dict):
                continue
            price = _num(wallet.quote.get("fairPrice")) or _num(wallet.quote.get("lastPrice"))
            ts = wallet.quote.get("time")
            mark_time = int(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else None
            if price is not None:
                marks[("futures", sym)] = (price, mark_time)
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
                    marks[("futures", sym)] = (close_px, int(candle.time))

    if forex_syms:
        for sym in list(forex_syms):
            snap = quotes.snapshot(sym)
            q = snap.get("quote") if isinstance(snap, dict) else None
            if isinstance(q, dict):
                px = _num(q.get("bid")) or _num(q.get("ask"))
                ts = q.get("time")
                mark_time = int(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else None
                if px is not None:
                    marks[("forex", sym)] = (px, mark_time)

        missing_fx = forex_syms - {sym for market, sym in marks if market == "forex"}
        if missing_fx:
            latest_times = (
                select(
                    WorkspaceCandle.symbol.label("sym"),
                    func.max(WorkspaceCandle.time).label("max_t"),
                )
                .where(
                    WorkspaceCandle.workspace_id == "exness_forex",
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
                    WorkspaceCandle.workspace_id == "exness_forex",
                    WorkspaceCandle.timeframe == "15m",
                    WorkspaceCandle.price_type == "bid",
                )
            ).all()
            for candle in fx_rows:
                close_px = _num(candle.close)
                if close_px is not None:
                    marks[("forex", candle.symbol)] = (close_px, int(candle.time))
    return marks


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

        mexc_by_trade_id = {
            str(rp.broker_order_id): rp for rp in runner_rows if rp.venue == "mexc" and rp.broker_order_id
        }
        exness_by_pid = {
            (rp.account, str(rp.broker_order_id)): rp
            for rp in runner_rows
            if rp.venue == "exness" and rp.broker_order_id
        }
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

        live_marks = _latest_open_marks(session, fut_syms_needed, fx_syms_needed)

        rows = []
        order_key_by_row_id = {}
        for trade in futures:
            rp = mexc_by_trade_id.get(str(trade.id))
            is_open = trade.exit_time is None
            risk_amt = _num(rp.risk) if rp and rp.risk else None
            if risk_amt is None and trade.entry and trade.stop and trade.quantity:
                risk_amt = abs(float(trade.entry) - float(trade.stop)) * float(trade.quantity)
            mark_px = live_marks.get(("futures", trade.symbol), (None, None))[0] if is_open else None
            floating_pnl = None
            floating_r = None
            if is_open and mark_px is not None and trade.entry and trade.quantity:
                sign = 1.0 if trade.side == "long" else -1.0
                gross = sign * float(trade.quantity) * (mark_px - float(trade.entry))
                floating_pnl = round(gross - float(trade.entry_fee or 0.0) - float(trade.funding_cost or 0.0), 4)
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
                    "opened_at": trade.entry_time,
                    "closed_at": trade.exit_time,
                    "reason": trade.exit_reason,
                },
                extra={
                    "trace_id": rp.trace_id if rp else None,
                    "risk_amount": round(risk_amt, 4) if risk_amt is not None else None,
                    "current_price": mark_px,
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
                    cand_px, cand_ts = mark_pair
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

        from .exness_mode import active_account_id, demo_account_id, live_account_id

        active = active_account_id()
        demo_acc = demo_account_id()
        live_acc = live_account_id()
        previous = os.getenv("EXNESS_PREVIOUS_DEMO_ACCOUNT_ID", "").strip()
        accounts = {}
        if demo_acc:
            accounts[demo_acc] = "demo"
        if live_acc:
            accounts[live_acc] = "live"
        if active and active not in accounts:
            accounts[active] = "live" if live_mode() else "demo"
        if previous and previous not in accounts:
            accounts[previous] = "demo"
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
                for position in positions:
                    if environment == "live" and position.get("status") != "closed":
                        continue
                    pid = str(position["position_id"])
                    seen_exness_pids.add((account, pid))
                    rp_fx = exness_by_pid.get((account, pid))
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
                    if rp_fx is not None:
                        matched_runner_ids.add(rp_fx.id)
                    pos_side_val = {"buy": "long", "sell": "short"}.get(position.get("side"), position.get("side"))
                    pos_entry = _num(position.get("open_price"))
                    pos_stop = _num(position.get("stop")) or (rp_fx.stop if rp_fx else None)
                    pos_target = _num(position.get("target")) or (rp_fx.target if rp_fx else None)
                    fx_risk_amt = _num(rp_fx.risk) if rp_fx and rp_fx.risk else None
                    fx_mark = (
                        live_marks.get(("forex", symbol), (None, None))[0]
                        if position.get("status") == "open"
                        else None
                    )
                    fx_floating_r = None
                    fx_floating_pnl = None
                    if (
                        position.get("status") == "open"
                        and fx_mark is not None
                        and pos_entry is not None
                        and pos_stop is not None
                        and pos_side_val in ("long", "short")
                        and abs(pos_entry - pos_stop) > 0
                    ):
                        sign = 1.0 if pos_side_val == "long" else -1.0
                        fx_floating_r = round(sign * (fx_mark - pos_entry) / abs(pos_entry - pos_stop), 3)
                        if fx_risk_amt and fx_risk_amt > 0:
                            fx_floating_pnl = round(fx_floating_r * fx_risk_amt, 2)

                    row = normalized(
                        "forex_broker",
                        (account, pid),
                        {
                            "ticket": pid,
                            "symbol": symbol,
                            "market": "forex",
                            "environment": environment,
                            "side": pos_side_val,
                            "status": position.get("status"),
                            "strategy": position.get("strategy") or (rp_fx.strategy if rp_fx else None),
                            "entry": pos_entry,
                            "exit": position.get("close_price"),
                            "stop": pos_stop,
                            "target": pos_target,
                            "size": position.get("volume"),
                            # Keep live read-only with net_pnl=None; demo uses deal-verified net PnL.
                            "net_pnl": position.get("pnl") if environment == "demo" and position.get("status") == "closed" else None,
                            "opened_at": position.get("open_time"),
                            "closed_at": position.get("close_time"),
                            "reason": position.get("close_reason"),
                        },
                        extra={
                            "trace_id": rp_fx.trace_id if rp_fx else None,
                            "risk_amount": round(fx_risk_amt, 2) if fx_risk_amt is not None else None,
                            "current_price": fx_mark,
                            "floating_pnl": fx_floating_pnl,
                            "floating_r": fx_floating_r,
                        },
                    )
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
            fx_r_mark = live_marks.get(("forex", rp.symbol), (None, None))[0] if rp.status == "open" else None
            fx_r_float_r = None
            fx_r_float_pnl = None
            if (
                rp.status == "open"
                and fx_r_mark is not None
                and rp.entry is not None
                and rp.stop is not None
                and rp.side in ("long", "short")
                and abs(float(rp.entry) - float(rp.stop)) > 0
            ):
                sign = 1.0 if rp.side == "long" else -1.0
                fx_r_float_r = round(sign * (fx_r_mark - float(rp.entry)) / abs(float(rp.entry) - float(rp.stop)), 3)
                if fx_r_risk and fx_r_risk > 0:
                    fx_r_float_pnl = round(fx_r_float_r * fx_r_risk, 2)

            row = normalized(
                "forex_demo_runner",
                (rp.id,),
                {
                    "ticket": str(rp.broker_order_id or rp.id[:12]),
                    "symbol": rp.symbol,
                    "market": "forex",
                    "environment": "live" if live_acc and rp.account == live_acc else "demo",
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
                    "reason": rp.status,
                },
                extra={
                    "trace_id": rp.trace_id,
                    "risk_amount": round(fx_r_risk, 2) if fx_r_risk is not None else None,
                    "current_price": fx_r_mark,
                    "floating_pnl": fx_r_float_pnl,
                    "floating_r": fx_r_float_r,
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
        return row_status in ("open", "active") or (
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
            model = WorkspaceCandle
            conditions = (
                model.workspace_id == "exness_forex",
                model.symbol == order["symbol"],
                model.timeframe == "15m",
                model.price_type == "bid",
            )
            source = "exness_forex_bid"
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
