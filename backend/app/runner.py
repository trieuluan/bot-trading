"""Closed-candle (H4/D1, UTC) runner: exactly-once evaluation, reservations, stop/exit management.

Broker contract (injected, idempotent by key):
  find_order(key) -> None | {"broker_order_id", "stop_attached", "closed"?, "net_pnl"?}
  submit(key, symbol, side, size, stop, target) -> {"status": "accepted"|"rejected", "broker_order_id", "stop_attached"}
  close(key, symbol, side, size) -> {"net_pnl": float, "source": str}
Exceptions from the broker mean "unknown": reservations are kept (fail closed), never guessed.
Entries are gated by health, C6 (demo), daily loss, HALT and admission. Exits are never gated.
All writers of account exposure take the same account lock as risk_admission.admit.
"""
import hashlib
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import insert, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as OrmSession

from . import db, strategies
from .daily_loss import evaluate_daily_loss
from .db import (
    EquitySnapshot,
    EvaluationTrace,
    Event,
    RunnerEvaluation,
    RunnerHeartbeat,
    RunnerPosition,
)
from .evaluation_trace import label_closed_order, persist_evaluation
from .risk_admission import AdmissionRejected, Exposure, account_lock_key, admit
from .risk_halt import require_entries_allowed

TIMEFRAMES = (14400, 86400)
MODES = ("shadow", "paper", "demo")
POS = RunnerPosition.__table__
EV = RunnerEvaluation.__table__
ACTIVE = ("pending", "open", "closing")

def entry_environment(venue):
    """Runtime switch governing a runner venue (mexc = futures paper, anything else = Exness demo/live)."""
    from .runtime_controls import exness_environment
    return "futures_paper" if venue == "mexc" else exness_environment()

@contextmanager
def _locked(account):
    """Account-serialized transaction; same lock as risk_admission.admit."""
    with db.engine.connect() as conn:
        if conn.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        elif conn.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": account_lock_key(account)})
        else:
            raise RuntimeError("unsupported database locking")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

def _now(now):
    return int(time.time()) if now is None else int(now)

def _active(conn, account, symbol, strategy=None):
    """Active row on the pair; with `strategy`, only that plugin's own row."""
    q = select(POS).where(POS.c.account == account, POS.c.symbol == symbol, POS.c.status.in_(ACTIVE))
    if strategy is not None:
        q = q.where(POS.c.strategy == strategy)
    return conn.execute(q).mappings().first()

# --- exactly-once claim -------------------------------------------------------------------
def _claim(venue, account, symbol, strategy, timeframe, candle_close, now, lease):
    version = f"{strategy}@{strategies.discover()[strategy].version}"  # plugin versions alone can collide
    key = hashlib.sha256("|".join(map(str, (venue, account, symbol, version, timeframe, candle_close))).encode()).hexdigest()
    values = dict(venue=venue, account=account, symbol=symbol, strategy=strategy, strategy_version=version,
                  timeframe=timeframe, candle_close=candle_close)
    try:
        with db.Session.begin() as s:
            s.execute(insert(EV).values(id=str(uuid.uuid4()), idempotency_key=key, status="working", phase="start",
                                        lease_until=now + lease, **values))
    except IntegrityError:
        pass
    else:
        return _row(key)
    with db.Session.begin() as s:
        row = s.execute(select(EV).where(EV.c.idempotency_key == key)).mappings().one()
        if row["status"] == "done":
            return "duplicate"
        if row["lease_until"] > now:
            return "busy"
        # Restart/retry takeover: compare-and-swap so only one resumer wins.
        won = s.execute(update(EV).where(EV.c.id == row["id"], EV.c.lease_until == row["lease_until"])
                        .values(lease_until=now + lease)).rowcount
    return _row(key) if won == 1 else "busy"

def _row(key):
    with db.Session() as s:
        return dict(s.execute(select(EV).where(EV.c.idempotency_key == key)).mappings().one())

def _done(ev_id, outcome, position_id=None):
    with db.Session.begin() as s:
        s.execute(update(EV).where(EV.c.id == ev_id).values(status="done", outcome=outcome[:300]))

