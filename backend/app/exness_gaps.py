"""Bounded API rechecks; empty responses are evidence of absent bars, not proof of closure."""

import time

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import ForexGapAudit, Session, WorkspaceCandle, WorkspaceFeedState
from .exness import ExnessError
from .exness_feed import (
    WORKSPACE,
    normalize_rows,
    record_connection_failure,
    require_matching_workspace,
)
from .exness_sessions import _closed_bucket, regular_session_gap


def recheck_gap(api, now=None, symbol="XAUUSD", *, workspace_id=WORKSPACE):
    require_matching_workspace(api, workspace_id)
    now = int(time.time()) if now is None else now
    with Session() as session:
        stamps = session.scalars(select(WorkspaceCandle.time).where(
            WorkspaceCandle.workspace_id == workspace_id, WorkspaceCandle.symbol == symbol,
            WorkspaceCandle.timeframe == "15m", WorkspaceCandle.price_type == "bid",
            WorkspaceCandle.time + 900 <= now,
        ).order_by(WorkspaceCandle.time)).all()
        candidate = next(((after, before) for after, before in zip(stamps, stamps[1:])
                          if before - after > 900 and not regular_session_gap(after, before, symbol=symbol)
                          and ((audit := session.get(ForexGapAudit, (workspace_id, symbol, after, before))) is None
                               or audit.retry_at <= now)), None)
    if candidate is None:
        return {"status": "current"}
    after, before = candidate
    start = after + 900
    end = min(before, start + api.candle_limit * 900)
    snapshot = {"after": after, "before": before, "queried_from": start, "queried_to": end}
    entries = []
    retry_at = now + 86400
    try:
        raw = api.candles(symbol, "M15", start, end, now=now)
        if len(raw) > api.candle_limit:
            raise ExnessError("Candle response exceeds cap")
        entries = normalize_rows(raw, "15m", start, end, symbol, workspace_id=workspace_id)
        snapshot.update(status="backfilled" if entries else "no_bars_returned", m15_bars=len(entries) // 2)
        if not entries and (end - start) // 60 <= api.candle_limit:
            minute_rows = api.candles(symbol, "M1", start, end, now=now)
            if len(minute_rows) > api.candle_limit:
                raise ExnessError("Minute response exceeds cap")
            snapshot["m1_bars"] = len(minute_rows)
            if minute_rows:
                snapshot["status"] = "inconsistent_timeframes"
        if end < before:
            snapshot["status"] = "partial_check"
    except ExnessError as exc:
        entries = []
        snapshot["status"] = "api_error"
        retry_at = now + max(60, exc.retry_after)
        if exc.rate_limited:
            record_connection_failure(exc.retry_after, workspace_id=workspace_id)
    with Session.begin() as session:
        insert = sqlite_insert if session.bind.dialect.name == "sqlite" else postgres_insert
        for offset in range(0, len(entries), 500):
            statement = insert(WorkspaceCandle).values(entries[offset:offset + 500])
            session.execute(statement.on_conflict_do_nothing())
        audit = session.get(ForexGapAudit, (workspace_id, symbol, after, before))
        if audit is None:
            audit = ForexGapAudit(workspace_id=workspace_id, symbol=symbol, after=after, before=before)
            session.add(audit)
        audit.checked_at, audit.retry_at, audit.snapshot = now, retry_at, snapshot
    return snapshot


def gap_audits(session, symbol="XAUUSD", *, workspace_id=WORKSPACE):
    return [{**row.snapshot, "checked_at": row.checked_at, "retry_at": row.retry_at}
            for row in session.scalars(select(ForexGapAudit).where(
                ForexGapAudit.workspace_id == workspace_id, ForexGapAudit.symbol == symbol,
            ).order_by(ForexGapAudit.after.desc()).limit(100))]


def recheck_h4_gaps(api, now=None, symbol="XAUUSD", max_checks=3, *, workspace_id=WORKSPACE):
    """Recheck non-regular H4 gaps against Exness historical H4/M15 candles."""
    require_matching_workspace(api, workspace_id)
    now = int(time.time()) if now is None else int(now)
    if getattr(api, "candles", None) is None or max_checks <= 0:
        return []
    with Session() as session:
        feed = session.get(WorkspaceFeedState, (workspace_id, symbol, "4h"))
        upper = min(now, feed.checked_until) if (feed is not None and feed.checked_until is not None) else now
        stamps = session.scalars(select(WorkspaceCandle.time).where(
            WorkspaceCandle.workspace_id == workspace_id, WorkspaceCandle.symbol == symbol,
            WorkspaceCandle.timeframe == "4h", WorkspaceCandle.price_type == "bid",
            WorkspaceCandle.time + 14400 <= upper,
        ).order_by(WorkspaceCandle.time)).all()
        candidates = []
        for after, before in reversed(list(zip(stamps, stamps[1:]))):
            if before - after <= 14400 or regular_session_gap(after, before, step=14400, symbol=symbol):
                continue
            audit = session.get(ForexGapAudit, (workspace_id, symbol, after, before))
            if audit is not None:
                status = (audit.snapshot or {}).get("status")
                if status == "no_bars_returned" or audit.retry_at > now:
                    continue
            candidates.append((after, before))
            if len(candidates) >= max_checks:
                break
    results = []
    limit = int(getattr(api, "candle_limit", 1000))
    for after, before in candidates:
        start = after + 14400
        end = min(before, start + limit * 14400)
        snapshot = {"frame": "4h", "after": after, "before": before, "queried_from": start, "queried_to": end}
        entries = []
        retry_at = now + 30 * 86400
        rate_exc = None
        try:
            raw_h4 = api.candles(symbol, "H4", start, end, now=now)
            if len(raw_h4) > limit:
                raise ExnessError("Candle response exceeds cap")
            h4_entries = normalize_rows(raw_h4, "4h", start, end, symbol, workspace_id=workspace_id)
            if h4_entries:
                entries.extend(h4_entries)
                snapshot.update(status="backfilled", h4_bars=len(h4_entries) // 2)
                retry_at = now + 300
            elif end < before:
                snapshot.update(status="partial_check", h4_bars=0)
                retry_at = now + 300
            else:
                uncertain = [t for t in range(start, end, 14400) if not _closed_bucket(t, 14400, symbol)]
                if not uncertain:
                    snapshot.update(status="no_bars_returned", h4_bars=0, m15_bars=0)
                else:
                    m15_start, m15_end = uncertain[0], uncertain[-1] + 14400
                    if (m15_end - m15_start) // 900 <= limit:
                        raw_m15 = api.candles(symbol, "M15", m15_start, m15_end, now=now)
                        if len(raw_m15) > limit:
                            raise ExnessError("M15 response exceeds cap")
                        m15_entries = normalize_rows(raw_m15, "15m", m15_start, m15_end, symbol, workspace_id=workspace_id)
                        snapshot["m15_bars"] = len(m15_entries) // 2
                        if m15_entries:
                            entries.extend(m15_entries)
                            snapshot.update(status="inconsistent_timeframes", h4_bars=0)
                            retry_at = now + 3600
                        else:
                            snapshot.update(status="no_bars_returned", h4_bars=0)
                    else:
                        snapshot.update(status="partial_check", h4_bars=0)
                        retry_at = now + 3600
        except ExnessError as exc:
            entries = []
            snapshot["status"] = "api_error"
            retry_at = now + max(60, exc.retry_after)
            if exc.rate_limited or getattr(exc, "account_blocked", False):
                rate_exc = exc
        with Session.begin() as session:
            insert = sqlite_insert if session.bind.dialect.name == "sqlite" else postgres_insert
            for offset in range(0, len(entries), 500):
                statement = insert(WorkspaceCandle).values(entries[offset:offset + 500])
                session.execute(statement.on_conflict_do_nothing())
            audit = session.get(ForexGapAudit, (workspace_id, symbol, after, before))
            if audit is None:
                audit = ForexGapAudit(workspace_id=workspace_id, symbol=symbol, after=after, before=before)
                session.add(audit)
            audit.checked_at, audit.retry_at, audit.snapshot = now, retry_at, snapshot
        results.append(snapshot)
        if rate_exc is not None:
            raise rate_exc
    return results


def verified_closed_intervals(symbol="XAUUSD", workspace_id=WORKSPACE):
    """Coalesced broker-verified [queried_from, queried_to) intervals with no bars returned."""
    with Session() as session:
        feed = session.get(WorkspaceFeedState, (workspace_id, symbol, "4h"))
        max_verified = feed.checked_until if (feed is not None and feed.checked_until is not None) else None
        rows = session.scalars(select(ForexGapAudit).where(
            ForexGapAudit.workspace_id == workspace_id, ForexGapAudit.symbol == symbol,
        )).all()
    raw = []
    for row in rows:
        snap = row.snapshot
        if not isinstance(snap, dict) or snap.get("status") != "no_bars_returned":
            continue
        lo, hi = snap.get("queried_from"), snap.get("queried_to")
        if type(lo) is int and type(hi) is int and 0 <= lo < hi and (max_verified is None or hi <= max_verified):
            raw.append((lo, hi))
    if not raw:
        return []
    raw.sort()
    merged = [raw[0]]
    for lo, hi in raw[1:]:
        if lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def is_verified_h4_gap(after, before, symbol="XAUUSD", verified_intervals=None, *, workspace_id=WORKSPACE):
    """True when every missing H4 bucket in (after, before) is scheduled closure or broker-verified empty."""
    if regular_session_gap(after, before, step=14400, symbol=symbol):
        return True
    if after % 14400 or before % 14400 or before - after <= 14400:
        return False
    intervals = verified_closed_intervals(symbol, workspace_id=workspace_id) if verified_intervals is None else verified_intervals
    if not intervals:
        return False
    return all(
        _closed_bucket(t, 14400, symbol) or any(lo <= t and t + 14400 <= hi for lo, hi in intervals)
        for t in range(after + 14400, before, 14400)
    )
