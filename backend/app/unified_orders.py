"""Read-only normalized order history across paper futures, Exness demo/live broker, and brain shadow traces."""

import math
import os
import time
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select

from .db import (
    EvaluationTrace,
    ExnessDeal,
    ExnessExecutionState,
    MarketCandle,
    PaperTrade,
    RunnerPosition,
    Session,
    WorkspaceCandle,
)
from .exness_execution import execution_account_rows
from .exness_mode import live_mode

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


def normalized(source, identity, values):
    result = {field: values.get(field) for field in FIELDS}
    result.update(
        id=source + ":" + ":".join(quote(str(part), safe="") for part in identity),
        source=source,
        provenance={field: source if result[field] is not None else "unavailable" for field in FIELDS},
    )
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
        rows = []
        order_key_by_row_id = {}
        for trade in futures:
            rp = mexc_by_trade_id.get(str(trade.id))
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
            )
            rows.append(row)
            if rp and rp.order_id:
                order_key_by_row_id[rp.order_id] = row["id"]

        for trace in shadow_traces:
            snap = trace.snapshot or {}
            planned = snap.get("planned") or {}
            if trace.mode != "shadow" and not planned:
                continue
            label = trace.label or {}
            market_name = "forex" if trace.market == "exness" else trace.market
            rows.append(
                normalized(
                    "brain_shadow",
                    (trace.id,),
                    {
                        "ticket": trace.id[:12],
                        "symbol": trace.symbol,
                        "market": market_name,
                        "environment": "shadow",
                        "side": snap.get("side") or planned.get("side"),
                        "status": "resolved" if label.get("closed_at") else snap.get("state"),
                        "strategy": trace.strategy,
                        "entry": snap.get("entry") if snap.get("entry") is not None else planned.get("entry"),
                        "exit": label.get("exit_price"),
                        "stop": snap.get("stop") if snap.get("stop") is not None else planned.get("stop"),
                        "target": snap.get("target") if snap.get("target") is not None else planned.get("target"),
                        "size": snap.get("size"),
                        "net_pnl": None,
                        "r_multiple": label.get("r_multiple"),
                        "opened_at": trace.as_of,
                        "closed_at": label.get("closed_at"),
                        "reason": label.get("reason") or snap.get("blocked_reason") or (", ".join(snap.get("would_block") or []) or None),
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
        for account, environment in accounts.items():
            for symbol in symbols[account]:
                _, _, _, positions = execution_account_rows(account, symbol)
                for position in positions:
                    if environment == "live" and position.get("status") != "closed":
                        continue
                    pid = str(position["position_id"])
                    seen_exness_pids.add((account, pid))
                    rows.append(
                        normalized(
                            "forex_broker",
                            (account, pid),
                            {
                                "ticket": pid,
                                "symbol": symbol,
                                "market": "forex",
                                "environment": environment,
                                "side": {"buy": "long", "sell": "short"}.get(position.get("side"), position.get("side")),
                                "status": position.get("status"),
                                "strategy": position.get("strategy"),
                                "entry": position.get("open_price"),
                                "exit": position.get("close_price"),
                                "stop": position.get("stop"),
                                "target": position.get("target"),
                                "size": position.get("volume"),
                                # Keep live read-only with net_pnl=None; demo uses deal-verified net PnL.
                                "net_pnl": position.get("pnl") if environment == "demo" and position.get("status") == "closed" else None,
                                "opened_at": position.get("open_time"),
                                "closed_at": position.get("close_time"),
                                "reason": position.get("close_reason"),
                            },
                        )
                    )

        for rp in runner_rows:
            if rp.venue != "exness":
                continue
            if rp.broker_order_id and (rp.account, str(rp.broker_order_id)) in seen_exness_pids:
                continue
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
                if not target_id:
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


@router.get("")
def list_orders(
    symbol: str | None = None,
    market: str | None = None,
    environment: str | None = None,
    side: str | None = None,
    status: str | None = None,
    strategy: str | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
):
    filters = {
        "symbol": symbol,
        "market": market,
        "environment": environment,
        "side": side,
        "status": status,
        "strategy": strategy,
    }
    rows = [row for row in orders() if all(value is None or row[key] == value for key, value in filters.items())]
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
        return {
            "candles": [{key: getattr(candle, key) for key in ("time", "open", "high", "low", "close")} for candle in candles],
            "source": source,
            "timeframe": "15m",
        }
