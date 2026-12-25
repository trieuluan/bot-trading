"""Independent Exness feed & C6 verification worker; entry/exit logic lives in bot/runner_worker.py."""

import logging
import signal
import threading
import time

from backend.app.exness import ExnessError
from backend.app.exness_execution import record_error, verify_and_sync_account
from backend.app.exness_feed import (
    FRAMES,
    connect_exness,
    feed_retry_delay,
    record_connection_failure,
    sync_page,
    worker_heartbeat,
    workspace_for_mode,
)
from backend.app.exness_gaps import recheck_h4_gaps
from backend.app.exness_mode import active_account_id, active_mode, data_enabled
from backend.app.forex_costs import sync_specs
from backend.app.forex_symbols import configured_symbols
from backend.app.settings import validate_mode
from bot.exness_mirror import MirrorState, start


def throttle_delay(retry_after, streak):
    return max(retry_after, min(max(60, retry_after) * 2 ** min(max(streak - 1, 0), 4), 900))


def run_account_sync(api, state=None):
    """Verify broker account/C6 status and sync recent deal history."""
    try:
        verify_and_sync_account(api)
    except Exception as exc:
        if state is not None and isinstance(exc, ExnessError) and (exc.rate_limited or exc.account_blocked):
            state.block(exc.retry_after)
        record_error(api.account_id, exc)
        logging.exception("Exness account verification/deal sync failed")
        if isinstance(exc, ExnessError):
            return time.monotonic() + exc.retry_after
    return 0


