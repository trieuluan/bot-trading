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
from .exness_management import risk_budget, size_lot
from .exness_mode import execution_configured, live_mode, opening_configured, verify_live_account
from .forex_buffer_study import exit_target
from .forex_symbols import SYMBOLS, checked_symbol, configured_symbols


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

    def __init__(self, api):
        self.api = api
        self.last_submission = None

    @property
    def can_modify(self):
        # Read from the per-api prepared cache so the flag is valid before prepare() on a fresh client.
        account = getattr(self.api, "_prepared_account", None)
        return bool(account and account[1])

    def verify_demo(self):
        if os.getenv("EXNESS_ENVIRONMENT") != "demo":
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
        if os.getenv("EXNESS_DEMO_ORDERS_ENABLED") != "true":
            raise ExnessError("Demo execution is disabled")

    def snapshot(self):
        snapshot = self.api.get(f"/v1/trading/accounts/{self.api.account_id}/snapshot")
        if not isinstance(snapshot.get("account_state"), dict):
            raise ExnessError("Invalid account snapshot")
        if any(not isinstance(snapshot.get(key, []), list) for key in ("positions", "orders")):
            raise ExnessError("Invalid trading state")
        return snapshot

    def prepare(self, symbol="XAUUSD", *, require_flat=True):
        checked_symbol(symbol)
        if os.getenv("EXNESS_ENVIRONMENT") != ("real" if self.is_live else "demo"):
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
            rates = [limits["global_account_rate"], *[row["rate_limit"] for row in methods
                     if row["api_operation_id"] in required | {"modifyOrder"}]]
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

    def strategy_body(self, signal, condition, quote, key, equity=None):
        symbol = checked_symbol(signal.get("symbol", "XAUUSD"))
        if symbol not in configured_symbols():
            raise ExnessError("Instrument not enabled for entry")
        strategy = str(signal.get("strategy", ""))
        if strategy.startswith(("hast3_", "hast4_")):
            from .forex_htf_v2 import validate_execution_signal
            signal = validate_execution_signal(signal, self.api.account_id)
        elif signal.get("shadow_only") or strategy.startswith(("ast_", "hast_", "hast2_")):
            raise ExnessError("shadow_only_signal")
        validate_quote(quote)
        if signal.get("side") not in ("long", "short"):
            raise ValueError("Invalid signal side")
        if (condition.get("instrument") != symbol or condition.get("trade_mode") != "enabled"
                or condition.get("exec_mode") != "market" or condition.get("quote_currency") not in ("USD", "JPY", "CAD", "CHF", "GBP")):
            raise ExnessError(f"{symbol} market execution unavailable")
        digits = condition["point_digits"]
        if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10:
            raise ValueError("Invalid precision")
        tick = Decimal(1).scaleb(-digits)
        long = signal["side"] == "long"
        entry = positive_decimal(quote["ask" if long else "bid"])
        structural_stop = positive_decimal(signal["stop"])
        if (long and structural_stop >= entry) or (not long and structural_stop <= entry):
            raise ExnessError("Invalid structure stop")
        pad = Decimal(0)
        if not signal.get("generated"):
            raw_buffer = signal.get("stop_buffer", 0)
            if isinstance(raw_buffer, bool) or not isinstance(raw_buffer, (int, float)) or not math.isfinite(raw_buffer) or raw_buffer < 0:
                raise ExnessError("Invalid structure SL buffer")
            pad = max(Decimal(str(raw_buffer)),
                      positive_decimal(quote["ask"]) - positive_decimal(quote["bid"]))
        stop = (structural_stop + (-pad if long else pad)).quantize(tick,
            rounding=ROUND_FLOOR if long else ROUND_CEILING)
        risk_distance = (entry - stop) if long else (stop - entry)
        if risk_distance <= 0:
            raise ExnessError("Invalid structure stop")
        contract = positive_decimal(condition["contract_size"])
        budget = risk_budget(equity)
        volume = size_lot(risk_distance, condition, equity=equity)
        minimum = positive_decimal(condition["volume_min"])
        step = positive_decimal(condition["volume_step"])
        if (volume - minimum) % step:
            raise ExnessError("Lot not aligned to broker step")
        units = volume * contract
        conv = Decimal(str(condition.get("quote_to_account_loss", 1)))
        planned_risk = risk_distance * units * conv
        if (planned_risk <= 0 or planned_risk > budget
                or (long and stop >= positive_decimal(quote["bid"]))
                or (not long and stop <= positive_decimal(quote["ask"]))):
            raise ExnessError("Invalid structure stop or planned risk out of bounds")
        target = (entry + (2 if long else -2) * risk_distance).quantize(tick)
        if strategy.startswith(("hast3_", "hast4_")):
            from .forex_buffer_study import htf_exit_target
            from .forex_samples import slippage_estimate
            slip = Decimal(str(slippage_estimate(symbol)["bps"])) / 10000
            commission = Decimal(str(condition.get("commission_per_unit") or 0))
            target, signal["tp_reason"] = htf_exit_target(signal, entry, stop, tick, slip, commission, condition)
        elif signal.get("target_context") is not None:
            target, signal["tp_reason"] = exit_target(signal, entry, stop, tick)
        positive_decimal(target)
        return {"instrument": condition.get("instrument", "XAUUSD"), "side": "buy" if long else "sell", "volume": format(volume, "f"),
                "stop_loss_price": format(stop, "f"), "take_profit_price": format(target, "f"),
                "comment": key[:32]}

    def mutate(self, method, key, body=None, position_id=None, quote=None,
               quote_source=None, condition=None, on_submit=None, build=None, order_id=None):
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
            if self.is_live:
                positive_decimal(body.get("take_profit_price"))
        if method == "PATCH":
            validate_quote(quote)
            snapshot = self.snapshot()
            order = next((row for row in snapshot["orders"] if row.get("order_id") == order_id
                          and row.get("order_type") == "sltp"), None)
            position = next((row for row in snapshot["positions"] if order
                             and row.get("position_id") == order.get("position_id")
                             ), None)
            if not order or not position:
                raise ExnessError("No active protection to modify")
            stop = positive_decimal(body["stop_loss_price"])
            old = positive_decimal(order.get("stop_loss_price"))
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
            response = self.api.client.request(method, self.api.base_url + path, content=data,
                headers=signed_mutation_headers(self.api, method, path, data, key), follow_redirects=False)
        except httpx.HTTPError as exc:
            raise ExnessError("Submission outcome unknown; do not retry or open another position") from exc
        finally:
            self.api.next_request = time.monotonic() + self.api.request_interval
        if response.status_code != 202:
            raise ExnessError(f"Mutation HTTP {response.status_code}; reconcile before retry")
        return response.json()


class ExnessLiveClient(ExnessDemoClient):
    is_live = True

    def verify_account(self):
        return verify_live_account(self.api)

    def require_mutation_enabled(self, method, build, on_submit):
        if not live_mode() or not execution_configured():
            raise ExnessError("Live execution is disabled")
        if method == "POST" and (not opening_configured() or build is None or on_submit is None):
            raise ExnessError("Live opening requires the armed strategy execution path")
