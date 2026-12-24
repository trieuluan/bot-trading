"""Persist manual close requests; the runner alone performs broker operations."""
import os
import time
import uuid
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from . import db, runner
from .exness_mode import demo_account_id, live_account_id

router = APIRouter(prefix="/api/orders", tags=["orders"])


@contextmanager
def locked_position(position_id):
    if not os.getenv("APP_PASSWORD"):
        raise HTTPException(503, "Authentication is required")
    with db.Session() as session:
        position = session.get(db.RunnerPosition, position_id)
        if position is None:
            raise HTTPException(404, "Runner position not found")
        account = position.account
    with runner._locked(account) as conn:
        position = conn.execute(select(runner.POS).where(runner.POS.c.id == position_id)).mappings().first()
        if position is None or position["account"] != account:
            raise HTTPException(404, "Runner position not found")
        plan = dict(position["execution_plan"] or {})
        if position["venue"] == "exness":
            if (plan.get("entry_environment") == "forex_live" or account == live_account_id()
                    or not demo_account_id() or account != demo_account_id()):
                raise HTTPException(403, "Only Exness Demo is supported")
        elif position["venue"] != "mexc" or account != "mexc_paper":
            raise HTTPException(403, "Only paper positions are supported")
        yield conn, position, plan


class RetryConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=1, max_length=128)


@router.post("/runner/{position_id}/close")
def request_close(position_id: str):
    with locked_position(position_id) as (conn, position, plan):
        if position["status"] not in ("open", "closing"):
            raise HTTPException(409, "Position is not open")
        existing = plan.get("manual_close_request")
        if existing:
            return existing
        if position["status"] != "open":
            raise HTTPException(409, "Position already closing")
        request = {"requested_at": int(time.time())}
        plan["manual_close_request"] = request
        conn.execute(update(runner.POS).where(runner.POS.c.id == position_id).values(execution_plan=plan))
        return request


@router.post("/runner/{position_id}/recheck")
def request_recheck(position_id: str):
    with locked_position(position_id) as (conn, position, plan):
        if position["venue"] != "exness" or position["status"] != "closing":
            raise HTTPException(409, "Position is not awaiting Exness")
        if (plan.get("manual_retry") or {}).get("pending_ids"):
            raise HTTPException(409, "Retry already authorized")
        check = plan.get("manual_recheck") or {}
        if check.get("state") != "pending":
            check = {"state": "pending", "request_id": str(uuid.uuid4()), "requested_at": int(time.time())}
            plan["manual_recheck"] = check
            conn.execute(update(runner.POS).where(runner.POS.c.id == position_id).values(execution_plan=plan))
        return check


@router.post("/runner/{position_id}/retry")
def confirm_retry(position_id: str, payload: RetryConfirmation):
    with locked_position(position_id) as (conn, position, plan):
        check = plan.get("manual_recheck") or {}
        if (position["venue"] != "exness" or position["status"] != "closing"
                or check.get("state") != "open" or check.get("token") != payload.token
                or not check.get("open_ids") or time.time() - check.get("checked_at", 0) > 60
                or check.get("attempt_tokens") != (plan.get("close_attempt_tokens") or {})):
            raise HTTPException(409, "Check expired or position changed")
        plan["manual_retry"] = {"token": payload.token, "open_ids": check["open_ids"],
                                "open_volumes": check["open_volumes"], "pending_ids": check["open_ids"],
                                "attempt_tokens": check["attempt_tokens"]}
        plan["manual_recheck"] = {**check, "state": "used"}
        conn.execute(update(runner.POS).where(runner.POS.c.id == position_id).values(execution_plan=plan))
        return {"accepted": True}
