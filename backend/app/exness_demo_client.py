"""Opt-in demo execution. The regular Exness client stays GET-only."""

import hashlib
import json
import math
import os
import time
from copy import deepcopy
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

import httpx

from .exness import CONFIG_TTL, ExnessError, b64url
from .exness_mode import demo_account_id, execution_configured, live_mode, opening_configured, verify_live_account
from .forex_symbols import SYMBOLS, checked_symbol


def positive_decimal(value):
    if isinstance(value, bool):
        raise ValueError("Invalid numeric value")
    number = Decimal(str(value))
    if not number.is_finite() or number <= 0:
        raise ValueError("Expected finite positive value")
    return number


def validate_quote(quote, now=None):
    now = time.time() if now is None else now
    if any(isinstance(quote.get(key), bool) or not isinstance(quote.get(key), (int, float))
           or not math.isfinite(quote[key]) for key in ("bid", "ask", "time", "received_at")):
        raise ValueError("Invalid quote")
    if not (0 < quote["bid"] <= quote["ask"] and quote["ask"] - quote["bid"] <= 1
            and 0 <= now - quote["time"] <= 2 and 0 <= now - quote["received_at"] <= 2):
        raise ValueError("Stale quote or excessive spread")
    return quote


def signed_mutation_headers(api, method, path, body, key, now_ms=None):
    if method not in ("POST", "DELETE", "PATCH") or not key:
        raise ValueError("Mutation requires method and stable idempotency key")
    timestamp = int(time.time() * 1000) if now_ms is None else now_ms
    payload = json.dumps({
        "api_key": api.api_key, "idempotency_key": key, "timestamp": timestamp,
        "sign_version": 1, "method": method, "path": path,
        "body_hash": b64url(hashlib.sha256(body).digest()),
    }, separators=(",", ":")).encode()
    return {"EXN-API-KEY": api.api_key, "EXN-IDEMPOTENCY-KEY": key,
            "EXN-TIMESTAMP": str(timestamp), "EXN-SIGN-VERSION": "1",
            "EXN-DATA": b64url(payload), "EXN-SIGN": b64url(api.key.sign(payload)),
            "Content-Type": "application/json"}


PREPARE_TTL = CONFIG_TTL