def _trace(conn, ev, evaluation, *, mode, features, blocked, order_id, would_block=None, planned=None):
    """Idempotent: the trace id is the outbox row id."""
    with OrmSession(bind=conn) as s:
        if s.get(EvaluationTrace, ev["id"]) is None:
            persist_evaluation(s, as_of=ev["candle_close"], market=ev["venue"], mode=mode, symbol=ev["symbol"],
                               evaluation=evaluation, features=features, strategy=ev["strategy"],
                               blocked_reason=blocked, would_block=would_block, planned=planned,
                               order_id=order_id, evaluation_id=ev["id"])
            s.flush()
            if ev.get("epoch_id") is not None:
                s.execute(update(EvaluationTrace).where(EvaluationTrace.id == ev["id"]).values(epoch_id=ev["epoch_id"]))

# --- entry gates ---------------------------------------------------------------------------
def snapshot_opening_equity(equity, sampled_at, source, tolerance=60):
    """Record the day's baseline only if sampled within `tolerance`s after 00:00 UTC; insert-once."""
    at = sampled_at.astimezone(timezone.utc)
    midnight = at.replace(hour=0, minute=0, second=0, microsecond=0)
    if not 0 <= (at - midnight).total_seconds() <= tolerance or not source:
        return False
    try:
        with db.Session.begin() as s:
            s.add(EquitySnapshot(utc_day=midnight.date().isoformat(), equity=str(equity),
                                 as_of=int(at.timestamp()), source=source))
    except IntegrityError:
        return False
    return True

def _daily_loss_blocker(equity, equity_at, now, limit=0.05):
    when = datetime.fromtimestamp(now, timezone.utc)
    midnight = when.replace(hour=0, minute=0, second=0, microsecond=0)
    with db.Session() as s:
        snap = s.get(EquitySnapshot, midnight.date().isoformat())
    if snap is None:
        return "daily loss opening equity unavailable"
    if not evaluate_daily_loss(opening_equity=snap.equity, opening_at=midnight, equity=equity,
                               equity_at=equity_at, now=when, limit=limit):
        return "daily loss or HALT blocks entries"
    return None

def observe_daily_loss(equity, now, limit=0.05, epoch_id=None):
    """Paper study: never latch HALT or block. Record `would_halt` (equity <= (1-limit) of the UTC-midnight baseline)
    or `daily_loss_nobase` (baseline missing) once per UTC day, with timestamp."""
    when = datetime.fromtimestamp(now, timezone.utc)
    day = when.date().isoformat()
    with db.Session.begin() as s:
        snap = s.get(EquitySnapshot, day)
        if snap is None:
            kind, msg = "daily_loss_nobase", f"{day} opening snapshot missing at={when.isoformat()}"
        elif float(equity) <= float(snap.equity) * (1 - limit):
            kind = "would_halt"
            msg = f"{day} at={when.isoformat()} equity={float(equity):.2f} opening={float(snap.equity):.2f}"
        else:
            return None
        if s.scalar(select(Event.id).where(Event.kind == kind, Event.message.like(f"{day} %")).limit(1)) is None:
            s.add(Event(kind=kind, message=msg[:500], epoch_id=epoch_id))
    return None

def find_gaps(candles, timeframe, candle_close):
    """Open times missing from the whole window up to `candle_close`; -1 marks misaligned/duplicate rows."""
    times = [c.time for c in candles]
    have = set(times)
    gaps = [t for t in range(times[0], candle_close, timeframe) if t not in have] if times else []
    if len(have) != len(times) or any(t % timeframe for t in times) or times != sorted(times):
        gaps.append(-1)
    return gaps

def check_health(*, now, timeframe, last_candle_close, quote_at, stop_capable, max_lag=120, max_quote_age=30):
    """Blocking issues for new entries; exits and stop management continue regardless."""
    issues = []
    expected = now // timeframe * timeframe
    if last_candle_close is None or (last_candle_close < expected and now - expected > max_lag):
        issues.append("candle_lag")
    if quote_at is None or now - quote_at > max_quote_age:
        issues.append("stale_quote")
    if not stop_capable:
        issues.append("stop_unmanaged")
    return issues

