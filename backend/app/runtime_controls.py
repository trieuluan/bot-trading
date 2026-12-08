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

from .app_auth import COOKIE
from .db import RiskHaltState, RuntimeControl, RuntimeControlAudit, RuntimeControlChallenge, Session

ENVIRONMENTS = ("futures_paper", "forex_demo", "forex_live")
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
    if not entries_open(environment, session):
        raise RuntimeError(f"Runtime switch off or unavailable: {environment}")


def exness_environment():
    return "forex_live" if os.getenv("EXNESS_ENVIRONMENT") == "real" else "forex_demo"


def _principal(request):
    return "session:" + hashlib.sha256(request.cookies.get(COOKIE, "").encode()).hexdigest()[:16]


def _view(row):
    return {"environment": row.environment, "enabled": row.enabled, "mode": row.mode,
            "changed_by": row.changed_by, "changed_at": row.changed_at.isoformat() if row.changed_at else None,
            "reason": row.reason}


@router.get("")
def list_controls():
    with Session() as session:
        rows = {r.environment: r for r in session.scalars(select(RuntimeControl))}
        halt = session.get(RiskHaltState, 1)
    items = [_view(rows[e]) if e in rows else
             {"environment": e, "enabled": False, "mode": "manage_only", "changed_by": None,
              "changed_at": None, "reason": "missing row: treated as off"} for e in ENVIRONMENTS]
    return {"controls": items, "halt": {"latched": True if halt is None else halt.halted,
                                        "reason": halt.reason if halt else "state unavailable"}}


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
    with Session.begin() as session:
        if payload.confirmation_token is None:
            token = secrets.token_urlsafe(32)
            session.add(RuntimeControlChallenge(
                token_hash=hashlib.sha256(token.encode()).hexdigest(), environment=environment, action=action,
                principal=principal, expires_at=now + timedelta(seconds=CHALLENGE_TTL), consumed=False))
            return {"confirmation_required": True, "confirmation_token": token, "expires_in_seconds": CHALLENGE_TTL,
                    "requires_typed_environment": environment == "forex_live" and action == "start"}
        if not payload.idempotency_key:
            raise HTTPException(422, "idempotency_key required")
        done = session.scalar(select(RuntimeControlAudit).where(
            RuntimeControlAudit.idempotency_key == payload.idempotency_key))
        if done is not None:
            if (done.environment, done.action, done.principal) != (environment, action, principal):
                raise HTTPException(409, "Idempotency key already used for another request")
            return {"confirmation_required": False, "replayed": True, "environment": environment,
                    "enabled": done.now_enabled}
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
        row = session.scalar(select(RuntimeControl).where(RuntimeControl.environment == environment).with_for_update())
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
        # Start never clears the HALT latch; entries stay blocked until a manual rearm.
        return {"confirmation_required": False, "environment": environment, "enabled": enabled,
                "halted": True if halt is None else halt.halted}


@router.post("/{environment}/start")
def start(environment: str, payload: ControlAction, request: Request):
    return _apply(environment, "start", payload, request)


@router.post("/{environment}/stop")
def stop(environment: str, payload: ControlAction, request: Request):
    return _apply(environment, "stop", payload, request)
