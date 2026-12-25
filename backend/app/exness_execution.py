"""Exness broker account verification, deal history sync, and read-only broker telemetry.

Entry/exit decisions for Forex/Gold live in bot/runner_worker.py + backend/app/runner.py.
This module handles read-only quote reads, deal history pagination sync, account verification (C6),
and normalized Exness position/deal reporting.
"""

import csv
import io
import json
import os
import time
from datetime import datetime, timezone
from urllib.request import urlopen

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import (
    ExnessDeal,
    ExnessExecutionState,
    RunnerPosition,
    Session,
)
from .exness import ExnessError
from .exness_costs import deal_cost_audit
from .exness_demo_client import ExnessDemoClient, ExnessLiveClient, positive_decimal, validate_quote
from .exness_mode import (
    active_account_id,
    active_mode,
    demo_account_id,
    execution_configured,
    live_mode,
    live_risk_limits,
    opening_configured,
)
from .forex_position_groups import group_page, position_groups
from .forex_symbols import configured_symbols, request_symbol

router = APIRouter(prefix="/api/workspaces/exness_forex/execution")


def enabled():
    return bool(active_account_id()) and execution_configured() and bool(configured_symbols())


def execution_client(api):
    return ExnessLiveClient(api) if live_mode() else ExnessDemoClient(api)


def max_positions():
    try:
        flag = "EXNESS_LIVE_MAX_POSITIONS" if live_mode() else "EXNESS_DEMO_MAX_POSITIONS"
        return min(66, max(1, int(os.getenv(flag, "1"))))
    except ValueError:
        return 1


def max_positions_per_symbol():
    try:
        flag = "EXNESS_LIVE_MAX_POSITIONS_PER_SYMBOL" if live_mode() else "EXNESS_DEMO_MAX_POSITIONS_PER_SYMBOL"
        return min(6, max(1, int(os.getenv(flag, "1" if live_mode() else "6"))))
    except ValueError:
        return 1


