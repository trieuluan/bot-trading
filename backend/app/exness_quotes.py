"""One read-only upstream per API process; ticks monitor local paper exits only."""

import asyncio
import json
import logging
import math
import time
from collections import deque
from datetime import datetime

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from .exness import ExnessError, ExnessReadOnly, signed_headers
from .exness_mode import active_account_id, active_mode, data_enabled, verify_live_account
from .forex_symbols import SYMBOLS, configured_symbols, request_symbol

TICKS_PATH = "/v1/server-events/accounts/{account_id}/ws/ticks"
CHART_FRAMES = {"15m": 900, "1h": 3600, "4h": 14400}
router = APIRouter()

def selected_account():
    mode = active_mode()
    return active_account_id(mode), mode


def stream_config(api):
    api.use_access_point()
    if getattr(api, "_mode", None) == "real":
        verify_live_account(api)
    limits = api.limits()["limits"]["websocket"]
    global_limits = limits["global_account_limits"]
    endpoint = next(item for item in limits["endpoints"] if item["path"] == TICKS_PATH)
    if global_limits["max_active_connections"] < 1:
        raise ValueError("No WebSocket capacity")
    rates = [
        global_limits["connection_rate"],
        endpoint["connection_rate"],
        global_limits["inbound_message_rate"],
        endpoint["inbound_message_rate"],
        endpoint["subscription_operation_rate"]["ticks"],
    ]
    intervals = []
    for rate in rates:
        limit, window = rate["limit"], rate["window_seconds"]
        if isinstance(limit, bool) or limit < 1 or not math.isfinite(window) or window <= 0:
            raise ValueError("Invalid WebSocket limits")
        intervals.append(window / limit)
    subscription = json.dumps(
        {"id": "chart-xauusd", "subscribe": {"event": "ticks", "instruments": list(configured_symbols())}}
    )
    if len(subscription.encode()) > global_limits["max_inbound_message_bytes"]:
        raise ValueError("Subscription exceeds WebSocket limits")
    return max(5, *intervals), subscription


def parse_quote(message, now):
    if not isinstance(message, dict) or message.get("instrument") not in SYMBOLS:
        return None
    try:
        if isinstance(message["bid"], bool) or isinstance(message["ask"], bool):
            return None
        bid, ask = float(message["bid"]), float(message["ask"])
        stamp = datetime.fromisoformat(message["timestamp"].replace("Z", "+00:00"))
        if (
            stamp.tzinfo is None
            or stamp.timestamp() > now + 5
            or not all(math.isfinite(value) and value > 0 for value in (bid, ask))
            or ask < bid
        ):
            return None
        return {"bid": bid, "ask": ask, "time": stamp.timestamp(), "received_at": now}
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return None