def heartbeat(worker, *, now, timeframe, last_candle_close, quote_at, stop_capable, **kw):
    issues = check_health(now=now, timeframe=timeframe, last_candle_close=last_candle_close,
                          quote_at=quote_at, stop_capable=stop_capable, **kw)
    lag = None if last_candle_close is None else max(0, now // timeframe * timeframe - last_candle_close)
    with db.Session.begin() as s:
        s.merge(RunnerHeartbeat(worker=worker, beat_at=now, last_candle_close=last_candle_close, lag_seconds=lag,
                                stop_capable=stop_capable, issues=issues))
    return issues

# --- main entry ----------------------------------------------------------------------------
def process_close(*, venue, account, symbol, strategy, timeframe, candle_close, candles, mode, broker, size,
                  equity, equity_at, health_issues=(), c6_passed=False, quote_to_account=1.0, beta_candles=None,
                  config=None, features=None, now=None, lease=60, label=None, daily_loss="halt",
                  pair_policy="one", caps=None, epoch_id=None, entry_from=0, cluster="btc_beta",
                  would_block=None, gate_mode="observe"):
    """Evaluate one closed candle at most once. Returns {"status": ...}.

    caps (risk_caps.RiskCaps) + epoch_id: UI1 epoch caps, None = admission defaults. entry_from: entries on closes
    before it are blocked ("epoch pending"); exits are never gated by caps/epochs."""
    if mode not in MODES or timeframe not in TIMEFRAMES or candle_close % timeframe:
        raise ValueError("invalid mode, timeframe or candle close")
    now = _now(now)
    ev = _claim(venue, account, symbol, strategy, timeframe, candle_close, now, lease)
    if isinstance(ev, str):
        return {"status": ev}
    ev = {**ev, "epoch_id": epoch_id}
    if ev["position_id"]:  # resumed after a crash between reservation and submit
        return _submit(ev, broker, now)
    with _locked(account) as conn:
        held = _active(conn, account, symbol, strategy if pair_policy == "per_plugin" else None) if mode != "shadow" else None
    # pair_policy "one": one position per pair; only the owning plugin sees/exits it, others are blocked "pair occupied".
    # pair_policy "per_plugin" (FWD1): each plugin holds its own position on a pair; `held` is already that plugin's row.
    own = bool(held and held["strategy"] == strategy)
    position = held["side"] if own and held["status"] == "open" else "flat"
    bars_held = max(0, (candle_close - held["opened_at"] + timeframe // 2) // timeframe) if (
        own and held["status"] == "open" and held["opened_at"]) else 0
    gaps = find_gaps(candles, timeframe, candle_close) if candles else []
    if not candles or candles[-1].time + timeframe != candle_close or gaps:
        evaluation = {"state": "unavailable", "checklist": []}
        # prefix kept for status_api's `missing_candle%` count; suffix separates the cause (all fail-closed)
        blocked = ("missing_candle:no_data_yet" if not candles else
                   f"missing_candle:gap gaps={gaps[:5]}" if gaps else "missing_candle:stale_last")
    else:
        ctx = {"as_of": candle_close, "interval": timeframe, "position": position, "size": size, "bars_held": bars_held,
               "config": config or {"version": 1, "strategy": strategy}}
        evaluation = strategies.evaluate(candles, ctx)
        if label:  # e.g. "exploratory/paper_only": kept in the trace snapshot
            evaluation = {**evaluation, "label": label}
        blocked = None
    planned = (
        {
            "side": evaluation.get("side"),
            "entry": evaluation.get("entry"),
            "stop": evaluation.get("SL"),
            "target": evaluation.get("TP"),
        }
        if evaluation.get("state") == "ready"
        else None
    )
    # Exit first: channel exit on candle close, never gated by HALT/health.
    if own and held["status"] == "open" and evaluation.get("exit_signal"):
        with _locked(account) as conn:
            _trace(conn, ev, evaluation, mode=mode, features=features, blocked=None,
                   order_id=held["order_id"], would_block=would_block, planned=planned)
        _done(ev["id"], "exit_signal")
        close_position(held["id"], "channel_exit", broker, now)
        return {"status": "exit"}
    entry = evaluation.get("state") == "ready" and mode != "shadow"
    if entry and held:
        blocked = "pair occupied"
    elif entry:
        blocked = (("C6 not passed" if mode == "demo" and not c6_passed else None)
                   or ("health: " + ",".join(health_issues) if health_issues else None)
                   or (_epoch_blocker(epoch_id, candle_close, entry_from) if epoch_id is not None else None)
                   or (_daily_loss_blocker(equity, equity_at, now, caps.daily_loss if caps else 0.05)
                       if daily_loss == "halt" else None)
                   or ("brain_gate:" + ",".join(would_block) if gate_mode == "enforce" and would_block else None))
    if entry and not blocked:
        try:
            return _reserve(ev, evaluation, mode, features, equity, quote_to_account, beta_candles, broker, now,
                            pair_policy, caps, cluster, would_block, planned)
        except (AdmissionRejected, RuntimeError) as exc:
            blocked = str(exc)
    if blocked and evaluation.get("state") == "ready":
        evaluation = {**evaluation, "state": "blocked"}
    with _locked(account) as conn:
        _trace(conn, ev, evaluation, mode=mode, features=features, blocked=blocked,
               order_id=None, would_block=would_block, planned=planned)
    _done(ev["id"], blocked or evaluation.get("state", "invalid"))
    state = evaluation.get("state", "invalid")
    return {"status": "shadow" if mode == "shadow" and state == "ready" else
            "blocked" if blocked and state == "blocked" else state, "reason": blocked}

def _epoch_blocker(epoch_id, candle_close, entry_from):
    """New entries only under the CURRENT epoch and from the first H4 close after (re)start. Exits skip this."""
    if candle_close < entry_from:
        return "epoch pending: new caps apply from the next H4 bar"
    with db.Session() as s:
        latest = s.scalar(select(db.RiskCapEpoch.id).order_by(db.RiskCapEpoch.id.desc()).limit(1))
    return None if latest == epoch_id else "epoch_mismatch: restart the runner to load the current caps"

def _reserve(ev, evaluation, mode, features, equity, q, beta_candles, broker, now,
             pair_policy="one", caps=None, cluster="btc_beta", would_block=None, planned=None):
    side = evaluation["side"]
    risk = abs(evaluation["entry"] - evaluation["SL"]) * evaluation["size"] * q
    notional = evaluation["entry"] * evaluation["size"] * q
    key, pid = ev["idempotency_key"], str(uuid.uuid4())
    candidate = Exposure(ev["symbol"], side, risk, notional)

    def read(conn):
        rows = conn.execute(select(POS.c.symbol, POS.c.side, POS.c.risk, POS.c.notional)
                            .where(POS.c.account == ev["account"], POS.c.status.in_(ACTIVE))).all()
        return equity, [Exposure(*r) for r in rows], beta_candles or {}, ev["candle_close"], ev["timeframe"]

    def write(conn, _candidate):
        with OrmSession(bind=conn) as s:
            require_entries_allowed(s, entry_environment(ev["venue"]))  # HALT, then DB switch, under the account lock
        if pair_policy != "per_plugin" and _active(conn, ev["account"], ev["symbol"]) is not None:
            raise AdmissionRejected("pair already occupied")  # one position per pair (account lock held)
        try:
            conn.execute(insert(POS).values(
                id=pid, venue=ev["venue"], account=ev["account"], symbol=ev["symbol"], strategy=ev["strategy"],
                side=side, status="pending", size=evaluation["size"], entry=evaluation["entry"],
                stop=evaluation["SL"], target=evaluation["TP"], risk=risk, notional=notional,
                stop_on_broker=False, order_id=key, trace_id=ev["id"], epoch_id=ev.get("epoch_id")))
        except IntegrityError:
            raise AdmissionRejected("plugin already holds this pair")
        conn.execute(update(EV).where(EV.c.id == ev["id"]).values(position_id=pid))
        _trace(conn, ev, evaluation, mode=mode, features=features, blocked=None,
               order_id=key, would_block=would_block, planned=planned)

    limits = {} if caps is None else dict(
        portfolio_limit=caps.risk_total, order_limit=caps.risk_per_trade, beta_limit=caps.beta_max,
        notional_limit=caps.gross_max, pair_limit=caps.risk_per_pair)
    admit(db.engine, ev["account"], candidate, read, write, allow_same_pair=pair_policy == "per_plugin",
          cluster=cluster, **limits)
    return _submit({**ev, "position_id": pid}, broker, now)

def _submit(ev, broker, now):
    """Reconcile by idempotency key BEFORE submitting; unknown broker state keeps the reservation."""
    with db.Session() as s:
        pos = s.execute(select(POS).where(POS.c.id == ev["position_id"])).mappings().one()
    if pos["status"] != "pending":
        _done(ev["id"], pos["status"])
        return {"status": pos["status"]}
    try:
        found = broker.find_order(pos["order_id"])
        if found is None:
            if now >= ev["candle_close"] + ev["timeframe"]:  # signal window over: do not enter late
                return _cancel(ev, pos, "signal window expired")
            with db.Session.begin() as s:
                s.execute(update(EV).where(EV.c.id == ev["id"]).values(phase="submitting"))
            found = broker.submit(pos["order_id"], pos["symbol"], pos["side"], pos["size"], pos["stop"], pos["target"])
    except Exception as exc:  # unknown outcome: keep reservation, retry after lease expiry
        return {"status": "retry", "reason": type(exc).__name__}
    if found.get("status") == "rejected":
        return _cancel(ev, pos, "broker rejected")
    with _locked(pos["account"]) as conn:
        conn.execute(update(POS).where(POS.c.id == pos["id"], POS.c.status == "pending")
                     .values(status="open", broker_order_id=found.get("broker_order_id"),
                             stop_on_broker=bool(found.get("stop_attached")), opened_at=now))
    _done(ev["id"], "opened")
    return {"status": "opened", "position_id": pos["id"], "stop_on_broker": bool(found.get("stop_attached"))}

def _cancel(ev, pos, reason):
    with _locked(pos["account"]) as conn:
        conn.execute(update(POS).where(POS.c.id == pos["id"], POS.c.status == "pending").values(status="cancelled"))
    _done(ev["id"], reason)
    return {"status": "cancelled", "reason": reason}

# --- exits, stops, labels --------------------------------------------------------------------
def close_position(position_id, reason, broker, now=None):
    """Protective/channel exit. Deliberately ignores HALT and health. Idempotent by close key."""
    now = _now(now)
    with db.Session() as s:
        pos = s.execute(select(POS).where(POS.c.id == position_id)).mappings().one()
    if pos["status"] not in ("open", "closing"):
        return {"status": pos["status"]}
    with _locked(pos["account"]) as conn:
        conn.execute(update(POS).where(POS.c.id == position_id, POS.c.status == "open").values(status="closing"))
    try:
        res = broker.close(pos["order_id"] + ":close", pos["symbol"], pos["side"], pos["size"])
    except Exception as exc:  # stays 'closing' (still counted as exposure); recover() retries
        return {"status": "closing", "reason": type(exc).__name__}
    return _finalize(pos, res.get("net_pnl"), res.get("source") or "broker_close", now, reason)

def _finalize(pos, net_pnl, source, now, reason):
    with _locked(pos["account"]) as conn:
        cur = conn.execute(update(POS).where(POS.c.id == pos["id"], POS.c.status.in_(("open", "closing")))
                           .values(status="closed", closed_at=now, net_pnl=net_pnl))
        if cur.rowcount == 1 and net_pnl is not None and pos["trace_id"]:
            with OrmSession(bind=conn) as s:
                trace = s.get(EvaluationTrace, pos["trace_id"])
                if trace is not None:
                    label_closed_order(trace, order_id=pos["order_id"], status="closed", closed_at=now,
                                       net_pnl=net_pnl, initial_risk=pos["risk"], source=source)
                    s.flush()
    return {"status": "closed", "reason": reason}

def on_quote(*, account, symbol, bid, ask, quote_at, broker, now=None, max_age=30):
    """Local SL/TP for positions whose stop is not held by the broker; stale quotes never trigger."""
    now = _now(now)
    if now - quote_at > max_age:
        return [{"status": "stale_quote"}]
    with db.Session() as s:
        rows = s.execute(select(POS).where(POS.c.account == account, POS.c.symbol == symbol,
                                           POS.c.status == "open", POS.c.stop_on_broker == False)  # noqa: E712
                         ).mappings().all()
    out = []
    for p in rows:
        px = bid if p["side"] == "long" else ask  # exit side price
        hit = ("stop" if (px <= p["stop"] if p["side"] == "long" else px >= p["stop"]) else
               "target" if p["target"] is not None and (px >= p["target"] if p["side"] == "long" else px <= p["target"])
               else None)
        if hit:
            out.append(close_position(p["id"], hit, broker, now))
    return out

def recover(account, broker, now=None):
    """Reconcile after restart: finish closes, adopt broker-side stop exits, drop expired pendings."""
    now = _now(now)
    with db.Session() as s:
        rows = s.execute(select(POS).where(POS.c.account == account, POS.c.status.in_(ACTIVE))).mappings().all()
    for p in rows:
        if p["status"] == "closing":
            close_position(p["id"], "retry", broker, now)
            continue
        try:
            found = broker.find_order(p["order_id"])
        except Exception:
            continue
        if p["status"] == "open" and found and found.get("closed"):
            _finalize(p, found.get("net_pnl"), "broker_stop_reconcile", now, "broker_exit")
        elif p["status"] == "pending" and found is None:
            with db.Session() as s:
                ev = s.execute(select(EV).where(EV.c.position_id == p["id"])).mappings().first()
            if ev and now >= ev["candle_close"] + ev["timeframe"] and ev["lease_until"] <= now:
                _cancel(dict(ev), p, "signal window expired")