def pause(stop, state, seconds):
    state.idle.set()
    try:
        stop.wait(seconds)
    finally:
        state.idle.clear()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    validate_mode()
    stop = threading.Event()
    mirror_state = MirrorState()
    mirror_thread = start(stop, mirror_state)
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    api = None
    retry_until = 0
    history_index = 0
    throttle_streak = 0
    last_throttle = 0.0
    symbol_index = 0
    history_after = 0.0
    workspace_id = None
    try:
        while not stop.is_set():
            desired_mode = active_mode()
            desired_workspace = workspace_for_mode(desired_mode)
            previous_workspace = workspace_id if workspace_id != desired_workspace else None
            if workspace_id != desired_workspace:
                workspace_id = desired_workspace
                retry_until = 0
                throttle_streak = 0
                last_throttle = 0.0
            desired_account = active_account_id(desired_mode)
            enabled = data_enabled()
            delay = 15
            try:
                if previous_workspace is not None:
                    worker_heartbeat(False, workspace_id=previous_workspace)
                worker_heartbeat(enabled, workspace_id=workspace_id)
                if enabled:
                    switched_mode = False
                    if api is not None and (
                        (desired_account and getattr(api, "account_id", None) and api.account_id != desired_account)
                        or getattr(api, "_mode", desired_mode) != desired_mode
                    ):
                        logging.info(
                            "Exness mode switched to %s; reconnecting feed worker",
                            desired_mode,
                        )
                        api.client.close()
                        api = None
                        retry_until = 0
                        switched_mode = True
                    if time.monotonic() < retry_until:
                        pause(stop, mirror_state, 15)
                        continue
                    if all(feed_retry_delay(symbol, workspace_id=workspace_id) > 0 for symbol in configured_symbols()):
                        pause(stop, mirror_state, 15)
                        continue
                    if api is None:
                        api = connect_exness(desired_mode)
                        if getattr(api, "_mode", None) != desired_mode:
                            raise ExnessError("Exness connection mode mismatch")
                        account = api.account()
                        if (account.get("is_demo") is not (desired_mode == "demo")
                                or str(account.get("account_id")) != str(api.account_id)
                                or (desired_account and str(api.account_id) != str(desired_account))):
                            raise ExnessError("Exness account identity mismatch")
                        if active_mode() != desired_mode:
                            api.client.close()
                            api = None
                            continue
                        if switched_mode:
                            retry_until = max(retry_until, run_account_sync(api, mirror_state))
                            if time.monotonic() < retry_until:
                                pause(stop, mirror_state, 15)
                                continue
                    throttled = False
                    symbols = configured_symbols()
                    for symbol in symbols[symbol_index:] + symbols[:symbol_index]:
                        try:
                            if active_mode() != desired_mode:
                                break
                            worker_heartbeat(enabled, workspace_id=workspace_id)
                            if symbol not in api.available_instruments or feed_retry_delay(symbol, workspace_id=workspace_id) > 0:
                                continue
                            sync_specs(api, symbol=symbol)
                            for frame in FRAMES:
                                if stop.is_set() or active_mode() != desired_mode:
                                    break
                                sync_page(api, frame, symbol=symbol, live_first=True, workspace_id=workspace_id)
                            if not stop.is_set() and active_mode() == desired_mode:
                                recheck_h4_gaps(api, symbol=symbol, workspace_id=workspace_id)
                        except ExnessError as exc:
                            logging.warning("Exness sync paused for %s: %s", symbol, exc)
                            if exc.rate_limited or exc.account_blocked:
                                throttle_streak += 1
                                last_throttle = time.monotonic()
                                wait = throttle_delay(exc.retry_after, throttle_streak)
                                mirror_state.block(wait)
                                retry_until = time.monotonic() + wait
                                record_connection_failure(wait, rate_limited=exc.rate_limited, workspace_id=workspace_id)
                                symbol_index = (symbols.index(symbol) + 1) % len(symbols)
                                throttled = True
                                break
                        except Exception:
                            logging.exception("Exness symbol unavailable: %s", symbol)
                    if throttled:
                        pause(stop, mirror_state, 15)
                        continue
                    if active_mode() != desired_mode:
                        continue
                    if time.monotonic() - last_throttle > 600:
                        throttle_streak = 0
                    retry_until = max(retry_until, run_account_sync(api, mirror_state))
                    if (
                        time.monotonic() - last_throttle > 600
                        and time.monotonic() >= max(retry_until, history_after)
                        and not stop.is_set()
                    ):
                        history_after = time.monotonic() + 60
                        histories = [(symbol, frame) for symbol in configured_symbols() for frame in FRAMES]
                        symbol, frame = histories[history_index % len(histories)]
                        history_index += 1
                        try:
                            if symbol in api.available_instruments and not feed_retry_delay(symbol, workspace_id=workspace_id):
                                sync_page(api, frame, days=365 if frame == "4h" else 90, symbol=symbol, older=True,
                                          workspace_id=workspace_id)
                        except ExnessError as exc:
                            logging.warning("Exness history paused for %s: %s", symbol, exc)
                            if exc.rate_limited or exc.account_blocked:
                                throttle_streak += 1
                                last_throttle = time.monotonic()
                                wait = throttle_delay(exc.retry_after, throttle_streak)
                                mirror_state.block(wait)
                                retry_until = last_throttle + wait
                                record_connection_failure(wait, rate_limited=exc.rate_limited, workspace_id=workspace_id)
                else:
                    delay = 60
            except Exception as exc:
                logging.warning("Exness feed unavailable; retrying without changing trading state")
                if isinstance(exc, ExnessError) and (exc.rate_limited or exc.account_blocked):
                    throttle_streak += 1
                    last_throttle = time.monotonic()
                    delay = throttle_delay(exc.retry_after, throttle_streak)
                    mirror_state.block(delay)
                else:
                    delay = exc.retry_after if isinstance(exc, ExnessError) else 60
                retry_until = time.monotonic() + delay
                try:
                    record_connection_failure(delay, rate_limited=getattr(exc, "rate_limited", False), workspace_id=workspace_id)
                except Exception:
                    logging.warning("Cannot persist Exness failure; database unavailable")
                if api:
                    api.client.close()
                    api = None
            pause(stop, mirror_state, delay)
    finally:
        if mirror_thread is not None:
            stop.set()
            mirror_thread.join(timeout=3)
        try:
            if workspace_id is not None:
                worker_heartbeat(False, workspace_id=workspace_id)
        except Exception:
            pass
        if api:
            api.client.close()


if __name__ == "__main__":
    main()