class QuoteStream:
    def __init__(self):
        self.status = "disabled"
        self.quote = None
        self.markets = {}
        self.task = None
        self.candles = {frame: deque(maxlen=32) for frame in CHART_FRAMES}
        self.gap_sequence = 0
        self.recovery_task = None
        self.recovery_api = None
        self.recovery_after = 0
        self.recovery_attempts = {}
        self.active_account = None
        self._active_mode = None
        self._ws = None
        self._loop = None
        self._wakeup = None
        self._mode_switch_requested = False
        self._account_generation = 0
        self._monitor_task = None
        self._selected_account = None
        self._selected_mode = None
        self._selection_task = None
        self._selection_at = 0.0

    def notify_mode_changed(self):
        """Interrupt active WebSocket stream so quotes reconnect to the newly selected Demo/Live account."""
        self.apply_selection(*selected_account())

    def apply_selection(self, target_acc, mode):
        self._selected_account, self._selected_mode = target_acc, mode
        if self.active_account and self.active_account == target_acc and self._active_mode == mode:
            return
        self._account_generation += 1
        self.active_account = None
        self._active_mode = None
        if not data_enabled():
            return
        self._mode_switch_requested = True
        loop, ws, wakeup = self._loop, self._ws, self._wakeup
        if loop is not None and not loop.is_closed():
            if ws is not None:
                loop.call_soon_threadsafe(lambda s=ws: asyncio.create_task(s.close()))
            if wakeup is not None:
                loop.call_soon_threadsafe(wakeup.set)

    async def monitor_selection(self):
        while True:
            try:
                await self.refresh_selection()
            except Exception:
                logging.warning("Exness quote account selection unavailable")
            await asyncio.sleep(1)

    async def refresh_selection(self):
        if self._selected_mode is not None and time.monotonic() - self._selection_at < 1:
            return self._selected_account, self._selected_mode
        if self._selection_task is None:
            generation = self._account_generation
            async def refresh():
                try:
                    account, mode = await asyncio.to_thread(selected_account)
                    if generation == self._account_generation:
                        if self.active_account:
                            self.apply_selection(account, mode)
                        else:
                            self._selected_account, self._selected_mode = account, mode
                        self._selection_at = time.monotonic()
                finally:
                    self._selection_task = None
            self._selection_task = asyncio.create_task(refresh())
        await asyncio.shield(self._selection_task)
        return self._selected_account, self._selected_mode

    def accept_quote(self, quote, symbol="XAUUSD"):
        if symbol != "XAUUSD":
            market = self.markets.setdefault(symbol, QuoteStream())
            market.accept_quote(quote)
            return
        previous = self.quote
        if previous and quote["time"] < previous["time"]:
            return
        gap = previous is None or quote["time"] - previous["time"] > 15
        if gap:
            self.gap_sequence += 1
        for frame, seconds in CHART_FRAMES.items():
            stamp = int(quote["time"] // seconds) * seconds
            rows = self.candles[frame]
            if not rows or rows[-1]["time"] != stamp:
                rows.append(
                    {
                        "time": stamp,
                        "partial": gap,
                        **{
                            side: {name: quote[side] for name in ("open", "high", "low", "close")}
                            for side in ("bid", "ask")
                        },
                    }
                )
            else:
                rows[-1]["partial"] |= gap
                for side in ("bid", "ask"):
                    bar = rows[-1][side]
                    bar["high"] = max(bar["high"], quote[side])
                    bar["low"] = min(bar["low"], quote[side])
                    bar["close"] = quote[side]
        self.quote = quote

    def schedule_recovery(self, symbol, frame):
        market = self if symbol == "XAUUSD" else self.markets.get(symbol)
        now = time.monotonic()
        if (self.status != "connected" or market is None or not market.quote
                or time.time() - market.quote["time"] > 15 or now < self.recovery_after
                or self.recovery_task is not None and not self.recovery_task.done()):
            return
        rows = market.candles[frame]
        if not rows or not rows[-1]["partial"]:
            return
        bar = rows[-1]
        previous_bar, attempts, retry_at = self.recovery_attempts.get((symbol, frame), (None, 0, 0))
        if now < retry_at or previous_bar is bar and attempts >= 3:
            return
        attempts = attempts + 1 if previous_bar is bar else 1
        self.recovery_attempts[symbol, frame] = (bar, attempts, now + 60)
        # ponytail: at most 6 chart repairs/minute/process, 3 attempts/bar; REST history remains authoritative.
        self.recovery_after = now + 10
        self.recovery_task = asyncio.create_task(self.recover_candle(symbol, frame, market, bar, market.gap_sequence))

    def fetch_recovery(self, symbol, frame, stamp):
        from .exness_feed import FRAMES, connect_exness, normalize_rows

        if self.recovery_api is None:
            self.recovery_api = connect_exness()
        account = self.active_account
        mode = self._active_mode
        generation = self._account_generation
        if not account or mode not in ("demo", "real") or getattr(self.recovery_api, "_mode", None) != mode or active_mode() != mode or self.recovery_api.account_id != account or active_account_id() != account:
            raise ExnessError("Chart recovery account mismatch")
        code, seconds = FRAMES[frame]
        raw = self.recovery_api.candles(symbol, code, stamp, stamp + seconds, include_open=True)
        if self._account_generation != generation or self._active_mode != mode or active_mode() != mode or self.active_account != account or active_account_id() != account:
            raise ExnessError("Chart recovery account changed")
        if not raw or len(raw) > 1:
            raise ExnessError("Chart recovery expected one candle")
        return normalize_rows(raw, frame, stamp, stamp + seconds, symbol)

    async def recover_candle(self, symbol, frame, market, bar, gap_sequence):
        requested_at = time.time()
        generation = self._account_generation
        try:
            recovered = await asyncio.to_thread(self.fetch_recovery, symbol, frame, bar["time"])
            current = self if symbol == "XAUUSD" else self.markets.get(symbol)
            if (self._account_generation != generation or self.status != "connected" or current is not market or market.gap_sequence != gap_sequence
                    or not any(row is bar for row in market.candles[frame])):
                return
            closed = bar["time"] + CHART_FRAMES[frame] <= requested_at
            for row in recovered:
                side = row["price_type"]
                live = bar[side]
                live["open"] = row["open"]
                live["high"] = max(live["high"], row["high"])
                live["low"] = min(live["low"], row["low"])
                if closed:
                    live["close"] = row["close"]
            bar["partial"] = False
            logging.info("Chart candle recovered: symbol=%s frame=%s time=%s", symbol, frame, bar["time"])
            publish_chart(symbol)
        except Exception as exc:
            self.recovery_after = max(self.recovery_after, time.monotonic() + max(60, getattr(exc, "retry_after", 60)))
            logging.warning("Chart recovery deferred: symbol=%s frame=%s time=%s cause=%s",
                            symbol, frame, bar["time"], type(exc).__name__)

    def snapshot(self, symbol="XAUUSD"):
        if symbol != "XAUUSD":
            market = self.markets.get(symbol)
            if market is None:
                return {"symbol": symbol, "status": self.status if self.status != "connected" else "waiting", "quote": None, "age_seconds": None, "candles": {frame: [] for frame in CHART_FRAMES}}
            market.status = self.status
            return {**market.snapshot(), "symbol": symbol}
        age = None if self.quote is None else max(0, time.time() - self.quote["time"])
        status = self.status
        if status == "connected":
            status = "waiting" if age is None else "live" if age <= 15 else "stale"
        return {
            "status": status,
            "symbol": "XAUUSD",
            "quote": self.quote,
            "age_seconds": age,
            "candles": {frame: list(rows) for frame, rows in self.candles.items()},
        }

    def start(self):
        if data_enabled():
            self.status = "connecting"
            self._monitor_task = asyncio.create_task(self.monitor_selection())
            self.task = asyncio.create_task(self.run())

    async def _sleep_or_wakeup(self, seconds):
        if self._wakeup is None:
            await asyncio.sleep(seconds)
            return
        self._wakeup.clear()
        sleep_task = asyncio.create_task(asyncio.sleep(seconds))
        wake_task = asyncio.create_task(self._wakeup.wait())
        try:
            done, pending = await asyncio.wait(
                (sleep_task, wake_task), return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if sleep_task in done:
                sleep_task.result()
        except BaseException:
            for task in (sleep_task, wake_task):
                if not task.done():
                    task.cancel()
            raise

    async def stop(self):
        if self._monitor_task:
            self._monitor_task.cancel()
            await asyncio.gather(self._monitor_task, return_exceptions=True)
            self._monitor_task = None
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None
        self.status = "disabled"
        self.active_account = None
        self._ws = None
        if self.recovery_task:
            await self.recovery_task
            self.recovery_task = None
        if self.recovery_api:
            self.recovery_api.client.close()
            self.recovery_api = None

    async def run(self):
        self._loop = asyncio.get_running_loop()
        self._wakeup = asyncio.Event()
        while True:
            self._mode_switch_requested = False
            await self.run_once()
            if self._mode_switch_requested:
                continue
            if self.status not in ("unavailable", "rate_limited"):
                return
            await self._sleep_or_wakeup(60)

    async def run_once(self):
        api = None
        try:
            api = await asyncio.to_thread(ExnessReadOnly.from_env)
            if self._mode_switch_requested:
                return
            if self._selected_mode is not None and (
                self._selected_mode != getattr(api, "_mode", None) or self._selected_account != api.account_id
            ):
                self._mode_switch_requested = True
                return
            if self.active_account != api.account_id or self._active_mode != getattr(api, "_mode", None):
                self.active_account = None
                self.quote = None
                self.markets = {}
                self.candles = {frame: deque(maxlen=32) for frame in CHART_FRAMES}
            self.active_account = api.account_id
            self._active_mode = getattr(api, "_mode", None)
            setup_delay = 60
            while True:
                if self._mode_switch_requested:
                    return
                try:
                    minimum_delay, subscription = await asyncio.to_thread(stream_config, api)
                    break
                except ExnessError as exc:
                    if not exc.rate_limited:
                        raise
                    self.status = "rate_limited"
                    await self._sleep_or_wakeup(max(setup_delay, exc.retry_after))
                    setup_delay = min(setup_delay * 2, 300)
            delay = minimum_delay
            path = TICKS_PATH.format(account_id=api.account_id)
            while True:
                if self._mode_switch_requested:
                    return
                self.status = "connecting"
                opened, cause = time.time(), "closed"
                self.markets.clear()
                self.quote = None
                for rows in self.candles.values():
                    rows.clear()
                try:
                    async with connect(
                        api.base_url.replace("https://", "wss://", 1) + path,
                        additional_headers=signed_headers(api.api_key, api.key, path),
                        subprotocols=["exness-ws-protocol"],
                        compression=None,
                        proxy=None,
                        max_size=65536,
                        max_queue=16,
                        open_timeout=10,
                        ping_interval=20,
                        ping_timeout=20,
                    ) as socket:
                        self._ws = socket
                        await socket.send(subscription)
                        self.status = "connected"
                        async for raw in socket:
                            if self._mode_switch_requested:
                                cause = "mode_switch"
                                break
                            message = json.loads(raw)
                            if isinstance(message, dict) and message.get("error"):
                                error = message["error"]
                                code = error.get("code") if isinstance(error, dict) else error
                                if code == "REQUEST_RATE_LIMIT":
                                    raise ExnessError("Exness rate limit; waiting before retry", max(60, delay), rate_limited=True)
                                self.status = "rejected"
                                return
                            quote = parse_quote(message, time.time())
                            if quote:
                                symbol = message["instrument"]
                                previous = self.quote if symbol == "XAUUSD" else getattr(self.markets.get(symbol), "quote", None)
                                if previous and quote["time"] < previous["time"]:
                                    continue
                                self.accept_quote(quote, symbol)
                                publish_entry({"status": "live", "symbol": symbol, "quote": quote, "account": api.account_id})
                                delay = minimum_delay
                except InvalidStatus as exc:
                    cause = f"http_{exc.response.status_code}"
                    if exc.response.status_code < 500:
                        if exc.response.status_code == 429:
                            self.status = "rate_limited"
                            try:
                                retry_after = float(exc.response.headers.get("Retry-After", "60"))
                                if not math.isfinite(retry_after):
                                    raise ValueError
                            except (ValueError, TypeError):
                                retry_after = 60
                            delay = max(delay, 60, min(retry_after, 3600))
                        else:
                            self.status = "rejected"
                            return
                except ConnectionClosed as exc:
                    cause = f"ws_close_{exc.rcvd.code if exc.rcvd else 'none'}"
                    if not self._mode_switch_requested and exc.rcvd and exc.rcvd.code not in (1000, 1001, 1006, 1011, 1012, 1013):
                        self.status = "rejected"
                        return
                except (OSError, TimeoutError) as exc:
                    cause = type(exc).__name__
                except ExnessError as exc:
                    cause = "rate_limited" if exc.rate_limited else "exness_error"
                    if not exc.rate_limited:
                        raise
                    self.status = "rate_limited"
                    delay = max(delay, exc.retry_after)
                finally:
                    self._ws = None
                    logging.warning("Exness quote websocket ended: cause=%s uptime=%.1fs retry_in=%ss",
                                    cause, time.time() - opened, delay)
                    for symbol in tuple(entry_subscribers):
                        publish_entry({"status": "disconnected", "symbol": symbol, "account": api.account_id})
                        for symbol in tuple(chart_subscribers):
                            publish_chart(symbol)
                if self._mode_switch_requested:
                    return
                if self.status != "rate_limited":
                    self.status = "reconnecting"
                await self._sleep_or_wakeup(delay)
                delay = max(minimum_delay, min(delay * 2, 300))
        except ExnessError as exc:
            self.status = "rate_limited" if "rate limit" in str(exc) else "unavailable"
        except (ValueError, KeyError, TypeError, StopIteration, InvalidHandshake):
            self.status = "unavailable"
        finally:
            self._ws = None
            if self.recovery_api is not None:
                self.recovery_api.client.close()
                self.recovery_api = None
            if api:
                api.client.close()


quotes = QuoteStream()
entry_subscribers = {}
chart_subscribers = {}

def publish_entry(event):
    publish_chart(event["symbol"])
    for queue in tuple(entry_subscribers.get(event["symbol"], ())):
        if queue.full():
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait({"status": "overflow", "symbol": event["symbol"]})
        else:
            queue.put_nowait(event)

def publish_chart(symbol):
    for signal in tuple(chart_subscribers.get(symbol, ())):
        signal.set()


@router.get("/api/workspaces/exness_forex/quotes/stream")
async def quote_events(symbol: str = "XAUUSD", purpose: str = "chart", frame: str = "15m"):
    request_symbol(symbol)
    if frame not in CHART_FRAMES:
        raise HTTPException(422, "Unsupported chart timeframe")
    account, mode = await quotes.refresh_selection()
    generation = quotes._account_generation
    async def events():
        if purpose == "entry":
            queue = asyncio.Queue(maxsize=256)
            entry_subscribers.setdefault(symbol, set()).add(queue)
            try:
                # Entry stream chỉ nhận tick live hoặc heartbeat; không gửi snapshot cũ tránh quote_stale.
                yield "data: " + json.dumps({"status": "waiting", "symbol": symbol, "kind": "ready"}) + "\n\n"
                while True:
                    if not account or quotes._account_generation != generation or quotes._active_mode != mode or quotes.active_account != account:
                        yield "data: " + json.dumps({"status": "disconnected", "symbol": symbol, "account": account}) + "\n\n"
                        return
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=1)
                    except asyncio.TimeoutError:
                        if quotes.status != "connected" or quotes._account_generation != generation or quotes._active_mode != mode or quotes.active_account != account:
                            event = {"status": "disconnected", "symbol": symbol}
                        else:
                            yield ": heartbeat\n\n"
                            continue
                    if quotes._account_generation != generation or quotes._active_mode != mode or quotes.active_account != account:
                        event = {"status": "disconnected", "symbol": symbol}
                    elif event.get("account", account) != account:
                        continue
                    yield "data: " + json.dumps({**event, "account": account}) + "\n\n"
                    if event["status"] != "live":
                        return
            finally:
                entry_subscribers[symbol].discard(queue)
            return
        signal = asyncio.Event()
        chart_subscribers.setdefault(symbol, set()).add(signal)
        try:
            while True:
                signal.clear()
                selected_account = quotes._selected_account if quotes._selected_mode is not None else account
                selected_mode = quotes._selected_mode if quotes._selected_mode is not None else mode
                selected_generation = quotes._account_generation
                if selected_account and quotes.active_account == selected_account and quotes._active_mode == selected_mode:
                    quotes.schedule_recovery(symbol, frame)
                    snapshot = quotes.snapshot(symbol)
                    if quotes._account_generation != selected_generation or quotes._active_mode != selected_mode or quotes.active_account != selected_account:
                        snapshot = {"symbol": symbol, "status": "waiting", "quote": None, "candles": {}}
                else:
                    snapshot = {"symbol": symbol, "status": "disabled" if quotes.status == "disabled" else "waiting", "quote": None, "candles": {}}
                yield "data: " + json.dumps({**snapshot, "account_mode": selected_mode}) + "\n\n"
                try:
                    await asyncio.wait_for(signal.wait(), timeout=1)
                except asyncio.TimeoutError:
                    pass
        finally:
            chart_subscribers[symbol].discard(signal)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