def utc(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def live_quote(symbol="XAUUSD", *, account=None):
    from .app_auth import quote_request

    deadline = time.monotonic() + 5
    with urlopen(quote_request(symbol, entry=True), timeout=5) as stream:
        while time.monotonic() < deadline:
            line = stream.readline()
            if not line:
                break
            if line.startswith(b"data: "):
                data = json.loads(line[6:])
                if data.get("symbol") == symbol and data.get("status") == "live":
                    expected_acc = account or (active_account_id() if live_mode() else None)
                    if expected_acc and data.get("account") != expected_acc:
                        raise ExnessError("Live quote account mismatch")
                    return validate_quote(data.get("quote") or {})
    raise ExnessError(f"Fresh {symbol} quote unavailable")


def history(api, kind, start, end):
    params = {"from": utc(start), "to": utc(end), "limit": 200}
    for _ in range(20):
        page = api.get(f"/v1/history/accounts/{api.account_id}/{kind}", params)
        yield from page["items"]
        if not page.get("has_more"):
            return
        cursor = page.get("next_cursor")
        if not cursor:
            raise ExnessError("Broker history incomplete: missing cursor")
        params = {"cursor": cursor, "limit": 200}
    raise ExnessError("Broker history pagination incomplete; no new orders")


def _deal_amount(raw):
    if isinstance(raw, dict):
        raw = raw.get("amount")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _locked_account_state(session, account, now, *, is_live):
    insert = sqlite_insert if session.bind.dialect.name == "sqlite" else postgres_insert
    session.execute(insert(ExnessExecutionState).values(
        account=account, enabled=not is_live, started_at=now,
        snapshot={"history_from": now - 86400},
    ).on_conflict_do_nothing(index_elements=["account"]))
    return session.get(ExnessExecutionState, account, with_for_update=True, populate_existing=True)


def sync_deals(api, now=None):
    now = int(time.time()) if now is None else int(now)
    is_live = getattr(api, "_mode", None) == "real" if hasattr(api, "_mode") else live_mode()
    with Session() as session:
        state = session.get(ExnessExecutionState, api.account_id)
        start = state.snapshot.get("history_until", state.started_at - 86400) if state else now - 86400
    if start >= now:
        return
    end = min(now, start + 86400)
    items = list(history(api, "deals", max(1, start - 1), end))
    with Session.begin() as session:
        state = _locked_account_state(session, api.account_id, now, is_live=is_live)
        if state.snapshot.get("history_until", state.started_at - 86400) != start:
            return
        for item in items:
            deal = item["deal"]
            identifier = str(deal["deal_id"])
            if session.get(ExnessDeal, (api.account_id, identifier)):
                continue
            raw_time = item.get("event_time") or deal.get("event_time")
            stamp = (
                int(raw_time)
                if isinstance(raw_time, (int, float))
                else int(datetime.fromisoformat(str(raw_time).replace("Z", "+00:00")).timestamp())
            )
            session.add(
                ExnessDeal(
                    account=api.account_id,
                    deal_id=identifier,
                    position_id=str(deal["position_id"]) if deal.get("position_id") is not None else None,
                    event_time=stamp,
                    snapshot={**deal, "event_time": stamp},
                )
            )
        state.snapshot = {**state.snapshot, "history_until": end, "history_synced_at": now}


def beat(account, now=None, *, is_live=None):
    now = int(time.time()) if now is None else int(now)
    if is_live is None:
        is_live = live_mode()
    with Session.begin() as session:
        state = _locked_account_state(session, account, now, is_live=is_live)
        state.snapshot = {**state.snapshot, "heartbeat": now}


def verify_and_sync_account(api, now=None):
    """Verify broker account mode and stop modification capability (C6) and sync deal history."""
    now = int(time.time()) if now is None else int(now)
    if not enabled():
        return "disabled"
    mode = getattr(api, "_mode", active_mode())
    is_live = mode == "real"
    if active_mode() != mode or active_account_id(mode) != api.account_id:
        return "mode_changed"
    beat(api.account_id, now, is_live=is_live)
    client = execution_client(api)
    client.verify_account()
    avail = getattr(api, "available_instruments", configured_symbols())
    candidates = [sym for sym in configured_symbols() if sym in avail] or [configured_symbols()[0]]
    last_market_err = None
    for probe_symbol in candidates:
        try:
            client.prepare(probe_symbol, require_flat=False)
            last_market_err = None
            break
        except ExnessError as exc:
            if "Market execution unavailable" in str(exc):
                last_market_err = exc
                continue
            raise
    if last_market_err is not None:
        raise last_market_err
    broker = client.snapshot()
    with Session.begin() as session:
        state = _locked_account_state(session, api.account_id, now, is_live=is_live)
        if active_mode(session) != mode or active_account_id(mode) != api.account_id:
            return "mode_changed"
        state.snapshot = {
            **state.snapshot,
            "heartbeat": now,
            "broker": broker,
            "error": None,
            "demo_verified": not is_live,
            "account_mode": "real" if is_live else "demo",
            "verified_at": now,
            "stop_management_available": bool(getattr(client, "can_modify", False)),
        }
    sync_deals(api, now)
    return "verified"


def record_error(account, exc, now=None, symbol=None):
    now = int(time.time()) if now is None else int(now)
    with Session.begin() as session:
        state = session.get(ExnessExecutionState, account, with_for_update=True)
        if state:
            msg = type(exc).__name__ + ": " + str(exc)[:200]
            state.snapshot = {
                **state.snapshot,
                "error": type(exc).__name__,
                "error_msg": msg,
                "error_at": now,
                "error_symbol": symbol,
            }


def _match_runner_position(runner_rows, pid, deals):
    comments = {str(d.get("comment")) for d in deals if d.get("comment")}
    for rp in runner_rows:
        if rp.broker_order_id and str(rp.broker_order_id) == str(pid):
            return rp
        if rp.order_id and rp.order_id[:32] in comments:
            return rp
    return None


def execution_account_rows(account, symbol):
    with Session() as session:
        state = session.get(ExnessExecutionState, account)
        deals = session.scalars(
            select(ExnessDeal)
            .where(ExnessDeal.account == account, ExnessDeal.position_id.is_not(None))
            .order_by(ExnessDeal.event_time, ExnessDeal.deal_id)
        ).all()
        runner_rows = session.scalars(
            select(RunnerPosition)
            .where(RunnerPosition.account == account, RunnerPosition.symbol == symbol)
            .order_by(RunnerPosition.opened_at.desc())
        ).all()
    meta = state.snapshot if state else {}
    broker = meta.get("broker", {})
    positions = {}
    for row in deals:
        deal, pid = row.snapshot, str(row.position_id)
        if deal.get("instrument") != symbol:
            continue
        position = positions.setdefault(
            pid,
            {
                "symbol": symbol,
                "position_id": pid,
                "side": None,
                "volume": None,
                "open_time": None,
                "open_price": None,
                "close_time": None,
                "close_price": None,
                "status": "history_incomplete",
                "pnl": None,
                "deals": [],
                "source": "external",
            },
        )
        position["deals"].append(deal)
    for position in broker.get("positions", []):
        if position.get("instrument") == symbol:
            pid = str(position["position_id"])
            row = positions.setdefault(
                pid,
                {
                    "symbol": symbol,
                    "position_id": pid,
                    "close_time": None,
                    "close_price": None,
                    "pnl": None,
                    "deals": [],
                    "source": "external",
                },
            )
            row.update(
                side=position["direction"],
                volume=float(position["volume"]),
                open_price=float(position["open_price"]),
                status="open",
                open_time=int(datetime.fromisoformat(position["create_time"].replace("Z", "+00:00")).timestamp()),
            )
    active = {str(position["position_id"]): position for position in broker.get("positions", [])}
    active_ids = set(active)
    for pid, position in positions.items():
        opens = [deal for deal in position["deals"] if deal.get("type") == "open"]
        closes = [deal for deal in position["deals"] if deal.get("type") == "close"]
        initial_volume = sum(float(deal["volume"]) for deal in opens) if opens else None
        position.update(
            initial_volume=initial_volume,
            has_closes=bool(closes),
            remaining_volume=float(active[pid]["volume"]) if pid in active else None,
            ownership_verified=False,
            setup_id=None,
        )
        if opens:
            volume = sum(float(deal["volume"]) for deal in opens)
            position.update(
                side=opens[0]["direction"],
                volume=volume,
                open_time=opens[0]["event_time"],
                open_price=sum(float(deal["price"]) * float(deal["volume"]) for deal in opens) / volume,
            )
        if closes:
            volume = sum(float(deal["volume"]) for deal in closes)
            position.update(
                close_time=closes[-1]["event_time"],
                close_price=sum(float(deal["price"]) * float(deal["volume"]) for deal in closes) / volume,
            )
            if any(_deal_amount(deal.get("profit")) is None for deal in closes):
                position["pnl"] = None
            else:
                total_net = 0.0
                for deal in position["deals"]:
                    total_net += (_deal_amount(deal.get("profit")) or 0.0)
                    total_net += (_deal_amount(deal.get("commission")) or 0.0)
                    total_net += (_deal_amount(deal.get("swap")) or 0.0)
                position["pnl"] = total_net
        audit = deal_cost_audit(position["deals"]) if closes else None
        position["cost_complete"] = audit["cost_complete"] if audit else None
        position["cost_missing"] = audit["cost_missing"] if audit else []
        if pid in active_ids:
            position["status"] = "open"
        elif (
            opens
            and closes
            and sum(positive_decimal(deal["volume"]) for deal in closes)
            >= sum(positive_decimal(deal["volume"]) for deal in opens)
        ):
            position["status"] = "closed"
            position["remaining_volume"] = 0
        matched = _match_runner_position(runner_rows, pid, position["deals"])
        if matched is not None:
            position.update(
                source="runner",
                ownership_verified=True,
                setup_id=f"runner:{matched.id}",
                strategy=matched.strategy,
                stop=matched.stop,
                target=matched.target,
                signal_time=matched.opened_at,
                close_reason="closed" if matched.status == "closed" else None,
            )
        for order in broker.get("orders", []):
            if str(order.get("position_id")) == pid and order.get("order_type") == "sltp":
                position.update(
                    stop=float(order.get("stop_loss_price") or 0) or None,
                    target=float(order.get("take_profit_price") or 0) or None,
                )
    rows = sorted(positions.values(), key=lambda row: row.get("open_time") or 0, reverse=True)
    return state, broker, runner_rows, rows


@router.get("/history/demo")
def demo_history(offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100), symbol: str = "XAUUSD"):
    request_symbol(symbol)
    active_account = active_account_id()
    prev_demo = os.getenv("EXNESS_PREVIOUS_DEMO_ACCOUNT_ID", "").strip()
    account = (prev_demo or demo_account_id()) if live_mode() else active_account
    if not account or (live_mode() and account == active_account):
        raise HTTPException(404, "Demo history is not configured")

    state, _, _, rows = execution_account_rows(account, symbol)
    meta = state.snapshot if state else {}
    if not (meta.get("demo_verified") is True or meta.get("demo_cutover_flat_at")):
        raise HTTPException(404, "No verified demo history")
    closed = [group for group in position_groups(rows) if group["status"] == "closed"]
    closed.sort(key=lambda group: max(leg["close_time"] or 0 for leg in group["legs"]), reverse=True)
    profits = [group["realized_pnl"] for group in closed if group["realized_pnl"] is not None]
    return {
        "symbol": symbol,
        "account_suffix": account[-4:],
        "synced_at": meta.get("history_synced_at"),
        "total": len(closed),
        "broker_profit": round(sum(profits), 2) if profits else None,
        "profit_count": len(profits),
        "cost_incomplete_count": sum(group.get("cost_complete") is False for group in closed),
        "groups": closed[offset : offset + limit],
        "has_more": offset + limit < len(closed),
    }


