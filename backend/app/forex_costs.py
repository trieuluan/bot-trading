"""Read-only, timestamped instrument audit with account-scoped fee provenance."""

import hashlib
import os
import time
from decimal import ROUND_FLOOR, Decimal, InvalidOperation

from .db import ForexInstrumentState, Session
from .exness import ExnessError
from .exness_feed import WORKSPACE, workspace_for_mode
from .exness_mode import active_account_id, live_mode, verify_live_account
from .forex_symbols import checked_symbol

SPEC_TTL = 3600

def account_tag(account_id):
    return hashlib.sha256(str(account_id).encode()).hexdigest()[:12]

def standard_zero_commission(account_id):
    pinned = os.getenv("EXNESS_LIVE_ZERO_COMMISSION_ACCOUNT_ID", "").strip()
    return (live_mode() and pinned.isascii() and pinned.isdigit()
            and pinned == str(account_id) == active_account_id("real"))

def decimal_value(value, positive=False):
    if isinstance(value, bool):
        raise ValueError("Invalid numeric specification")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Invalid numeric specification") from exc
    if not result.is_finite() or (positive and result <= 0):
        raise ValueError("Invalid numeric specification")
    return result

def normalize_specs(account, condition, now, account_id=None, symbol="XAUUSD", *, is_demo=True):
    checked_symbol(symbol)
    settings = account.get("settings", {})
    if account.get("is_demo") is not is_demo or condition.get("instrument") != symbol:
        mode = "Demo" if is_demo else "Live"
        raise ValueError(f"Only verified matching {mode} instrument specifications are accepted")
    aid = account_id if account_id is not None else account.get("account_id")
    standard_commission = not is_demo and str(account.get("account_id")) == str(aid) and standard_zero_commission(aid)
    numbers = {
        key: str(decimal_value(condition.get(key), positive=True))
        for key in ("contract_size", "volume_min", "volume_max", "volume_step")
    }
    if Decimal(numbers["volume_min"]) > Decimal(numbers["volume_max"]):
        raise ValueError("Invalid lot range")
    digits = condition.get("point_digits")
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10:
        raise ValueError("Invalid price precision")
    multipliers = []
    for row in condition.get("swap_multipliers", []):
        multiplier = decimal_value(row.get("multiplier"))
        if row.get("day") not in ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN") or not 0 <= multiplier <= 10:
            raise ValueError("Invalid swap schedule")
        multipliers.append({"day": row["day"], "multiplier": str(multiplier)})
    currencies_valid = settings.get("currency") == "USD" and condition.get("quote_currency") in ("USD", "JPY", "CAD", "CHF", "GBP")
    commission = condition.get("commission_settings") or {}
    value = commission.get("commission_value") or {}
    amount = value.get("amount")
    commission_type = commission.get("commission_type")
    commission_per_unit = None
    if (
        currencies_valid and value.get("currency") == "USD"
        and commission_type in ("per_lot_per_side", "per_lot_per_trade") and amount is not None
    ):
        amount = decimal_value(amount)
        if amount < 0:
            raise ValueError("Invalid commission")
        commission_per_unit = float(amount * (2 if commission_type == "per_lot_per_side" else 1)
                                    / Decimal(numbers["contract_size"]))
    source = "api" if commission_per_unit is not None else None
    override = os.getenv("EXNESS_COMMISSION_PER_LOT_USD", "").strip()
    # ponytail: operator override only when API omits commission_settings; demo-only, never guessed.
    if is_demo and commission_per_unit is None and not condition.get("commission_settings") and override and currencies_valid:
        fee = decimal_value(override)
        if fee < 0:
            raise ValueError("Invalid commission override")
        commission_per_unit = float(fee / Decimal(numbers["contract_size"]))
        commission_type, source = "operator_override_round_turn", "operator_override"
    elif standard_commission and currencies_valid and condition.get("commission_settings") in (None, {}):
        commission_per_unit = 0.0
        commission_type, source = "standard_zero", "configured_standard_account"
    return {
        "version": "exness_specs_v1", "observed_at": now, "account_tag": account_tag(aid), "instrument": symbol,
        "standard_commission_configured": standard_commission,
        "account_currency": settings.get("currency"), "quote_currency": condition.get("quote_currency"),
        "account_leverage": str(decimal_value(settings.get("leverage"), positive=True)),
        "point_digits": digits, "trade_mode": condition.get("trade_mode"), **numbers,
        "trade_sessions": condition.get("trade_sessions"),
        "margin_percent": str(decimal_value(condition.get("margin_percent"), positive=True)),
        "calc_mode": condition.get("calc_mode"), "margin_currency": condition.get("margin_currency"),
        "commission_type": commission_type,
        "commission_per_unit": commission_per_unit, "commission_account_per_unit": commission_per_unit, "commission_source": source,
        "swap_long": str(decimal_value(condition.get("swap_long"))),
        "swap_short": str(decimal_value(condition.get("swap_short"))),
        "swap_multipliers": multipliers,
        "swap_included": False, "margin_verified": False, "costs_calibrated": False,
        "issues": (["commission_unavailable"] if commission_per_unit is None else [])
        + ([] if currencies_valid else ["currency_conversion_unverified"])
        + ["swap_units_and_rollover_unverified", "dynamic_margin_unverified", "slippage_assumed"],
    }

