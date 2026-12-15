"""Account and entry controls shared by the Forex API and its single worker.

Supports dynamic switching between Forex Demo and Forex Live directly from DB `runtime_controls`
with dual-account credentials in environment variables (no `.env` lock flags required).
"""

import os
from datetime import timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from . import risk_caps
from .db import RiskCapEpoch, RuntimeControl, Session
from .exness import ExnessError


def _aware(dt):
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def demo_account_id() -> str:
    return (os.getenv("EXNESS_DEMO_ACCOUNT_ID") or os.getenv("EXNESS_ACCOUNT_ID") or "").strip()


def live_account_id() -> str:
    explicit = os.getenv("EXNESS_LIVE_ACCOUNT_ID", "").strip()
    if explicit:
        return explicit
    if os.getenv("EXNESS_ENVIRONMENT", "").strip().lower() == "real":
        return os.getenv("EXNESS_ACCOUNT_ID", "").strip()
    return ""


def has_dual_credentials() -> bool:
    return bool(demo_account_id() and os.getenv("EXNESS_LIVE_ACCOUNT_ID", "").strip())


def active_exness_environment(session=None) -> str:
    """Resolve active Exness environment ('forex_demo' or 'forex_live') from runtime_controls."""
    env_override = os.getenv("EXNESS_ENVIRONMENT", "").strip().lower()
    legacy_single = env_override in ("demo", "real") and not has_dual_credentials()

    try:
        if session is None:
            with Session() as own:
                return active_exness_environment(own)
        demo_row = session.get(RuntimeControl, "forex_demo")
        live_row = session.get(RuntimeControl, "forex_live")
    except Exception:
        return "forex_live" if env_override == "real" else "forex_demo"

    demo_open = bool(demo_row and demo_row.enabled and demo_row.mode == "open")
    live_open = bool(live_row and live_row.enabled and live_row.mode == "open")

    if legacy_single:
        if env_override == "real":
            if demo_open and not live_open and getattr(demo_row, "changed_by", "") not in ("migration", ""):
                return "forex_demo"
            return "forex_live"
        if live_open and not demo_open and getattr(live_row, "changed_by", "") not in ("migration", ""):
            return "forex_live"
        return "forex_demo"

    if live_open and not demo_open:
        return "forex_live"
    if demo_open and not live_open:
        return "forex_demo"

    # When both are manage_only / stopped, stay attached to whichever Forex env was operated last
    # so open positions keep protective SL/TP management on the right broker account.
    if live_row and getattr(live_row, "changed_by", "") not in ("migration", ""):
        demo_touched = bool(demo_row and getattr(demo_row, "changed_by", "") not in ("migration", ""))
        if not demo_touched or (
            live_row.changed_at is not None
            and demo_row is not None
            and demo_row.changed_at is not None
            and _aware(live_row.changed_at) >= _aware(demo_row.changed_at)
        ):
            return "forex_live"
    return "forex_demo"


def active_mode(session=None) -> str:
    return "real" if active_exness_environment(session) == "forex_live" else "demo"


def live_mode(session=None) -> bool:
    return active_mode(session) == "real"


def active_account_id(mode: str | None = None) -> str:
    m = mode or active_mode()
    return live_account_id() if m == "real" else demo_account_id()


def active_credentials(mode: str | None = None) -> tuple[str, str, str, str]:
    """Return (api_key, private_key, account_id, base_url) for 'demo' or 'real'."""
    m = mode or active_mode()
    default_base = (os.getenv("EXNESS_API_BASE_URL") or "https://api.exness.com").strip()
    if m == "real" and os.getenv("EXNESS_LIVE_ACCOUNT_ID", "").strip():
        return (
            os.getenv("EXNESS_LIVE_API_KEY", "").strip(),
            os.getenv("EXNESS_LIVE_PRIVATE_KEY", "").strip(),
            os.getenv("EXNESS_LIVE_ACCOUNT_ID", "").strip(),
            (os.getenv("EXNESS_LIVE_API_BASE_URL") or default_base).strip(),
        )
    if m == "real":
        return (
            os.getenv("EXNESS_API_KEY", "").strip(),
            os.getenv("EXNESS_PRIVATE_KEY", "").strip(),
            os.getenv("EXNESS_ACCOUNT_ID", "").strip(),
            default_base,
        )
    return (
        (os.getenv("EXNESS_DEMO_API_KEY") or os.getenv("EXNESS_API_KEY") or "").strip(),
        (os.getenv("EXNESS_DEMO_PRIVATE_KEY") or os.getenv("EXNESS_PRIVATE_KEY") or "").strip(),
        demo_account_id(),
        (os.getenv("EXNESS_DEMO_API_BASE_URL") or default_base).strip(),
    )


def data_enabled() -> bool:
    flag = os.getenv("EXNESS_DATA_ENABLED", "").strip().lower()
    if flag == "false":
        return False
    if flag == "true":
        return True
    demo_ok = all(active_credentials("demo")[:3])
    live_ok = all(active_credentials("real")[:3])
    return bool(demo_ok or live_ok)


def execution_configured():
    """Management plane (reconcile, SL/TP, protective exits). Live always manages; Demo needs credentials."""
    if live_mode():
        return True
    if os.getenv("EXNESS_DEMO_EXECUTION_ENABLED", "").strip().lower() == "false":
        return False
    return bool(demo_account_id())


def opening_configured():
    """New entries: DB runtime switch (fail closed), plus auth and risk limits for Live."""
    from .runtime_controls import entries_open

    env_name = active_exness_environment()
    if not execution_configured() or not entries_open(env_name):
        return False
    if not live_mode():
        return True
    if not os.getenv("APP_PASSWORD", "").strip():
        return False
    try:
        live_risk_limits()
    except ExnessError:
        return False
    return True


def verify_live_account(api, *, manage_only=False):
    if (not manage_only and not live_mode()) or api.account_id != active_account_id("real"):
        raise ExnessError("Live Exness account not configured")
    account = api.account()
    settings = account.get("settings")
    if (
        account.get("is_demo") is not False
        or str(account.get("account_id")) != api.account_id
        or not isinstance(settings, dict)
        or settings.get("currency") != "USD"
    ):
        raise ExnessError("Execution requires a broker-verified matching real USD account")
    return account


def live_risk_limits():
    names = ("EXNESS_LIVE_RISK_PER_SETUP_PCT", "EXNESS_LIVE_MAX_TOTAL_RISK_PCT", "EXNESS_LIVE_MAX_DAILY_DRAWDOWN_PCT")
    raw = [os.getenv(name, "").strip() for name in names]
    if all(v == "" for v in raw):
        try:
            with Session() as session:
                ep = session.scalar(
                    select(RiskCapEpoch)
                    .where(RiskCapEpoch.environment == "forex_live")
                    .order_by(RiskCapEpoch.id.desc())
                    .limit(1)
                )
                caps = risk_caps.from_row(ep) if ep else risk_caps.defaults_for("forex_live")
        except Exception:
            caps = risk_caps.defaults_for("forex_live")
        return (
            Decimal(str(round(caps.risk_per_trade * 100, 4))),
            Decimal(str(round(caps.risk_total * 100, 4))),
            Decimal(str(round(caps.daily_loss * 100, 4))),
        )
    try:
        setup, total, daily = (Decimal(v) for v in raw)
        if all(value.is_finite() for value in (setup, total, daily)) and 0 < setup <= total < 100 and 0 < daily < 100:
            return setup, total, daily
    except InvalidOperation:
        pass
    raise ExnessError("live_risk_limits_missing_or_invalid")
