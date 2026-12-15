"""DB entry switches per environment + two-step API. Stop only blocks NEW entries: SL/TP, protective exits
and reconciliation never consult this module. HALT is separate and always wins (see risk_halt)."""
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from . import risk_caps
from .app_auth import COOKIE
from .db import (
    RiskCapEpoch,
    RiskCapEpochRuntime,
    RiskHaltState,
    RuntimeControl,
    RuntimeControlAudit,
    RuntimeControlChallenge,
    Session,
)

ENVIRONMENTS = ("futures_paper", "forex_demo", "forex_live")
FOREX_MUTEX = {"forex_demo": "forex_live", "forex_live": "forex_demo"}
CHALLENGE_TTL = 300

router = APIRouter(prefix="/api/controls", tags=["controls"])


def entries_open(environment, session=None):
    """True only when the row says enabled+open. Any read error or missing row => False (fail closed)."""
    try:
        if session is None:
            with Session() as own:
                return entries_open(environment, own)
        row = session.get(RuntimeControl, environment)
        return bool(row and row.enabled and row.mode == "open")
    except Exception:
        return False


def require_entry_switch(session, environment):
    session.get(RuntimeControl, environment, with_for_update=True, populate_existing=True)
    if not entries_open(environment, session):
        raise RuntimeError(f"Runtime switch off or unavailable: {environment}")


def exness_environment(session=None):
    from .exness_mode import active_exness_environment

    return active_exness_environment(session)


def _principal(request):
    return "session:" + hashlib.sha256(request.cookies.get(COOKIE, "").encode()).hexdigest()[:16]


def _view(row):
    return {"environment": row.environment, "enabled": row.enabled, "mode": row.mode,
            "changed_by": row.changed_by, "changed_at": row.changed_at.isoformat() if row.changed_at else None,
            "reason": row.reason}


@router.get("")
def list_controls():
    from .exness_mode import demo_account_id, live_account_id
    from .portfolio_analytics import read_account_capitals

    with Session() as session:
        rows = {r.environment: r for r in session.scalars(select(RuntimeControl))}
        halt = session.get(RiskHaltState, 1)
        active_fx = exness_environment(session)
        account_capitals = read_account_capitals(session)
    items = [_view(rows[e]) if e in rows else
             {"environment": e, "enabled": False, "mode": "manage_only", "changed_by": None,
              "changed_at": None, "reason": "missing row: treated as off"} for e in ENVIRONMENTS]
    return {
        "controls": items,
        "halt": {"latched": True if halt is None else halt.halted, "reason": halt.reason if halt else "state unavailable"},
        "active_forex_environment": active_fx,
        "forex_accounts": {"forex_demo": demo_account_id() or None, "forex_live": live_account_id() or None},
        "account_capitals": account_capitals,
    }


class ControlAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str | None = Field(default=None, min_length=1, max_length=256)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=64)
    confirm_environment: str | None = Field(default=None, max_length=20)  # Live start: retype the name
    reason: str | None = Field(default=None, max_length=200)