def sync_specs(api, now=None, symbol="XAUUSD"):
    now = int(time.time()) if now is None else now
    mode = getattr(api, "_mode", None)
    workspace_id = workspace_for_mode(mode)
    try:
        with Session.begin() as session:
            state = session.get(ForexInstrumentState, (workspace_id, symbol))
            aid = getattr(api, "account_id", None)
            profile = state.snapshot if state else None
            changed_standard = bool(profile and (
                profile.get("standard_commission_configured", False) != standard_zero_commission(aid)))
            if changed_standard:
                state.snapshot = {}
            stale = changed_standard or bool(aid is not None and profile and profile.get("account_tag") != account_tag(aid))
            if state and state.retry_at > now and not stale:
                return
            if state is None:
                state = ForexInstrumentState(workspace_id=workspace_id, symbol=symbol, checked_at=now, retry_at=now + SPEC_TTL)
                session.add(state)
            else:
                state.retry_at = now + SPEC_TTL
    except Exception:
        return
    blocked = None
    try:
        is_demo = mode == "demo"
        acc = api.account() if is_demo else verify_live_account(api, manage_only=True)
        aid = getattr(api, "account_id", acc.get("account_id"))
        if not aid or str(acc.get("account_id")) != str(aid):
            raise ValueError("Instrument account identity mismatch")
        snapshot = normalize_specs(acc, api.condition(symbol), now, account_id=aid, symbol=symbol, is_demo=is_demo)
        error = None
        retry = now + SPEC_TTL - 600  # ponytail: refresh before TTL so the worker's 60-90s loop never leaves a stale gap
    except (ExnessError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if isinstance(exc, ExnessError) and (exc.rate_limited or exc.account_blocked):
            blocked = exc
        snapshot = None
        error = "Instrument specification unavailable; costs remain unverified"
        invalid = isinstance(exc.__cause__, ValueError) or str(exc) in (
            "Live Exness account not configured",
            "Execution requires a broker-verified matching real USD account",
        )
        minimum = 300 if isinstance(exc, ExnessError) and not blocked and not invalid else SPEC_TTL
        retry = now + max(minimum, int(getattr(exc, "retry_after", minimum)))
    try:
        with Session.begin() as session:
            state = session.get(ForexInstrumentState, (workspace_id, symbol))
            if state is not None:
                state.checked_at, state.error, state.retry_at = now, error, retry
                if snapshot is not None:
                    state.snapshot = snapshot
    except Exception:
        pass
    if blocked:
        raise blocked

def spec_summary(session, now=None, symbol="XAUUSD", *, workspace_id=WORKSPACE):
    now = int(time.time()) if now is None else now
    try:
        state = session.get(ForexInstrumentState, (workspace_id, symbol))
    except Exception:
        return {
            "status": "unavailable",
            "checked_at": None,
            "error": "Chưa áp dụng migration 0012",
            "profile": None,
        }
    profile = state.snapshot if state else None
    return {
        "status": "unavailable" if not profile else "stale"
        if state.error or not 0 <= now - profile["observed_at"] < SPEC_TTL else "partial",
        "checked_at": state.checked_at if state else None,
        "error": state.error if state else None, "profile": profile,
    }

def lot_size(units, profile):
    contract = Decimal(profile["contract_size"])
    step = Decimal(profile["volume_step"])
    lots = min(Decimal(str(units)) / contract, Decimal(profile["volume_max"]))
    lots = (lots / step).to_integral_value(rounding=ROUND_FLOOR) * step
    if lots < Decimal(profile["volume_min"]):
        return None
    return float(lots * contract), float(lots)