@router.get("")
def execution_summary(
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    symbol: str = "XAUUSD",
    view: str = "tickets",
    status: str = "all",
):
    if view not in ("tickets", "setups") or status not in ("all", "open", "closed", "bot"):
        raise HTTPException(422, "Unsupported execution view or status")
    request_symbol(symbol)
    account = active_account_id()
    state, broker, runner_rows, rows = execution_account_rows(account, symbol)
    meta = state.snapshot if state else {}
    heartbeat = meta.get("heartbeat")
    broker_positions = broker.get("positions", [])
    risk_pct = None
    try:
        risk_pct = float(live_risk_limits()[0]) if live_mode() else 0.5
    except ExnessError:
        pass
    result = {
        "enabled": enabled() and opening_configured() and bool(state and state.enabled),
        "configured": enabled(),
        "opening_configured": opening_configured(),
        "account_mode": "real" if live_mode() else "demo",
        "worker_online": bool(heartbeat and time.time() - heartbeat < 90),
        "heartbeat": heartbeat,
        "account": account,
        "strategy": "runner",
        "risk_percent": risk_pct,
        "symbol": symbol,
        "max_concurrent": max_positions(),
        "max_concurrent_per_symbol": max_positions_per_symbol(),
        "stop_management_available": meta.get("stop_management_available", False),
        "error": meta.get("error"),
        "error_msg": meta.get("error_msg") if meta.get("error") else None,
        "error_at": meta.get("error_at") if meta.get("error") else None,
        "error_symbol": meta.get("error_symbol") if meta.get("error") else None,
        "account_state": broker.get("account_state"),
        "synced_at": meta.get("history_synced_at"),
        "history_from": meta.get("history_from", state.started_at - 86400) if state else None,
        "positions": rows[offset : offset + limit],
        "total": len(rows),
        "has_more": offset + limit < len(rows),
        "open_count": len(broker_positions),
        "orders": broker.get("orders", []),
        "symbol_open_count": sum(p.get("instrument") == symbol for p in broker_positions),
        "closed_count": sum(row["status"] == "closed" for row in rows),
        "broker_profit": round(sum(row.get("pnl") or 0 for row in rows), 2),
        "cost_incomplete_count": sum(row["status"] == "closed" and row.get("cost_complete") is False for row in rows),
        "runner_positions_count": len(runner_rows),
    }
    if view == "setups":
        result.update(group_page(position_groups(rows), offset, limit, status), view=view)
        result["positions"] = [leg for group in result["groups"] for leg in group["legs"]]
    return result


