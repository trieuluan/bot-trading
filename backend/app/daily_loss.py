"""Persistent daily-loss evaluator; callers supply authoritative net equity snapshots."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

from .db import Session
from .risk_halt import latch_halt


def evaluate_daily_loss(*, venue, account, opening_equity, opening_at, equity, equity_at, now=None, limit=0.05):
    """Evaluate net equity, including realized/unrealized P&L and all costs.

    Opening snapshot must be exactly UTC midnight. Current snapshot must be at
    most 30 seconds old. Missing/invalid data latches HALT. This function owns
    its transaction so HALT survives an entry transaction rollback.
    """
    now = now or datetime.now(timezone.utc)
    try:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        now = now.astimezone(timezone.utc)
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    except (AttributeError, TypeError, ValueError):
        with Session.begin() as session:
            latch_halt(session, "daily loss clock unavailable")
        return False
    try:
        start = Decimal(str(opening_equity))
        current = Decimal(str(equity))
        valid = (start.is_finite() and start > 0 and current.is_finite()
                 and opening_at.tzinfo is not None and opening_at.utcoffset() is not None
                 and opening_at.astimezone(timezone.utc) == midnight
                 and equity_at.tzinfo is not None and equity_at.utcoffset() is not None
                 and timedelta(0) <= now - equity_at.astimezone(timezone.utc) <= timedelta(seconds=30))
    except (AttributeError, TypeError, ValueError, InvalidOperation):
        valid = False

    with Session.begin() as session:
        # All evaluators and entry guards serialize on this singleton first.
        state = session.execute(text("SELECT halted FROM risk_halt_state WHERE id = 1 FOR UPDATE")
                                if session.bind.dialect.name == "postgresql" else
                                text("SELECT halted FROM risk_halt_state WHERE id = 1")).scalar_one_or_none()
        if state is None:
            raise RuntimeError("Risk HALT state unavailable")
        if not valid:
            latch_halt(session, "daily loss equity unavailable or stale")
            return False
        day = midnight.date().isoformat()
        key = {"venue": venue, "account": account, "day": day}
        row = session.execute(text("SELECT opening_equity FROM daily_loss_baselines "
                                   "WHERE venue = :venue AND account = :account AND utc_day = :day"), key).scalar_one_or_none()
        if row is None:
            session.execute(text("INSERT INTO daily_loss_baselines (venue, account, utc_day, opening_equity) "
                                 "VALUES (:venue, :account, :day, :equity)"), {**key, "equity": str(start)})
        elif Decimal(str(row)) != start:
            latch_halt(session, "daily loss opening equity mismatch")
            return False
        if current <= start * (1 - Decimal(str(limit))):
            latch_halt(session, "daily loss limit reached")
            return False
        return not bool(state)
