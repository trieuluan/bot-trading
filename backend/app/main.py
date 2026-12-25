import asyncio
import hashlib
import hmac
import json
import logging
import math
import os
import threading
import time
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text

from .alerts import watchdog
from .app_auth import AUTH_TTL, COOKIE, auth_token
from .brain_api import router as brain_router
from .db import (
    BotState,
    Event,
    ExnessExecutionState,
    MarketCandle,
    MarketState,
    PaperWallet,
    RunnerPosition,
    Session,
    Workspace,
    WorkspaceCandle,
)
from .exness_execution import enabled as demo_execution_enabled
from .exness_execution import max_positions, max_positions_per_symbol
from .exness_execution import router as execution_router
from .exness_feed import LIVE_WORKSPACE, feed_summary, workspace_for_mode
from .exness_mode import active_account_id, active_mode, data_enabled
from .exness_quotes import quotes
from .exness_quotes import router as quotes_router
from .feed import load_candles, save_candles
from .forex_conversion import cost_context
from .forex_costs import spec_summary
from .forex_market_sessions import market_session
from .forex_symbols import configured_symbols, request_symbol
from .futures_symbols import SYMBOLS, market_symbol, symbol_scope
from .manual_close import router as manual_close_router
from .market import Candle, DemoAdapter, serialize
from .mexc import SOURCE, SYMBOL, TIMEFRAME, MarketDataError, MexcFuturesAdapter
from .notifications import notifications_loop
from .paper import router as paper_router
from .portfolio_analytics import router as portfolio_analytics_router
from .research_candles import aggregate as aggregate_m15
from .risk_halt import router as risk_halt_router
from .runtime_controls import router as controls_router
from .settings import validate_mode
from .status_api import router as status_api_router
from .telegram_commands import telegram_commands_loop
from .unified_orders import router as unified_orders_router

_backfill_lock = threading.Lock()
_exness_backfill_lock = threading.Lock()


@asynccontextmanager
async def lifespan(app):
    validate_mode()
    quotes.start()
    alert_task = asyncio.create_task(watchdog())
    notification_task = asyncio.create_task(notifications_loop())
    telegram_task = asyncio.create_task(telegram_commands_loop())
    try:
        yield
    finally:
        alert_task.cancel()
        notification_task.cancel()
        telegram_task.cancel()
        with suppress(asyncio.CancelledError):
            await alert_task
        with suppress(asyncio.CancelledError):
            await notification_task
        with suppress(asyncio.CancelledError):
            await telegram_task
        await quotes.stop()


app = FastAPI(title="Signal Desk API", version="0.2.0", lifespan=lifespan)
app.include_router(brain_router)
app.include_router(risk_halt_router)
app.include_router(controls_router)
app.include_router(paper_router)
app.include_router(execution_router)
app.include_router(quotes_router)
app.include_router(status_api_router)
app.include_router(unified_orders_router)
app.include_router(manual_close_router)
app.include_router(portfolio_analytics_router)


def authenticated(request):
    password = os.getenv("APP_PASSWORD", "")
    if not password:
        return True
    token = request.cookies.get(COOKIE, "")
    if len(token) > 128:
        return False
    try:
        expires, nonce, signature = token.split(".")
        payload = f"{expires}.{nonce}"
        expected = hmac.new(password.encode(), payload.encode(), hashlib.sha256).hexdigest()
        return int(time.time()) < int(expires) and hmac.compare_digest(
            signature.encode(), expected.encode()
        )
    except ValueError:
        return False


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=1, max_length=256)


@app.get("/api/auth/status")
def auth_status(request: Request):
    return {"required": bool(os.getenv("APP_PASSWORD")), "authenticated": authenticated(request)}


@app.post("/api/auth/login")
async def auth_login(payload: Login, request: Request):
    expected = os.getenv("APP_PASSWORD", "")
    if not expected or not hmac.compare_digest(payload.password.encode(), expected.encode()):
        await asyncio.sleep(1)
        return JSONResponse(status_code=401, content={"detail": "Sai mật khẩu"})
    response = JSONResponse({"ok": True})
    response.set_cookie(
        COOKIE,
        auth_token(),
        httponly=True,
        samesite="strict",
        max_age=AUTH_TTL,
        secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https",
    )
    return response


@app.post("/api/auth/logout")
def auth_logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE)
    return response


