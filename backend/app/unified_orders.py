"""Read-only normalized order history. Mount under the existing password middleware."""
import math
import os
import time
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select

from .db import EvaluationTrace, ExnessDeal, ExnessExecutionState, ForexPaperTrade, MarketCandle, PaperTrade, Session, WorkspaceCandle
from .exness_execution import execution_account_rows
from .exness_mode import live_mode
from .forex_paper import STRATEGY_CHANNELS

router = APIRouter(prefix="/api/orders/unified", tags=["orders"])
FIELDS = ("ticket", "symbol", "market", "environment", "side", "status", "strategy", "entry", "exit",
          "stop", "target", "size", "fee", "funding", "slippage", "net_pnl", "r_multiple", "opened_at",
          "closed_at", "reason")


def normalized(source, identity, values):
    result = {field: values.get(field) for field in FIELDS}
    result.update(id=source + ":" + ":".join(quote(str(part), safe="") for part in identity), source=source,
                  provenance={field: source if result[field] is not None else "unavailable" for field in FIELDS})
    return result


def orders():
    with Session() as session:
        futures = session.scalars(select(PaperTrade)).all()
        shadow = session.scalars(select(ForexPaperTrade)).all()
        states = session.scalars(select(ExnessExecutionState)).all()
        deals = session.scalars(select(ExnessDeal)).all()
        rows = [normalized("futures_paper", (trade.id,), {
            "ticket": str(trade.id), "symbol": trade.symbol, "market": "futures", "environment": "paper",
            "side": trade.side, "status": "closed" if trade.exit_time is not None else "open",
            "entry": trade.entry, "exit": trade.exit, "stop": trade.stop, "target": trade.target,
            "size": trade.quantity, "fee": trade.entry_fee + trade.exit_fee if trade.exit_time is not None else trade.entry_fee,
            "funding": trade.funding_cost, "net_pnl": trade.net_pnl, "opened_at": trade.entry_time,
            "closed_at": trade.exit_time, "reason": trade.exit_reason,
        }) for trade in futures]
        for trade in shadow:
            data = trade.snapshot or {}
            rows.append(normalized("forex_shadow", (trade.workspace_id, trade.channel, trade.confirm_time), {
                "symbol": data.get("symbol", "XAUUSD"), "market": "forex", "environment": "shadow",
                "side": data.get("side"), "status": data.get("status"),
                "strategy": data.get("strategy") or STRATEGY_CHANNELS.get(trade.channel),
                "entry": data.get("entry"), "exit": data.get("exit"), "stop": data.get("stop"),
                "target": data.get("target"), "size": data.get("units"), "fee": data.get("commission_usd"),
                "slippage": data.get("entry_slippage_usd"), "net_pnl": data.get("pnl"),
                "r_multiple": data.get("net_r"), "opened_at": data.get("entry_time"),
                "closed_at": data.get("exit_time"), "reason": data.get("reason") or data.get("exit_source"),
            }))
        active = os.getenv("EXNESS_ACCOUNT_ID", "").strip()
        previous = os.getenv("EXNESS_PREVIOUS_DEMO_ACCOUNT_ID", "").strip()
        accounts = {active: "live" if live_mode() else "demo"} if active else {}
        if previous and previous != active:
            accounts[previous] = "demo"
        symbols = {account: set() for account in accounts}
        for deal in deals:
            if deal.account in symbols and (deal.snapshot or {}).get("instrument"):
                symbols[deal.account].add(deal.snapshot["instrument"])
        for state in states:
            if state.account in symbols:
                broker = (state.snapshot or {}).get("broker", {})
                symbols[state.account].update(p["instrument"] for p in broker.get("positions", []) if p.get("instrument"))
        for account, environment in accounts.items():
            for symbol in symbols[account]:
                _, _, _, positions = execution_account_rows(account, symbol)
                for position in positions:
                    if environment == "live" and position.get("status") != "closed":
                        continue
                    rows.append(normalized("forex_broker", (account, position["position_id"]), {
                        "ticket": str(position["position_id"]), "symbol": symbol, "market": "forex",
                        "environment": environment, "side": {"buy": "long", "sell": "short"}.get(position.get("side"), position.get("side")),
                        "status": position.get("status"), "strategy": position.get("strategy"),
                        "entry": position.get("open_price"), "exit": position.get("close_price"),
                        "stop": position.get("stop"), "target": position.get("target"), "size": position.get("volume"),
                        # Broker profit omits unverified fees/swap; it is not necessarily net P&L.
                        "opened_at": position.get("open_time"),
                        "closed_at": position.get("close_time"), "reason": position.get("close_reason"),
                    }))
        closed = {row["id"]: row for row in rows if row["status"] in ("closed", "resolved") and row["closed_at"] is not None}
        if closed:
            labels = {}
            traces = session.scalars(select(EvaluationTrace).where(EvaluationTrace.order_id.in_(closed))).all()
            for trace in traces:
                label = trace.label or {}
                row = closed[trace.order_id]
                value = label.get("r_multiple")
                if (label.get("closed_at") == row["closed_at"] and type(value) in (int, float)
                        and math.isfinite(value) and label.get("source")):
                    labels.setdefault(trace.order_id, set()).add(value)
            for order_id, values in labels.items():
                if len(values) == 1 and closed[order_id]["r_multiple"] is None:
                    closed[order_id]["r_multiple"] = values.pop()
                    closed[order_id]["provenance"]["r_multiple"] = "evaluation_trace"
    return rows


@router.get("")
def list_orders(symbol: str | None = None, market: str | None = None, environment: str | None = None,
                side: str | None = None, status: str | None = None, strategy: str | None = None,
                offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
    filters = {"symbol": symbol, "market": market, "environment": environment, "side": side,
               "status": status, "strategy": strategy}
    # ponytail: materializes legacy snapshots; move filtering into indexed columns when histories grow.
    rows = [row for row in orders() if all(value is None or row[key] == value for key, value in filters.items())]
    rows.sort(key=lambda row: (row["opened_at"] or 0, row["id"]), reverse=True)
    return {"items": rows[offset:offset + limit], "total": len(rows), "offset": offset, "limit": limit}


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
            conditions = (model.source == "mexc_futures", model.symbol == order["symbol"], model.timeframe == "15m")
            source = "mexc_futures"
        else:
            model = WorkspaceCandle
            conditions = (model.workspace_id == "exness_forex", model.symbol == order["symbol"],
                          model.timeframe == "15m", model.price_type == "bid")
            source = "exness_forex_bid"
        candles = session.scalars(select(model).where(*conditions, model.time >= anchor - 24 * 900,
                                                     model.time <= end).order_by(model.time)).all()
        return {"candles": [{key: getattr(candle, key) for key in ("time", "open", "high", "low", "close")} for candle in candles],
                "source": source, "timeframe": "15m"}
