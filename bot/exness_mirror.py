"""Read-only mirror for the account not selected by the feed worker."""

import logging
import os
import threading
import time
from functools import partial
from threading import Event

from sqlalchemy import select

from backend.app.db import Session, WorkspaceFeedState
from backend.app.exness import ExnessError
from backend.app.exness_execution import _locked_account_state
from backend.app.exness_feed import (
    FRAMES,
    connect_exness,
    feed_retry_delay,
    record_connection_failure,
    sync_page,
    utcnow,
    workspace_for_mode,
)
from backend.app.exness_gaps import recheck_h4_gaps
from backend.app.exness_mode import active_account_id, active_credentials, active_mode, data_enabled
from backend.app.forex_costs import sync_specs
from backend.app.forex_symbols import configured_symbols


class MirrorState:
    def __init__(self):
        self.idle = Event()
        self.blocked_until = 0.0

    def block(self, delay):
        self.blocked_until = max(self.blocked_until, time.monotonic() + max(600, delay))


def mirror_enabled():
    live = tuple(os.getenv(name, "").strip() for name in (
        "EXNESS_LIVE_API_KEY", "EXNESS_LIVE_PRIVATE_KEY", "EXNESS_LIVE_ACCOUNT_ID",
    ))
    demo = active_credentials("demo")[:3]
    return (os.getenv("EXNESS_MIRROR_ENABLED", "") == "true" and all(live)
            and all(demo) and live[2] != demo[2] and data_enabled())


def may_start(stop, state):
    return (not stop.is_set() and state.idle.is_set()
            and time.monotonic() >= state.blocked_until
            and 900 - time.time() % 900 > 30)

def primary_cooldown(mode):
    symbols = set(configured_symbols())
    with Session() as session:
        blocked = set(session.scalars(select(WorkspaceFeedState.symbol).where(
            WorkspaceFeedState.workspace_id == workspace_for_mode(mode),
            WorkspaceFeedState.symbol.in_(symbols),
            WorkspaceFeedState.timeframe.in_(FRAMES),
            WorkspaceFeedState.retry_at > utcnow(),
        )))
    return symbols <= blocked


def sync_snapshot(api, target):
    started = int(time.time())
    broker = api.get(f"/v1/trading/accounts/{api.account_id}/snapshot")
    if (not isinstance(broker, dict) or not isinstance(broker.get("account_state"), dict)
            or any(not isinstance(broker.get(key, []), list) for key in ("positions", "orders"))):
        raise ExnessError("Invalid account snapshot")
    with Session.begin() as session:
        state = _locked_account_state(session, api.account_id, started, is_live=target == "real")
        if active_mode(session) == target or (state.snapshot or {}).get("verified_at", 0) >= started:
            return False
        state.snapshot = {
            **state.snapshot, "broker": broker, "error": None, "account_mode": target,
            "demo_verified": target == "demo", "verified_at": started,
            "stop_management_available": False,
        }
    return True


def connect(target):
    api = connect_exness(target, manage_only=True)
    try:
        account = api.account()
        if (api._mode != target or account.get("is_demo") is not (target == "demo")
                or str(account.get("account_id")) != str(api.account_id)
                or str(api.account_id) != str(active_account_id(target))):
            raise ExnessError("Exness mirror account identity mismatch")
        api.request_interval = max(5, api.request_interval)
        api.next_request = time.monotonic() + api.request_interval
        return api
    except BaseException:
        api.client.close()
        raise


def jobs(api, target):
    workspace = workspace_for_mode(target)
    symbols = [symbol for symbol in configured_symbols() if symbol in api.available_instruments]
    # ponytail: a severely stale page can issue two GETs under the secondary row lock; split if needed.
    candles = [(symbol, partial(sync_page, api, frame, symbol=symbol, live_first=True, workspace_id=workspace))
               for symbol in symbols for frame in FRAMES]
    background = []
    for symbol in symbols:
        background.append((symbol, partial(sync_specs, api, symbol=symbol)))
        background.append((symbol, partial(recheck_h4_gaps, api, symbol=symbol, max_checks=1, workspace_id=workspace)))
        background.extend((symbol, partial(sync_page, api, frame, symbol=symbol, older=True,
                                           days=365 if frame == "4h" else 90, workspace_id=workspace))
                          for frame in FRAMES)
    return candles, background


def close(api):
    try:
        api.client.close()
    except Exception:
        logging.warning("Exness mirror close failed")


def run(stop, state):
    api = None
    target = None
    next_snapshot = retry_until = 0
    failures = candle_index = background_index = quiet = 0
    candles = background = []
    background_due = False
    try:
        while not stop.is_set():
            try:
                selected = active_mode()
                desired = "real" if selected == "demo" else "demo"
                if target != desired:
                    if api is not None:
                        close(api)
                        api = None
                    target = desired
                    next_snapshot = retry_until = 0
                    candle_index = background_index = quiet = 0
                    background_due = False
                if not may_start(stop, state) or time.monotonic() < retry_until or primary_cooldown(selected):
                    stop.wait(1)
                    continue
                if api is None:
                    api = connect(target)
                    candles, background = jobs(api, target)
                delay = max(0, api.next_request - time.monotonic())
                if delay:
                    stop.wait(delay)
                if not may_start(stop, state) or active_mode() != selected or primary_cooldown(selected):
                    continue
                before = api.next_request
                if time.monotonic() >= next_snapshot:
                    sync_snapshot(api, target)
                    next_snapshot = time.monotonic() + 60
                elif background_due and background:
                    symbol, job = background[background_index % len(background)]
                    background_index += 1
                    background_due = False
                    if not feed_retry_delay(symbol, workspace_id=workspace_for_mode(target)):
                        job()
                elif candles:
                    symbol, job = candles[candle_index % len(candles)]
                    candle_index += 1
                    background_due = candle_index % len(candles) == 0
                    if not feed_retry_delay(symbol, workspace_id=workspace_for_mode(target)):
                        job()
                else:
                    stop.wait(1)
                    continue
                if api.next_request != before:
                    failures = quiet = 0
                else:
                    quiet += 1
                    if quiet >= len(candles) + 1:
                        stop.wait(max(1, min(10, next_snapshot - time.monotonic())))
                        quiet = 0
            except Exception as exc:
                failures += 1
                requested = exc.retry_after if isinstance(exc, ExnessError) else 0
                delay = max(requested, min(900, 60 * 2 ** min(failures - 1, 4)))
                retry_until = time.monotonic() + delay
                status = getattr(exc, "status_code", None)
                rate_limited = bool(getattr(exc, "rate_limited", False))
                account_blocked = bool(getattr(exc, "account_blocked", False))
                logging.warning("Exness mirror unavailable: %s status=%s rate_limited=%s account_blocked=%s",
                                type(exc).__name__, status if isinstance(status, int) else None,
                                rate_limited, account_blocked)
                try:
                    if (rate_limited or account_blocked) and target is not None and active_mode() != target:
                        record_connection_failure(delay, rate_limited=rate_limited,
                                                  workspace_id=workspace_for_mode(target))
                except Exception:
                    logging.warning("Exness mirror cannot persist failure")
                if api is not None:
                    close(api)
                    api = None
    finally:
        if api is not None:
            close(api)


def start(stop, state):
    if not mirror_enabled():
        return None
    thread = threading.Thread(target=run, args=(stop, state), daemon=True, name="exness-mirror")
    thread.start()
    return thread