@app.middleware("http")
async def futures_symbol_scope(request, call_next):
    path = request.url.path
    explicit = request.headers.get("X-Futures-Symbol")
    cross_venue = (
        path.startswith("/api/workspaces/exness_forex")
        or path.startswith("/api/brain")
        or path.startswith("/api/orders/unified")
        or path.startswith("/api/portfolio")
        or path.startswith("/api/analytics")
        or path.startswith("/api/risk")
        or path.startswith("/api/controls")
        or path.startswith("/api/system")
        or path.startswith("/api/data")
    )
    if cross_venue and not explicit:
        return await call_next(request)
    symbol = (
        explicit
        or (request.query_params.get("symbol") if not cross_venue else None)
        or SYMBOLS[0]
    )
    if symbol not in SYMBOLS:
        return JSONResponse(status_code=422, content={"detail": "Unsupported Futures symbol"})
    with symbol_scope(symbol):
        return await call_next(request)


@app.get("/api/workspaces/mexc_futures/symbols")
def futures_symbols():
    return {"symbols": list(SYMBOLS)}


@app.middleware("http")
async def legacy_workspace_guard(request, call_next):
    if request.url.path.startswith("/api/") and not request.url.path.startswith(
        ("/api/workspaces", "/api/health")
    ):
        scopes = request.query_params.getlist("workspace_id")
        if request.headers.get("X-Workspace-ID"):
            scopes.append(request.headers["X-Workspace-ID"])
        if any(scope != SOURCE for scope in scopes):
            return JSONResponse(
                status_code=409,
                content={"detail": "Legacy endpoints belong to MEXC; use workspace-scoped endpoints"},
            )
    return await call_next(request)


@app.middleware("http")
async def password_gate(request, call_next):
    path = request.url.path
    if path not in ("/api/health", "/api/auth/status", "/api/auth/login", "/api/auth/logout") and not authenticated(
        request
    ):
        return JSONResponse(status_code=401, content={"detail": "Cần đăng nhập"})
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


