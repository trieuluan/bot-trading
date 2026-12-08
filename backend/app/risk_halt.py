"""Persistent, fail-closed entry latch. Protective exits must not call the entry guard."""
import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from .db import RiskHaltChallenge, RiskHaltState, Session

router = APIRouter(prefix="/api/risk", tags=["risk"])
ADAPTERS = {name: "unverified" for name in ("mexc_paper", "exness_demo", "forex_shadow")}


def require_entries_allowed(session, environment=None):
    """Lock the singleton until the entry transaction ends; missing state fails closed.

    With `environment`, the DB runtime switch must also be on. HALT is checked first and always wins.
    """
    state = session.execute(select(RiskHaltState).where(RiskHaltState.id == 1).with_for_update()).scalar_one_or_none()
    if state is None or state.halted:
        raise RuntimeError("Risk HALT active or unavailable")
    if environment:
        from .runtime_controls import require_entry_switch
        require_entry_switch(session, environment)


def latch_halt(session, reason):
    """Set HALT inside the caller's transaction, including for daily-loss triggers."""
    state = session.execute(select(RiskHaltState).where(RiskHaltState.id == 1).with_for_update()).scalar_one_or_none()
    if state is None:
        raise RuntimeError("Risk HALT state unavailable")
    state.halted = True
    state.reason = reason
    state.updated_at = datetime.now(timezone.utc)
    state.version += 1


class RiskAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str | None = Field(default=None, min_length=1, max_length=256)
    reconciled: bool = False


def _action(action: Literal["halt", "rearm"], payload: RiskAction):
    if not os.getenv("APP_PASSWORD"):
        raise HTTPException(503, "Risk controls require configured authentication")
    now = datetime.now(timezone.utc)
    with Session.begin() as session:
        state = session.execute(select(RiskHaltState).where(RiskHaltState.id == 1).with_for_update()).scalar_one_or_none()
        if state is None:
            raise HTTPException(503, "Risk HALT state unavailable")
        if payload.confirmation_token is None:
            token = secrets.token_urlsafe(32)
            session.add(RiskHaltChallenge(token_hash=hashlib.sha256(token.encode()).hexdigest(), action=action,
                                          expires_at=now + timedelta(minutes=5), consumed=False,
                                          state_version=state.version))
            return {"confirmation_required": True, "confirmation_token": token, "expires_in_seconds": 300,
                    "halted": state.halted, "adapters": ADAPTERS}
        if action == "rearm" and not payload.reconciled:
            raise HTTPException(422, "Manual reconciliation confirmation required")
        token_hash = hashlib.sha256(payload.confirmation_token.encode()).hexdigest()
        challenge = session.execute(select(RiskHaltChallenge).where(RiskHaltChallenge.token_hash == token_hash)
                                    .with_for_update()).scalar_one_or_none()
        # A consumed token is idempotent only while the latch remains in the same resulting state.
        target = action == "halt"
        if challenge is None or challenge.action != action:
            raise HTTPException(409, "Invalid confirmation token")
        if challenge.consumed:
            if state.halted == target and state.version == challenge.state_version + 1:
                return {"confirmation_required": False, "halted": state.halted, "adapters": ADAPTERS}
            raise HTTPException(409, "Confirmation token already used")
        expires = challenge.expires_at.replace(tzinfo=timezone.utc) if challenge.expires_at.tzinfo is None else challenge.expires_at
        if expires <= now or challenge.state_version != state.version:
            raise HTTPException(409, "Confirmation expired or state changed")
        # Atomic compare-and-swap also serializes concurrent confirmations on SQLite.
        changed = session.execute(update(RiskHaltState).where(RiskHaltState.id == 1, RiskHaltState.version == state.version)
                                  .values(halted=target, reason="manual halt" if target else None,
                                          updated_at=now, version=RiskHaltState.version + 1))
        if changed.rowcount != 1:
            raise HTTPException(409, "Risk state changed")
        challenge.consumed = True
        return {"confirmation_required": False, "halted": target, "adapters": ADAPTERS}


@router.post("/halt-all")
def halt_all(payload: RiskAction):
    return _action("halt", payload)


@router.post("/rearm")
def rearm(payload: RiskAction):
    return _action("rearm", payload)
