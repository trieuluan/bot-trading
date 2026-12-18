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
)
from backend.app.exness_gaps import recheck_h4_gaps
from backend.app.exness_mode import active_account_id, active_mode, data_enabled
from backend.app.forex_costs import sync_specs
from backend.app.forex_symbols import configured_symbols
from backend.app.settings import validate_mode


def throttle_delay(retry_after, streak):
    return max(retry_after, min(max(60, retry_after) * 2 ** min(max(streak - 1, 0), 4), 900))


def run_account_sync(api):
    """Verify broker account/C6 status and sync recent deal history."""
    try:
        verify_and_sync_account(api)
    except Exception as exc:
        record_error(api.account_id, exc)
        logging.exception("Exness account verification/deal sync failed")
        if isinstance(exc, ExnessError):
            return time.monotonic() + exc.retry_after
    return 0


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    validate_mode()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    api = None
    retry_until = 0
    history_index = 0
    throttle_streak = 0
    last_throttle = 0.0
    symbol_index = 0
    history_after = 0.0
    try:
        while not stop.is_set():
            desired_mode = active_mode()
            desired_account = active_account_id(desired_mode)
            enabled = data_enabled()
            delay = 15
            try:
                worker_heartbeat(enabled)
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
                        stop.wait(15)
                        continue
                    if all(feed_retry_delay(symbol) > 0 for symbol in configured_symbols()):
                        stop.wait(15)
                        continue
                    if api is None:
                        api = connect_exness()
                        api._mode = desired_mode
                        if switched_mode:
                            retry_until = max(retry_until, run_account_sync(api))
                            if time.monotonic() < retry_until:
                                stop.wait(15)
                                continue
                    throttled = False
                    symbols = configured_symbols()
                    for symbol in symbols[symbol_index:] + symbols[:symbol_index]:
                        try:
                            worker_heartbeat(enabled)
                            if symbol not in api.available_instruments or feed_retry_delay(symbol) > 0:
                                continue
                            sync_specs(api, symbol=symbol)
                            for frame in FRAMES:
                                if stop.is_set():
                                    break
                                sync_page(api, frame, symbol=symbol, live_first=True)
                            if not stop.is_set():
                                recheck_h4_gaps(api, symbol=symbol)
                        except ExnessError as exc:
                            logging.warning("Exness sync paused for %s: %s", symbol, exc)
                            if exc.rate_limited or exc.account_blocked:
                                throttle_streak += 1
                                last_throttle = time.monotonic()
                                wait = throttle_delay(exc.retry_after, throttle_streak)
                                retry_until = time.monotonic() + wait
                                record_connection_failure(wait, rate_limited=exc.rate_limited)
                                symbol_index = (symbols.index(symbol) + 1) % len(symbols)
                                throttled = True
                                break
                        except Exception:
                            logging.exception("Exness symbol unavailable: %s", symbol)
                    if throttled:
                        stop.wait(15)
                        continue
                    if time.monotonic() - last_throttle > 600:
                        throttle_streak = 0
                    retry_until = max(retry_until, run_account_sync(api))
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
                            if symbol in api.available_instruments and not feed_retry_delay(symbol):
                                sync_page(api, frame, days=365 if frame == "4h" else 90, symbol=symbol, older=True)
                        except ExnessError as exc:
                            logging.warning("Exness history paused for %s: %s", symbol, exc)
                            if exc.rate_limited or exc.account_blocked:
                                throttle_streak += 1
                                last_throttle = time.monotonic()
                                wait = throttle_delay(exc.retry_after, throttle_streak)
                                retry_until = last_throttle + wait
                                record_connection_failure(wait, rate_limited=exc.rate_limited)
                else:
                    delay = 60
            except Exception as exc:
                logging.warning("Exness feed unavailable; retrying without changing trading state")
                if isinstance(exc, ExnessError) and (exc.rate_limited or exc.account_blocked):
                    throttle_streak += 1
                    last_throttle = time.monotonic()
                    delay = throttle_delay(exc.retry_after, throttle_streak)
                else:
                    delay = exc.retry_after if isinstance(exc, ExnessError) else 60
                retry_until = time.monotonic() + delay
                try:
                    record_connection_failure(delay, rate_limited=getattr(exc, "rate_limited", False))
                except Exception:
                    logging.warning("Cannot persist Exness failure; database unavailable")
                if api:
                    api.client.close()
                    api = None
            stop.wait(delay)
    finally:
        try:
            worker_heartbeat(False)
        except Exception:
            pass
        if api:
            api.client.close()


if __name__ == "__main__":
    main()