@router.get("/trades.csv")
def execution_csv(symbol: str = "XAUUSD"):
    request_symbol(symbol)
    fields = (
        "symbol",
        "position_id",
        "source",
        "side",
        "status",
        "volume",
        "open_time",
        "open_price",
        "close_time",
        "close_price",
        "stop",
        "target",
        "pnl",
        "signal_time",
        "reason",
    )

    def rows():
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(fields)
        yield buffer.getvalue()
        offset = 0
        while True:
            page = execution_summary(offset=offset, limit=100, symbol=symbol)
            for position in page["positions"]:
                values = [position.get(field) for field in fields]
                values = [
                    "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
                    for value in values
                ]
                buffer.seek(0)
                buffer.truncate(0)
                writer.writerow(values)
                yield buffer.getvalue()
            if not page["has_more"]:
                break
            offset += 100

    return StreamingResponse(
        rows(),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="exness-{symbol}-trades.csv"',
            "Cache-Control": "no-store",
        },
    )


class ExecutionControl(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@router.patch("")
def control(body: ExecutionControl, symbol: str = "XAUUSD", account: str | None = None):
    request_symbol(symbol)
    if not enabled():
        raise HTTPException(409, "Exness execution not configured")
    selected_account = active_account_id()
    if (live_mode() or account is not None) and account != selected_account:
        raise HTTPException(409, "Exness account selection changed")
    with Session.begin() as session:
        state = session.get(ExnessExecutionState, selected_account, with_for_update=True)
        if not state:
            raise HTTPException(409, "Executor has not verified account")
        if body.enabled and live_mode():
            if (
                not opening_configured()
                or state.snapshot.get("account_mode") != "real"
                or state.snapshot.get("stop_management_available") is not True
                or not 0 <= time.time() - state.snapshot.get("verified_at", 0) < 90
            ):
                raise HTTPException(409, "Live opening is disabled or account has not been recently verified")
        state.enabled = body.enabled
        if body.enabled:
            state.snapshot = {**state.snapshot, "armed_at": int(time.time())}
            state.snapshot.pop("demo_cutover_flat_at", None)
    return {"enabled": body.enabled}