class ExnessDemoClient:
    is_live = False

    def __init__(self, api, *, manage_only=False):
        self.api = api
        self.manage_only = manage_only
        self.last_submission = None

    @property
    def can_modify(self):
        # Read from the per-api prepared cache so the flag is valid before prepare() on a fresh client.
        account = getattr(self.api, "_prepared_account", None)
        return bool(account and account[1])

    def verify_demo(self):
        if (self.manage_only and self.api.account_id != demo_account_id()) or (not self.manage_only and live_mode()):
            raise ExnessError("Demo XAUUSD configuration required")
        account = self.api.account()
        if account.get("is_demo") is not True or str(account.get("account_id")) != self.api.account_id:
            raise ExnessError("Execution requires verified matching demo account")
        if account.get("settings", {}).get("currency") != "USD":
            raise ExnessError("Only USD demo accounts supported")
        return account

    def verify_account(self):
        return self.verify_demo()

    def require_mutation_enabled(self, method, build, on_submit):
        if self.manage_only:
            if method == "POST":
                raise ExnessError("Manage-only account cannot open")
            return
        if os.getenv("EXNESS_DEMO_ORDERS_ENABLED", "").strip().lower() == "false":
            raise ExnessError("Demo execution is disabled")
        if live_mode():
            raise ExnessError("Demo execution is inactive while Forex Live is active")

    def snapshot(self):
        snapshot = self.api.get(f"/v1/trading/accounts/{self.api.account_id}/snapshot")
        if not isinstance(snapshot.get("account_state"), dict):
            raise ExnessError("Invalid account snapshot")
        if any(not isinstance(snapshot.get(key, []), list) for key in ("positions", "orders")):
            raise ExnessError("Invalid trading state")
        return snapshot

    def prepare(self, symbol="XAUUSD", *, require_flat=True):
        checked_symbol(symbol)
        if not self.manage_only and live_mode() != self.is_live:
            raise ExnessError("Live configuration required" if self.is_live else "Demo XAUUSD configuration required")
        identity = (self.api.account_id, self.api.base_url, self.api.api_key, self.is_live)
        account = getattr(self.api, "_prepared_account", None)
        if not account or account[2] != identity or not 0 <= time.monotonic() - account[0] < PREPARE_TTL:
            self.verify_account()
            limits = self.api.limits()["limits"]["rest"]
            required = {"openPosition", "closePosition", "getTradingStateSnapshot", "getAccountDetails"}
            methods = limits["methods"]
            operations = {row["api_operation_id"] for row in methods}
            if not required <= operations:
                raise ExnessError("Required trading methods unavailable")
            tracked = required | {"modifyOrder"}
            if not self.is_live:
                tracked.add("getOperationStatus")
            rates = [limits["global_account_rate"], *[row["rate_limit"] for row in methods
                     if row["api_operation_id"] in tracked]]
            self.api.request_interval = max(1.05, self.api.request_interval, *[
                float(positive_decimal(rate["window_seconds"]) / positive_decimal(rate["limit"])) + 0.05
                for rate in rates])
            account = (time.monotonic(), "modifyOrder" in operations, identity)
            self.api._prepared_account = account
        cache = getattr(self.api, "_prepared_symbols", {})
        cached = cache.get(symbol)
        if cached and cached[3] == identity and 0 <= time.monotonic() - cached[0] < PREPARE_TTL:
            if require_flat:
                self._require_flat()
            return deepcopy(cached[1])
        condition = self.api.condition(symbol)
        if (condition.get("instrument") != symbol or condition.get("trade_mode") != "enabled"
                or condition.get("exec_mode") != "market" or condition.get("quote_currency") not in ("USD", "JPY", "CAD", "CHF", "GBP")):
            raise ExnessError(f"Market execution unavailable for {symbol}")
        volume = positive_decimal(condition.get("volume_min"))
        if volume > Decimal("0.01") or volume > positive_decimal(condition.get("volume_max")):
            raise ExnessError("Minimum lot exceeds calibration ceiling 0.01")
        positive_decimal(condition.get("volume_step"))
        positive_decimal(condition.get("contract_size"))
        digits = condition.get("point_digits")
        if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10:
            raise ExnessError("Invalid price precision")
        cache[symbol] = (time.monotonic(), deepcopy(condition), account[1], identity)
        self.api._prepared_symbols = cache
        if require_flat:
            self._require_flat()
        return condition

    def _require_flat(self):
        snapshot = self.snapshot()
        if snapshot.get("positions") or snapshot.get("orders"):
            raise ExnessError("Calibration requires empty demo account; unrelated trades untouched")

    def open_body(self, side, condition, quote, key):
        validate_quote(quote)
        if side not in ("buy", "sell"):
            raise ValueError("Invalid direction")
        volume = positive_decimal(condition["volume_min"])
        units = volume * positive_decimal(condition["contract_size"])
        entry = positive_decimal(quote["ask" if side == "buy" else "bid"])
        if volume > Decimal("0.01") or units * entry > 10000:
            raise ExnessError("Calibration lot or notional ceiling exceeded")
        tick = Decimal(1).scaleb(-condition["point_digits"])
        stop = (entry + (-1 if side == "buy" else 1) * Decimal(5) / units).quantize(
            tick, rounding=ROUND_CEILING if side == "buy" else ROUND_FLOOR)
        if stop <= 0 or (side == "buy" and stop >= Decimal(str(quote["bid"]))) or (
                side == "sell" and stop <= Decimal(str(quote["ask"]))):
            raise ExnessError("Cannot place protective stop within planned $5 risk")
        return {"instrument": condition.get("instrument", "XAUUSD"), "side": side, "volume": format(volume, "f"),
                "stop_loss_price": format(stop, "f"), "comment": key[:32]}

    def mutate(self, method, key, body=None, position_id=None, quote=None,
               quote_source=None, condition=None, on_submit=None, build=None, order_id=None, on_not_sent=None,
               expected_position_id=None, expected_prior_stop=None):
        self.last_submission = None
        self.require_mutation_enabled(method, build, on_submit)
        if method not in ("POST", "DELETE", "PATCH") or not isinstance(key, str) or not key:
            raise ValueError("Explicit method and stable idempotency key required")
        if method == "POST" and (position_id is not None or not isinstance(body, dict)
                                  or body.get("instrument") not in SYMBOLS):
            raise ValueError("Invalid demo open request")
        if method == "DELETE" and (not isinstance(position_id, str) or not position_id.isdigit() or body):
            raise ValueError("Invalid demo close request")
        if method == "PATCH":
            if not isinstance(order_id, str) or not order_id.isdigit() or set(body or {}) != {"stop_loss_price"}:
                raise ValueError("Only protective SL updates supported")
            positive_decimal(body["stop_loss_price"])
        self.verify_account()
        delay = self.api.next_request - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        if quote_source:
            try:
                quote = quote_source()
            except Exception:
                if method in ("POST", "PATCH"):
                    raise
                quote = None
        if method == "POST":
            validate_quote(quote)
            if condition is not None:
                body = self.open_body(body["side"], condition, quote, key)
            elif build is not None:
                body = build(quote)
            volume = positive_decimal(body.get("volume"))
            if (body.get("side") not in ("buy", "sell")
                    or ((condition is not None or build is None) and volume > Decimal("0.01"))):
                raise ValueError("Invalid demo lot or direction")
            positive_decimal(body.get("stop_loss_price"))
            if self.is_live and body.get("take_profit_price") is not None:
                positive_decimal(body.get("take_profit_price"))
        if method == "PATCH":
            validate_quote(quote)
            snapshot = self.snapshot()
            order = next((row for row in snapshot["orders"] if row.get("order_id") == order_id
                          and row.get("order_type") == "sltp"), None)
            position = next((row for row in snapshot["positions"] if order
                             and row.get("position_id") == order.get("position_id")
                             ), None)
            if not order or not position or (
                expected_position_id is not None and str(position["position_id"]) != expected_position_id
            ):
                raise ExnessError("No active protection to modify")
            stop = positive_decimal(body["stop_loss_price"])
            old = positive_decimal(order.get("stop_loss_price"))
            if expected_prior_stop is not None and old != positive_decimal(expected_prior_stop):
                raise ExnessError("SL changed after owner confirmation")
            if not (old < stop < Decimal(str(quote["bid"])) if position["direction"] == "buy"
                    else Decimal(str(quote["ask"])) < stop < old):
                raise ExnessError("SL update would loosen protection or cross market")
        path = f"/v1/trading/accounts/{self.api.account_id}/positions"
        if method == "DELETE":
            path += "/" + position_id
        if method == "PATCH":
            path = f"/v1/trading/accounts/{self.api.account_id}/orders/{order_id}"
        data = json.dumps(body, separators=(",", ":"), allow_nan=False).encode() if body else b""
        submission = {"submitted_at": time.time(), "method": method, "key": key,
                      "quote_age_s": time.time() - quote["time"] if quote else None,
                      "quote": quote, "body": body}
        if on_submit:
            on_submit(submission)
        self.last_submission = submission
        try:
            headers = signed_mutation_headers(self.api, method, path, data, key)
        except Exception:
            # No transport call has occurred; do not infer this from a timeout.
            if on_not_sent:
                on_not_sent()
            raise
        try:
            response = self.api.client.request(method, self.api.base_url + path, content=data,
                headers=headers, follow_redirects=False)
        except httpx.HTTPError as exc:
            raise ExnessError("Submission outcome unknown; do not retry or open another position") from exc
        finally:
            self.api.next_request = time.monotonic() + self.api.request_interval
        if response.status_code != 202:
            try:
                payload = response.json()
                code = payload.get("code") if isinstance(payload, dict) else None
                code = code if type(code) is int and 0 <= code <= 999999999 else None
            except (ValueError, TypeError):
                code = None
            raise ExnessError(f"Mutation HTTP {response.status_code}; reconcile before retry",
                              status_code=response.status_code, broker_code=code)
        try:
            return response.json()
        except ValueError as exc:
            raise ExnessError("Mutation response is not JSON; reconcile before retry", status_code=202) from exc


class ExnessLiveClient(ExnessDemoClient):
    is_live = True

    def verify_account(self):
        return verify_live_account(self.api, manage_only=True) if self.manage_only else verify_live_account(self.api)

    def require_mutation_enabled(self, method, build, on_submit):
        if self.manage_only:
            if method == "POST":
                raise ExnessError("Manage-only account cannot open")
            return
        if not live_mode() or not execution_configured():
            raise ExnessError("Live execution is disabled")
        if method == "POST" and (not opening_configured() or build is None or on_submit is None):
            raise ExnessError("Live opening requires the armed strategy execution path")