def _aware(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _apply(environment, action: Literal["start", "stop"], payload: ControlAction, request: Request):
    if environment not in ENVIRONMENTS:
        raise HTTPException(404, "Unknown environment")
    if not os.getenv("APP_PASSWORD"):
        raise HTTPException(503, "Runtime controls require configured authentication")
    principal, now = _principal(request), datetime.now(timezone.utc)
    auto_stopped = None
    active_fx = None
    with Session.begin() as session:
        if payload.confirmation_token is None:
            token = secrets.token_urlsafe(32)
            session.add(RuntimeControlChallenge(
                token_hash=hashlib.sha256(token.encode()).hexdigest(), environment=environment, action=action,
                principal=principal, expires_at=now + timedelta(seconds=CHALLENGE_TTL), consumed=False))
            will_auto_stop = None
            if environment in FOREX_MUTEX and action == "start":
                peer = session.get(RuntimeControl, FOREX_MUTEX[environment])
                if peer and peer.enabled and peer.mode == "open":
                    will_auto_stop = FOREX_MUTEX[environment]
            return {"confirmation_required": True, "confirmation_token": token, "expires_in_seconds": CHALLENGE_TTL,
                    "requires_typed_environment": environment == "forex_live" and action == "start",
                    "will_auto_stop": will_auto_stop}
        if not payload.idempotency_key:
            raise HTTPException(422, "idempotency_key required")
        done = session.scalar(select(RuntimeControlAudit).where(
            RuntimeControlAudit.idempotency_key == payload.idempotency_key))
        if done is not None:
            if (done.environment, done.action, done.principal) != (environment, action, principal):
                raise HTTPException(409, "Idempotency key already used for another request")
            return {"confirmation_required": False, "replayed": True, "environment": environment,
                    "enabled": done.now_enabled, "active_forex_environment": exness_environment(session)}
        if environment == "forex_live" and action == "start" and not hmac.compare_digest(
                (payload.confirm_environment or "").encode(), environment.encode()):
            raise HTTPException(422, "Type the environment name to enable Live")
        digest = hashlib.sha256(payload.confirmation_token.encode()).hexdigest()
        challenge = session.scalar(select(RuntimeControlChallenge).where(
            RuntimeControlChallenge.token_hash == digest).with_for_update())
        if (challenge is None or challenge.consumed or (challenge.environment, challenge.action, challenge.principal)
                != (environment, action, principal) or _aware(challenge.expires_at) <= now):
            raise HTTPException(409, "Invalid, used or expired confirmation token")
        challenge.consumed = True
        if environment in FOREX_MUTEX and action == "start":
            locked_rows = list(
                session.scalars(
                    select(RuntimeControl)
                    .where(RuntimeControl.environment.in_(("forex_demo", "forex_live")))
                    .order_by(RuntimeControl.environment)
                    .with_for_update()
                )
            )
            rows_by_env = {r.environment: r for r in locked_rows}
            row = rows_by_env.get(environment)
            peer = rows_by_env.get(FOREX_MUTEX[environment])
        else:
            row = session.scalar(select(RuntimeControl).where(RuntimeControl.environment == environment).with_for_update())
            peer = None
        if row is None:
            raise HTTPException(503, "Runtime control row missing; run migrations")
        was, enabled = row.enabled and row.mode == "open", action == "start"
        row.enabled, row.mode = enabled, "open" if enabled else "manage_only"
        row.changed_by, row.changed_at, row.reason = principal, now, payload.reason
        halt = session.get(RiskHaltState, 1)
        session.add(RuntimeControlAudit(
            at=now, environment=environment, action=action, principal=principal,
            idempotency_key=payload.idempotency_key, token_hash=digest, was_enabled=was, now_enabled=enabled,
            halted=None if halt is None else halt.halted, reason=payload.reason))
        if peer is not None and (peer.enabled or peer.mode == "open"):
            peer_was = bool(peer.enabled and peer.mode == "open")
            auto_reason = f"Tự động tắt khi bật {environment}"
            peer.enabled, peer.mode = False, "manage_only"
            peer.changed_by, peer.changed_at, peer.reason = principal, now, auto_reason
            session.add(RuntimeControlAudit(
                at=now, environment=peer.environment, action="stop", principal=principal,
                idempotency_key=f"{payload.idempotency_key[:57]}:auto", token_hash=digest,
                was_enabled=peer_was, now_enabled=False,
                halted=None if halt is None else halt.halted, reason=auto_reason))
            auto_stopped = peer.environment
        session.flush()
        active_fx = exness_environment(session)
        # Start never clears the HALT latch; entries stay blocked until a manual rearm.
        result = {"confirmation_required": False, "environment": environment, "enabled": enabled,
                  "halted": True if halt is None else halt.halted, "auto_stopped": auto_stopped,
                  "active_forex_environment": active_fx}
    if environment in FOREX_MUTEX:
        try:
            from .exness_quotes import quotes

            quotes.notify_mode_changed()
        except Exception:
            pass
    return result


@router.post("/{environment}/start")
def start(environment: str, payload: ControlAction, request: Request):
    return _apply(environment, "start", payload, request)


@router.post("/{environment}/stop")
def stop(environment: str, payload: ControlAction, request: Request):
    return _apply(environment, "stop", payload, request)


# --- per-environment risk caps (UI1 + multi-env): epochs are append-only; edit only while target env is OFF ---
CAPS_ENV = "futures_paper"
CAPS_ENVS = risk_caps.CAPS_ENVIRONMENTS


def _validate_caps_env(environment: str) -> str:
    if environment not in CAPS_ENVS:
        raise HTTPException(404, f"Unknown risk cap environment: {environment}")
    return environment


class CapsAction(ControlAction):
    risk_per_trade: float
    risk_per_pair: float
    risk_total: float
    beta_max: int
    gross_max: float
    daily_loss: float
    daily_loss_mode: str
    confirm_above_default: bool = False
    revert_to_epoch: int | None = None  # informational; the caps above are what is stored

def _epoch_view(e, run_seconds=0):
    return {"id": e.id, "environment": e.environment, "created_at": e.created_at.isoformat(),
            "created_by": e.created_by, "reason": e.reason,
            "caps": risk_caps.as_dict(risk_caps.from_row(e)), "above_default": e.above_default,
            "prev_epoch_id": e.prev_epoch_id, "run_seconds": run_seconds,
            "spec_hash_at_create": e.spec_hash_at_create}

def current_epoch(session, environment: str = CAPS_ENV):
    return session.scalar(
        select(RiskCapEpoch)
        .where(RiskCapEpoch.environment == environment)
        .order_by(RiskCapEpoch.id.desc())
        .limit(1)
    )

def run_seconds_by_epoch(session):
    out = {}
    for r in session.scalars(select(RiskCapEpochRuntime)):
        out[r.epoch_id] = out.get(r.epoch_id, 0) + max(0, r.ended_at - r.started_at)
    return out


def _get_caps_for_env(environment: str):
    env = _validate_caps_env(environment)
    with Session() as session:
        runs = run_seconds_by_epoch(session)
        epochs = list(
            session.scalars(
                select(RiskCapEpoch)
                .where(RiskCapEpoch.environment == env)
                .order_by(RiskCapEpoch.id.desc())
            )
        )
        row = session.get(RuntimeControl, env)
        if not epochs:
            raise HTTPException(503, f"Risk cap epoch missing for {env}; run migrations")
        return {
            "environment": env,
            "defaults": risk_caps.as_dict(risk_caps.defaults_for(env)),
            "current": _epoch_view(epochs[0], runs.get(epochs[0].id, 0)),
            "history": [_epoch_view(e, runs.get(e.id, 0)) for e in epochs],
            "locked": True if row is None else bool(row.enabled),
        }  # missing row => locked (fail closed)


@router.get("/{environment}/caps")
def get_caps(environment: str):
    return _get_caps_for_env(environment)


def study_hash():
    """Study identity (NO caps/epochs, UI1): plugin params, universe, timeframes, first start_at, commit code.

    Stored once per epoch (`spec_hash_at_create`); scripts/fwd1_report warns when it moves."""
    import subprocess

    from bot.runner_worker import FWD1_CONFIGS, FWD1_TIMEFRAMES, study_spec_inputs
    spec = study_spec_inputs()
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, timeout=5).strip()
    except Exception:
        commit = "unknown"
    return risk_caps.study_spec_hash(configs=FWD1_CONFIGS, universe="MEXC 10 perp, 4 plugins, shared wallet",
                                     timeframes=FWD1_TIMEFRAMES, start_at=spec["start_at"], commit=commit)