class Control(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


def workspace_values(workspace):
    return {
        "id": workspace.id,
        "name": workspace.name,
        "venue": workspace.venue,
        "symbol": workspace.symbol,
        "symbols": list(configured_symbols()) if workspace.id == "exness_forex" else [workspace.symbol],
        "execution_enabled": workspace.id == "exness_forex" and demo_execution_enabled(),
    }


@app.get("/api/workspaces")
def workspaces():
    with Session() as session:
        rows = session.scalars(select(Workspace).where(Workspace.id != "exness_forex_live").order_by(Workspace.id)).all()
        return {"workspaces": [workspace_values(row) for row in rows]}


BACKFILL_BARS = 1000


def backfill_older_candles(before, limit):
    """Download older closed M15 candles without advancing any trading cursor."""
    if not _backfill_lock.acquire(blocking=False):
        raise HTTPException(409, "Market download already running; retry when finished")
    adapter = None
    try:
        where = (
            MarketCandle.source == SOURCE,
            MarketCandle.symbol == market_symbol(),
            MarketCandle.timeframe == TIMEFRAME,
        )
        with Session() as session:
            oldest = session.scalar(select(func.min(MarketCandle.time)).where(*where))
            older = (
                session.scalar(
                    select(func.count()).where(*where, *([MarketCandle.time < before] if before else []))
                )
                if oldest
                else 0
            )
        if oldest is None or older > limit:
            return
        adapter = MexcFuturesAdapter()
        now = adapter.server_time()
        end = min((before + 899) // 900 * 900, oldest, now // 900 * 900)
        start = max(0, end - max(BACKFILL_BARS, limit + 1) * 900)
        if end <= start:
            return
        candles = adapter.history(start, end, now, chart_suffix=True)
        with Session.begin() as session:
            save_candles(session, candles)
    except MarketDataError as exc:
        raise HTTPException(502, str(exc)) from exc
    finally:
        if adapter:
            adapter.close()
        _backfill_lock.release()


def backfill_older_exness_candles(symbol: str, timeframe: str, before: int, limit: int, *, mode=None):
    """Download one older closed bid/ask Exness page on scroll when stored history is exhausted."""
    if timeframe not in ("15m", "1h", "4h") or not data_enabled():
        return
    if not _exness_backfill_lock.acquire(blocking=False):
        return
    api = None
    try:
        from sqlalchemy.dialects.postgresql import insert as postgres_insert
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        from .exness_feed import FRAMES, connect_exness, normalize_rows, require_matching_workspace

        mode = mode or active_mode()
        workspace_id = workspace_for_mode(mode)

        where = (
            WorkspaceCandle.workspace_id == workspace_id,
            WorkspaceCandle.symbol == symbol,
            WorkspaceCandle.timeframe == timeframe,
            WorkspaceCandle.price_type == "bid",
        )
        with Session() as session:
            oldest = session.scalar(select(func.min(WorkspaceCandle.time)).where(*where))
            older = (
                session.scalar(select(func.count()).where(*where, WorkspaceCandle.time < before))
                if oldest is not None
                else 0
            )
        if oldest is None or older > limit:
            return

        code, step = FRAMES[timeframe]
        api = connect_exness(mode)
        require_matching_workspace(api, workspace_id)
        chunk = min(getattr(api, "candle_limit", 500), max(500, min(limit + 1, 1000)))
        end = min(((before + step - 1) // step) * step, oldest)
        start = max(0, end - chunk * step)
        if end <= start:
            return
        raw = api.candles(symbol, code, start, end)
        if active_mode() != mode:
            return
        entries = normalize_rows(raw, timeframe, start, end, symbol, workspace_id=workspace_id)
        if not entries:
            return
        with Session.begin() as session:
            insert = sqlite_insert if session.bind.dialect.name == "sqlite" else postgres_insert
            for offset in range(0, len(entries), 500):
                statement = insert(WorkspaceCandle).values(entries[offset : offset + 500])
                session.execute(
                    statement.on_conflict_do_update(
                        index_elements=["workspace_id", "symbol", "timeframe", "price_type", "time"],
                        set_={
                            field: getattr(statement.excluded, field)
                            for field in ("open", "high", "low", "close", "tick_volume")
                        },
                    )
                )
    except Exception as exc:
        logging.warning("On-demand Exness older backfill skipped (%s %s): %s", symbol, timeframe, exc)
    finally:
        if api is not None:
            try:
                api.client.close()
            except Exception:
                pass
        _exness_backfill_lock.release()


@app.get("/api/workspaces/{workspace_id}/candles")
def workspace_candles(
    workspace_id: str,
    timeframe: Literal["1m", "15m", "1h", "4h"] = "15m",
    price_type: Literal["last", "bid", "ask"] | None = None,
    limit: int = Query(1000, ge=1, le=5000),
    before: int | None = Query(None, ge=1),
    symbol: str | None = Query(None),
):
    if workspace_id == LIVE_WORKSPACE:
        raise HTTPException(404, "Unknown workspace")
    mode = active_mode() if workspace_id == "exness_forex" else None
    data_workspace = workspace_for_mode(mode) if mode else workspace_id
    with Session() as session:
        workspace = session.get(Workspace, workspace_id)
        if workspace is None:
            raise HTTPException(404, "Unknown workspace")
        mexc = workspace.venue == SOURCE
        if mexc and price_type not in (None, "last"):
            raise HTTPException(422, "MEXC candle history uses last price, not bid/ask")
    if mexc and timeframe in ("15m", "1h", "4h") and before is not None:
        m15_mult = 4 if timeframe == "1h" else 16 if timeframe == "4h" else 1
        try:
            backfill_older_candles(before, min(9000, limit * m15_mult))
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
    if not mexc and timeframe in ("15m", "1h", "4h") and before is not None and data_enabled():
        target_sym = request_symbol(symbol) if symbol else "XAUUSD"
        backfill_older_exness_candles(target_sym, timeframe, before, limit, mode=mode)
    with Session() as session:
        workspace = session.get(Workspace, workspace_id)
        price_type = price_type or ("last" if workspace.venue == SOURCE else "bid")
        if workspace.venue == SOURCE:
            if price_type != "last":
                raise HTTPException(422, "MEXC candle history uses last price, not bid/ask")
            query = select(MarketCandle).where(MarketCandle.source == SOURCE)
            model = MarketCandle
        else:
            if price_type == "last":
                raise HTTPException(422, "Exness requires explicit bid or ask candles")
            query = select(WorkspaceCandle).where(
                WorkspaceCandle.workspace_id == data_workspace,
                WorkspaceCandle.price_type == price_type,
            )
            model = WorkspaceCandle
        if before is not None:
            query = query.where(model.time < before)
        rows = session.scalars(
            query.where(
                model.symbol
                == (
                    market_symbol()
                    if workspace.venue == SOURCE
                    else (request_symbol(symbol) if symbol else workspace.symbol)
                ),
                model.timeframe == timeframe,
            )
            .order_by(model.time.desc())
            .limit(limit + 1)
        ).all()
        if mexc and timeframe in ("1h", "4h") and not rows:
            step = 3600 if timeframe == "1h" else 14400
            m15_query = select(MarketCandle).where(
                MarketCandle.source == SOURCE,
                MarketCandle.symbol == market_symbol(),
                MarketCandle.timeframe == TIMEFRAME,
            )
            if before is not None:
                m15_query = m15_query.where(MarketCandle.time < before)
            need_m15 = (limit + 12) * (step // 900)
            m15_rows = session.scalars(m15_query.order_by(MarketCandle.time.desc()).limit(need_m15)).all()
            m15_candles = [Candle(r.time, r.open, r.high, r.low, r.close, r.volume) for r in reversed(m15_rows)]
            until_arg = (before - 900) if before is not None else (int(time.time()) // 900 * 900 - 900)
            agg = aggregate_m15(m15_candles, step, until=until_arg)
            sliced = agg[-limit:]
            oldest_ts = (
                sliced[0].time
                if sliced
                else (m15_rows[-1].time if m15_rows else before)
            )
            has_more = (
                len(agg) > limit
                or len(m15_rows) >= need_m15
                or (oldest_ts is not None and oldest_ts > 0)
            )
            next_before = oldest_ts if has_more else None
            return {
                "workspace": workspace_values(workspace),
                "timeframe": timeframe,
                "has_more": has_more,
                "backfill_available": True,
                "next_before": next_before,
                "price_type": price_type,
                "candles": [
                    {field: getattr(c, field) for field in ("time", "open", "high", "low", "close", "volume")}
                    for c in sliced
                ],
            }
        has_more = len(rows) > limit
        rows = rows[:limit]
        exness_backfill = not mexc and timeframe in ("15m", "1h", "4h") and data_enabled()
        backfill_available = bool(mexc or exness_backfill)
        if backfill_available and ((rows and rows[-1].time > 0) or (before is not None and before > 0)):
            has_more = True
        next_before = (rows[-1].time if rows else before) if has_more else None
        return {
            "workspace": {
                **workspace_values(workspace),
                **({"symbol": symbol or workspace.symbol} if not mexc else {}),
            },
            "account_mode": mode,
            "timeframe": timeframe,
            "has_more": has_more,
            "backfill_available": backfill_available,
            "next_before": next_before,
            "price_type": price_type,
            "candles": [
                {
                    field: getattr(row, field)
                    for field in (
                        ("time", "open", "high", "low", "close", "volume")
                        if workspace.venue == SOURCE
                        else ("time", "open", "high", "low", "close", "tick_volume")
                    )
                }
                for row in reversed(rows)
            ],
        }


_dashboard_cache = {}
_dashboard_lock = threading.Lock()


@app.get("/api/workspaces/{workspace_id}/dashboard")
def workspace_dashboard(workspace_id: str, symbol: str = "XAUUSD"):
    """Forex: tính một lần mỗi 5s cho mọi client của cặp."""
    if workspace_id == LIVE_WORKSPACE:
        raise HTTPException(404, "Unknown workspace")
    if workspace_id != "exness_forex":
        return _workspace_dashboard(workspace_id, symbol)
    request_symbol(symbol)
    mode = active_mode()
    cache_key = (mode, symbol)
    with _dashboard_lock:
        hit = _dashboard_cache.get(cache_key)
        if hit and time.monotonic() - hit[0] < 5:
            return hit[1]
        value = _workspace_dashboard(workspace_id, symbol, mode=mode)
        _dashboard_cache[cache_key] = (time.monotonic(), value)
        return value


def _workspace_dashboard(workspace_id: str, symbol: str = "XAUUSD", *, mode=None):
    if workspace_id == "exness_forex":
        request_symbol(symbol)
    with Session() as session:
        workspace = session.get(Workspace, workspace_id)
        if workspace is None:
            raise HTTPException(404, "Unknown workspace")
        identity = workspace_values(workspace)
        if workspace_id == "exness_forex":
            identity = {**identity, "symbol": symbol}
    if workspace_id == SOURCE:
        return {"workspace": identity, **dashboard()}
    mode = mode or active_mode()
    data_workspace = workspace_for_mode(mode)
    account = active_account_id(mode)
    now = int(time.time())
    with Session() as session:
        instrument = spec_summary(session, now, symbol=symbol, workspace_id=data_workspace)
        session_status = market_session(instrument, now, symbol, account or None)
        try:
            if instrument["status"] == "stale":
                raise ValueError("stale_specs")
            instrument = {
                **instrument,
                "profile": cost_context(
                    instrument["profile"],
                    int(time.time()),
                    session,
                    account=account or "unconfigured",
                    symbol=symbol,
                    workspace_id=data_workspace,
                ),
            }
        except ValueError:
            instrument = {**instrument, "profile": None}
    frames = feed_summary(symbol=symbol, workspace_id=data_workspace)
    m15 = next((item for item in frames if item["timeframe"] == "15m"), None)
    bars = m15["bars_per_side"] if m15 else 0
    last_sync = m15["last_sync"] if m15 else None
    worker_online = bool(m15 and m15["worker_online"])
    pending = any(
        item["remaining_intervals"] is None or item["remaining_intervals"] > 0
        for item in frames
        if item["timeframe"] != "1m"
    )
    status = ("backfill" if pending else "synced") if bars else "waiting"
    if any(item["error"] for item in frames):
        status = "error"
    return {
        "workspace": identity,
        "account_mode": mode,
        "instrument": instrument,
        "market_session": session_status,
        "mode": "demo_execution" if demo_execution_enabled() else "demo_read_only",
        "market": {
            "status": status,
            "message": f"Đã lưu {bars:,} nến M15 mỗi phía bid/ask {symbol}" if bars else f"Chưa có nến {symbol} trong kho",
            "bars": bars,
            "last_sync": last_sync,
            "worker_online": worker_online,
        },
        "execution_enabled": demo_execution_enabled(),
        "frames": frames,
    }


def _mexc_day_m15_bars(symbol: str, day_start: int) -> list[tuple[int, float, float, float, float]]:
    variants = tuple({symbol, symbol.replace("_", "/") + ":USDT"})
    with Session() as session:
        rows = session.scalars(
            select(MarketCandle)
            .where(
                MarketCandle.source == SOURCE,
                MarketCandle.symbol.in_(variants),
                MarketCandle.timeframe == TIMEFRAME,
                MarketCandle.time >= day_start,
            )
            .order_by(MarketCandle.time.asc())
        ).all()
    by_time: dict[int, tuple[int, float, float, float, float]] = {}
    for r in rows:
        by_time[int(r.time)] = (int(r.time), float(r.open), float(r.high), float(r.low), float(r.close))
    return [by_time[t] for t in sorted(by_time)]


def _finite_float(val) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError, OverflowError):
        return None


def mexc_quote_snapshot(
    symbol: str,
    *,
    cached_day: tuple[int, int, list] | None = None,
    now: float | None = None,
) -> tuple[dict, tuple[int, int, list]]:
    if symbol not in SYMBOLS:
        raise HTTPException(422, "Unsupported futures symbol")
    now_ts = time.time() if now is None else float(now)
    with Session() as session:
        wallet = session.get(PaperWallet, SYMBOLS.index(symbol) + 1)
        raw_quote = (wallet.quote if wallet and isinstance(wallet.quote, dict) else None) or {}
        q = dict(raw_quote)

    last = _finite_float(q.get("lastPrice"))
    bid = _finite_float(q.get("bid1"))
    ask = _finite_float(q.get("ask1"))
    fair = _finite_float(q.get("fairPrice"))
    funding_rate = _finite_float(q.get("fundingRate"))
    q_time = _finite_float(q.get("time"))
    bar_15m = q.get("bar") if isinstance(q.get("bar"), dict) else None

    ref_ts = int(q_time) if q_time is not None else int(now_ts)
    day_start = (ref_ts // 86400) * 86400
    bucket_15m = (ref_ts // 900) * 900

    if cached_day is not None and cached_day[0] == day_start and cached_day[1] == bucket_15m:
        m15_rows = cached_day[2]
    else:
        m15_rows = _mexc_day_m15_bars(symbol, day_start)
    next_cache = (day_start, bucket_15m, m15_rows)

    live_bar_tuple: tuple[int, float, float, float, float] | None = None
    if bar_15m is not None:
        bt = _finite_float(bar_15m.get("time"))
        bo = _finite_float(bar_15m.get("open"))
        bh = _finite_float(bar_15m.get("high"))
        bl = _finite_float(bar_15m.get("low"))
        bc = _finite_float(bar_15m.get("close"))
        if bt is not None and bo is not None and bh is not None and bl is not None and bc is not None:
            live_bar_tuple = (int(bt), bo, bh, bl, bc)
    elif last is not None and q_time is not None:
        live_bar_tuple = (bucket_15m, last, last, last, last)

    forming_candles: dict[str, dict] = {}
    for frame_name, step_sec in (("15m", 900), ("1h", 3600), ("4h", 14400), ("1d", 86400)):
        b_start = (ref_ts // step_sec) * step_sec
        b_end = b_start + step_sec
        bars = [row for row in m15_rows if b_start <= row[0] < b_end]
        if live_bar_tuple is not None and b_start <= live_bar_tuple[0] < b_end:
            bars = [row for row in bars if row[0] != live_bar_tuple[0]]
            bars.append(live_bar_tuple)
            bars.sort(key=lambda r: r[0])
        if bars:
            forming_candles[frame_name] = {
                "time": b_start,
                "open": bars[0][1],
                "high": max(r[2] for r in bars),
                "low": min(r[3] for r in bars),
                "close": bars[-1][4],
            }

    age = max(0.0, now_ts - q_time) if q_time is not None else None
    status = "waiting" if (last is None or age is None) else ("live" if age <= 20 else "stale")
    payload = {
        "status": status,
        "symbol": symbol,
        "source": q.get("source") or "mexc_paper",
        "age_seconds": round(age, 2) if age is not None else None,
        "quote": (
            {
                "price": last,
                "bid": bid if bid is not None else last,
                "ask": ask if ask is not None else last,
                "fair": fair,
                "funding_rate": funding_rate,
                "time": q_time,
            }
            if last is not None and q_time is not None
            else None
        ),
        "candles": forming_candles,
    }
    return payload, next_cache


@app.get("/api/workspaces/mexc_futures/quotes/stream")
async def mexc_quote_events(symbol: str = "BTC_USDT", once: bool = False):
    if symbol not in SYMBOLS:
        raise HTTPException(422, "Unsupported futures symbol")

    async def events():
        cache = None
        last_key = None
        idle_ticks = 0
        while True:
            snap, cache = await asyncio.to_thread(mexc_quote_snapshot, symbol, cached_day=cache)
            q = snap.get("quote") or {}
            emit_key = (snap["status"], q.get("time"), q.get("price"))
            if emit_key != last_key:
                last_key = emit_key
                idle_ticks = 0
                yield "data: " + json.dumps(snap) + "\n\n"
                if once:
                    return
            else:
                idle_ticks += 1
                if idle_ticks >= 10:
                    idle_ticks = 0
                    yield ": heartbeat\n\n"
            await asyncio.sleep(1.0)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@app.get("/api/workspaces/exness_forex/markets")
def forex_markets():
    now = int(time.time())
    mode = active_mode()
    account = active_account_id(mode)
    data_workspace = workspace_for_mode(mode)
    with Session() as session:
        state = session.get(ExnessExecutionState, account)
        meta = state.snapshot if state else {}
        broker = meta.get("broker", {})
        positions = broker.get("positions", [])
        open_runner = session.scalars(
            select(RunnerPosition).where(RunnerPosition.account == account, RunnerPosition.status == "open")
        ).all()
        markets = []
        for symbol in configured_symbols():
            specs = spec_summary(session, now, symbol, workspace_id=data_workspace)
            frames = feed_summary(symbol, workspace_id=data_workspace)
            stream = quotes.snapshot(symbol) if account and quotes.active_account == account else {}
            if quotes.active_account != account:
                stream = {}
            last = session.scalar(
                select(WorkspaceCandle)
                .where(
                    WorkspaceCandle.workspace_id == data_workspace,
                    WorkspaceCandle.symbol == symbol,
                    WorkspaceCandle.timeframe == "15m",
                    WorkspaceCandle.price_type == "bid",
                    WorkspaceCandle.time + 900 <= now,
                )
                .order_by(WorkspaceCandle.time.desc())
                .limit(1)
            )
            profile = specs.get("profile")
            reason = None
            try:
                if not profile or specs["status"] == "stale":
                    raise ValueError("specs_unavailable_or_stale")
                verified = cost_context(profile, now, session, account=account, symbol=symbol, workspace_id=data_workspace)
                if verified.get("commission_per_unit") is None:
                    raise ValueError("commission_unverified")
            except ValueError as exc:
                reason = str(exc)
            count = sum(position.get("instrument") == symbol for position in positions)
            sym_runner = [r for r in open_runner if r.symbol == symbol]
            if len(sym_runner) >= max_positions_per_symbol():
                reason = "symbol_position_limit"
            if len(open_runner) >= max_positions():
                reason = "account_position_limit"
            tick = stream.get("quote")
            stamp = tick["time"] if tick else last.time + 900 if last else None
            markets.append(
                {
                    "symbol": symbol,
                    "feed": frames,
                    "specs": specs["status"],
                    "market_session": market_session(specs, now, symbol, account or None),
                    "price": tick["bid"] if tick else last.close if last else None,
                    "price_at": stamp,
                    "price_source": "tick" if tick else "closed_m15",
                    "age_seconds": max(0, now - stamp) if stamp is not None else None,
                    "positions": count,
                    "setup_positions": len(sym_runner),
                    "blocked_reason": reason,
                }
            )
    return {
        "at": now,
        "markets": markets,
        "account_positions": len(positions),
        "account_setups": len(open_runner),
        "max_positions": max_positions(),
        "max_positions_per_symbol": max_positions_per_symbol(),
    }


@app.get("/api/health")
def health():
    try:
        with Session() as session:
            session.execute(text("SELECT 1"))
            if session.get(BotState, 1) is None:
                raise RuntimeError("Run migrations")
            source = session.get(MarketState, 1).source
    except Exception as exc:
        raise HTTPException(503, "Database is not ready; run migrations") from exc
    return {"status": "ok", "mode": "paper", "data_source": source}


@app.get("/api/dashboard")
def dashboard():
    with Session() as session:
        state = session.get(BotState, 1)
        if state is None:
            raise HTTPException(503, "Run migrations")
        market = session.get(MarketState, 1)
        source = market.source
        real_market = source == SOURCE
        candles = (
            load_candles(session, limit=120) if real_market else DemoAdapter().candles(end=state.last_bar)
        )
        beat = state.heartbeat
        if beat and beat.tzinfo is None:
            beat = beat.replace(tzinfo=timezone.utc)
        online = beat is not None and (datetime.now(timezone.utc) - beat).total_seconds() < 30
        events = session.scalars(select(Event).order_by(Event.id.desc()).limit(12)).all()
        return {
            "mode": "paper",
            "data_source": source,
            "symbol": SYMBOL if real_market else "BTC/USDT",
            "timeframe": TIMEFRAME,
            "market": {
                "last_sync": market.last_sync,
                "last_closed_time": candles[-1].time if candles else None,
                "error": market.error,
                "retry_at": market.retry_at,
                "stale": real_market
                and (
                    not market.last_sync
                    or not candles
                    or (datetime.now(timezone.utc).timestamp() - candles[-1].time > 1800)
                    or (
                        datetime.now(timezone.utc) - market.last_sync.replace(tzinfo=timezone.utc)
                    ).total_seconds()
                    > 60
                ),
            },
            "bot": {
                "enabled": state.enabled,
                "online": online,
                "heartbeat": beat,
                "last_bar": state.last_bar,
            },
            "candles": serialize(candles),
            "signal_count": 0,
            "signals": [],
            "events": [
                {"id": e.id, "time": e.created_at, "kind": e.kind, "message": e.message} for e in events
            ],
        }


@app.post("/api/bot/control")
def control(payload: Control):
    with Session.begin() as session:
        # Serialize commands with the worker's signal transaction.
        state = session.scalar(select(BotState).where(BotState.id == 1).with_for_update())
        if state is None:
            raise HTTPException(503, "Run migrations")
        if state.enabled != payload.enabled:
            state.enabled = payload.enabled
            session.add(
                Event(
                    kind="control",
                    message="Bật theo dõi tín hiệu; không gửi lệnh"
                    if payload.enabled
                    else "Đã dừng tạo tín hiệu mới",
                )
            )
    return {"enabled": payload.enabled, "mode": "paper"}