def _payload_hash(p: CapsAction, environment: str = CAPS_ENV):
    body = "|".join(repr(x) for x in (environment, p.risk_per_trade, p.risk_per_pair, p.risk_total, p.beta_max,
                                      p.gross_max, p.daily_loss, p.daily_loss_mode, p.reason))
    return hashlib.sha256(body.encode()).hexdigest()


def _set_caps_for_env(environment: str, payload: CapsAction, request: Request):
    env = _validate_caps_env(environment)
    if not os.getenv("APP_PASSWORD"):
        raise HTTPException(503, "Runtime controls require configured authentication")
    try:
        caps = risk_caps.validate_caps(risk_caps.RiskCaps(
            payload.risk_per_trade, payload.risk_per_pair, payload.risk_total, payload.beta_max,
            payload.gross_max, payload.daily_loss, payload.daily_loss_mode))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if env == "forex_live" and caps.daily_loss_mode != "halt":
        raise HTTPException(422, "Live requires daily-loss halt mode")
    above = risk_caps.above_default(caps, risk_caps.defaults_for(env))
    requires_typed = bool(above) or env == "forex_live"
    ph = _payload_hash(payload, env)
    principal, now = _principal(request), datetime.now(timezone.utc)
    with Session.begin() as session:
        # Same row lock as start/stop (_apply): enabling the bot and creating an epoch serialize here.
        row = session.scalar(select(RuntimeControl).where(RuntimeControl.environment == env).with_for_update())
        if row is None:
            raise HTTPException(503, "Runtime control row missing; run migrations")
        if payload.confirmation_token is None:
            if row.enabled:
                raise HTTPException(409, f"bot_running: stop {env} before editing caps")
            if not (payload.reason or "").strip():
                raise HTTPException(422, "reason required")
            token = secrets.token_urlsafe(32)
            session.add(RuntimeControlChallenge(
                token_hash=hashlib.sha256(token.encode()).hexdigest(), environment=env, action="set_caps",
                principal=principal, expires_at=now + timedelta(seconds=CHALLENGE_TTL), consumed=False,
                payload_hash=ph))
            return {"confirmation_required": True, "confirmation_token": token, "expires_in_seconds": CHALLENGE_TTL,
                    "above_default": above, "requires_typed_environment": requires_typed,
                    "current": _epoch_view(current_epoch(session, env))}
        if not payload.idempotency_key:
            raise HTTPException(422, "idempotency_key required")
        done = session.scalar(select(RiskCapEpoch).where(RiskCapEpoch.idempotency_key == payload.idempotency_key))
        if done is not None:  # replay before the running check: the epoch already exists
            if (done.created_by, done.payload_hash, done.environment) != (principal, ph, env):
                raise HTTPException(409, "Idempotency key already used for another request")
            return {"confirmation_required": False, "replayed": True, "epoch": _epoch_view(done)}
        if row.enabled:
            raise HTTPException(409, f"bot_running: stop {env} before editing caps")
        if requires_typed and (
            (above and not payload.confirm_above_default)
            or not hmac.compare_digest((payload.confirm_environment or "").encode(), env.encode())
        ):
            raise HTTPException(422, "Typed environment confirmation required for above-default or live risk caps")
        digest = hashlib.sha256(payload.confirmation_token.encode()).hexdigest()
        challenge = session.scalar(select(RuntimeControlChallenge).where(
            RuntimeControlChallenge.token_hash == digest).with_for_update())
        if (challenge is None or challenge.consumed or (challenge.environment, challenge.action, challenge.principal)
                != (env, "set_caps", principal) or _aware(challenge.expires_at) <= now
                or challenge.payload_hash != ph):
            raise HTTPException(409, "Invalid, used, expired or mismatched confirmation token")
        challenge.consumed = True
        prev = current_epoch(session, env)
        spec_hash = study_hash() if env == "futures_paper" else None
        epoch = RiskCapEpoch(
            environment=env,
            created_at=now,
            created_by=principal,
            reason=payload.reason,
            above_default=bool(above),
            prev_epoch_id=prev.id if prev else None,
            idempotency_key=payload.idempotency_key,
            token_hash=digest,
            payload_hash=ph,
            spec_hash_at_create=spec_hash,
            **risk_caps.as_dict(caps),
        )
        session.add(epoch)
        session.flush()
        return {"confirmation_required": False, "replayed": False, "epoch": _epoch_view(epoch)}


@router.post("/{environment}/caps")
def set_caps(environment: str, payload: CapsAction, request: Request):
    return _set_caps_for_env(environment, payload, request)
