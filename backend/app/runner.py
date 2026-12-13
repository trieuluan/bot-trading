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
import math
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
from .execution_policy import build_execution_plan, compute_trailing_stop, evaluate_staged_entry
from .notifications import (
    notify_runner_close,
    notify_runner_leg_stop_update,
    notify_runner_open,
    notify_runner_partial,
    notify_runner_stop_update,
)
from .risk_admission import AdmissionRejected, Exposure, account_lock_key, admit
from .risk_halt import require_entries_allowed

TIMEFRAMES = (14400, 86400)
MODES = ("shadow", "paper", "demo", "live")
POS = RunnerPosition.__table__
EV = RunnerEvaluation.__table__
ACTIVE = ("staging", "pending", "open", "closing")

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

def _now(now=None):
    return int(time.time()) if now is None else int(now)


def _is_be_locked(pos):
    if pos["status"] != "open" or not bool(pos.get("stop_on_broker")):
        return False
    side = pos["side"]
    stop = float(pos["stop"])
    entry = float(pos["entry"])
    return (side == "long" and stop >= entry) or (side == "short" and stop <= entry)


def _is_friday_flatten_window(candle_close: int) -> bool:
    dt = datetime.fromtimestamp(int(candle_close), timezone.utc)
    return dt.weekday() == 4 and dt.hour >= 20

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
                  would_block=None, gate_mode="observe", execution_policy=None, d1_candles=None):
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
    if held and held["status"] == "staging":
        exp = int((held.get("execution_plan") or {}).get("expires_at") or candle_close)
        if now >= exp:
            _cancel_staging(account, held["id"], now, "staging_window_elapsed")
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
    if own and held["status"] == "open" and execution_policy is not None and not gaps and candles:
        plan_cur = held.get("execution_plan") or {}
        new_stop = compute_trailing_stop(
            plan_cur, held["side"], held["entry"], held["stop"], candles, execution_policy
        )
        if new_stop is not None:
            risk_dist = float(plan_cur.get("risk_dist") or abs(float(held["entry"]) - float(plan_cur.get("initial_stop", held["stop"]))))
            activate_r = float(plan_cur.get("trail_activate_r", execution_policy.trail_activate_r))
            direction = 1 if held["side"] == "long" else -1
            trail_reached = bool(
                plan_cur.get("trail_activated")
                or plan_cur.get("tp1_done")
                or (risk_dist > 0 and direction * (float(candles[-1].close) - float(held["entry"])) / risk_dist >= activate_r)
            )
            if _apply_trailing_stop(held, new_stop, broker, trail_activated=trail_reached, now=now):
                with db.Session() as s:
                    refreshed = s.execute(select(POS).where(POS.c.id == held["id"])).mappings().first()
                if refreshed:
                    held = refreshed
    if (
        own
        and held["status"] == "open"
        and venue == "exness"
        and execution_policy is not None
        and getattr(execution_policy, "weekend_flatten_fx", False)
        and _is_friday_flatten_window(candle_close)
        and not _is_be_locked(held)
    ):
        with _locked(account) as conn:
            _trace(conn, ev, evaluation, mode=mode, features=features, blocked=None,
                   order_id=held["order_id"], would_block=would_block, planned=planned)
        _done(ev["id"], "weekend_flatten")
        close_position(held["id"], "weekend_flatten", broker, now)
        return {"status": "exit", "reason": "weekend_flatten"}
    plan = None
    if evaluation.get("state") == "ready" and execution_policy is not None and getattr(execution_policy, "enabled", False):
        plan = build_execution_plan(
            strategy=strategy,
            side=evaluation["side"],
            entry=evaluation["entry"],
            stop=evaluation["SL"],
            target=evaluation.get("TP"),
            as_of=candle_close,
            candles_htf=candles,
            candles_d1=d1_candles,
            policy=execution_policy,
        )
        planned = {
            **(planned or {}),
            "tp1": plan.get("tp1"),
            "tp2": plan.get("tp2"),
            "baseline_2r": plan.get("baseline_2r"),
            "execution_plan": plan,
        }
        evaluation = {**evaluation, "TP": plan.get("tp2")}
        if plan.get("blocked_reason"):
            blocked = plan["blocked_reason"]
    entry = evaluation.get("state") == "ready" and mode != "shadow"
    if entry and held:
        blocked = blocked or "pair occupied"
    elif entry and not blocked:
        caps_env = (
            "futures_paper"
            if ev["venue"] == "mexc"
            else ("forex_live" if mode == "live" else "forex_demo")
        )
        blocked = (("C6 not passed" if mode in ("demo", "live") and not c6_passed else None)
                   or ("health: " + ",".join(health_issues) if health_issues else None)
                   or (_epoch_blocker(epoch_id, candle_close, entry_from, caps_env=caps_env) if epoch_id is not None else None)
                   or (_daily_loss_blocker(equity, equity_at, now, caps.daily_loss if caps else 0.05)
                       if daily_loss == "halt" else None)
                   or ("brain_gate:" + ",".join(would_block) if gate_mode == "enforce" and would_block else None))
    if entry and not blocked:
        try:
            return _reserve(ev, evaluation, mode, features, equity, quote_to_account, beta_candles, broker, now,
                            pair_policy, caps, cluster, would_block, planned, execution_plan=plan)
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

def _epoch_blocker(epoch_id, candle_close, entry_from, caps_env="futures_paper"):
    """New entries only under the CURRENT epoch for this environment and from the first H4 close after (re)start."""
    if candle_close < entry_from:
        return "epoch pending: new caps apply from the next H4 bar"
    with db.Session() as s:
        latest = s.scalar(
            select(db.RiskCapEpoch.id)
            .where(db.RiskCapEpoch.environment == caps_env)
            .order_by(db.RiskCapEpoch.id.desc())
            .limit(1)
        )
    return None if latest == epoch_id else "epoch_mismatch: restart the runner to load the current caps"

def _reserve(ev, evaluation, mode, features, equity, q, beta_candles, broker, now,
             pair_policy="one", caps=None, cluster="btc_beta", would_block=None, planned=None,
             execution_plan=None):
    side = evaluation["side"]
    risk = abs(evaluation["entry"] - evaluation["SL"]) * evaluation["size"] * q
    notional = evaluation["entry"] * evaluation["size"] * q
    key, pid = ev["idempotency_key"], str(uuid.uuid4())
    candidate = Exposure(ev["symbol"], side, risk, notional)
    staged = bool(execution_plan and execution_plan.get("stage") == "staging")
    initial_status = "staging" if staged else "pending"

    def read(conn):
        rows = conn.execute(
            select(
                POS.c.symbol,
                POS.c.side,
                POS.c.risk,
                POS.c.notional,
                POS.c.status,
                POS.c.stop_on_broker,
                POS.c.entry,
                POS.c.stop,
            ).where(POS.c.account == ev["account"], POS.c.status.in_(ACTIVE))
        ).mappings().all()
        exposures = [
            Exposure(
                r["symbol"],
                r["side"],
                0.0 if _is_be_locked(r) else float(r["risk"]),
                r["notional"],
            )
            for r in rows
        ]
        return equity, exposures, beta_candles or {}, ev["candle_close"], ev["timeframe"]

    def write(conn, _candidate):
        with OrmSession(bind=conn) as s:
            require_entries_allowed(s, entry_environment(ev["venue"]))  # HALT, then DB switch, under the account lock
        if pair_policy != "per_plugin" and _active(conn, ev["account"], ev["symbol"]) is not None:
            raise AdmissionRejected("pair already occupied")  # one position per pair (account lock held)
        try:
            conn.execute(insert(POS).values(
                id=pid, venue=ev["venue"], account=ev["account"], symbol=ev["symbol"], strategy=ev["strategy"],
                side=side, status=initial_status, size=evaluation["size"], entry=evaluation["entry"],
                stop=evaluation["SL"], target=evaluation["TP"], risk=risk, notional=notional,
                stop_on_broker=False, order_id=key, trace_id=ev["id"], epoch_id=ev.get("epoch_id"),
                execution_plan=execution_plan))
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
    if staged:
        _done(ev["id"], "staging")
        return {"status": "staging", "position_id": pid}
    return _submit({**ev, "position_id": pid}, broker, now)


def _submit(ev, broker, now):
    """Reconcile by idempotency key BEFORE submitting; unknown broker state keeps the reservation."""
    with db.Session() as s:
        pos = s.execute(select(POS).where(POS.c.id == ev["position_id"])).mappings().one()
    if pos["status"] != "pending":
        _done(ev["id"], pos["status"])
        return {"status": pos["status"]}
    plan = dict(pos["execution_plan"]) if isinstance(pos.get("execution_plan"), dict) else None
    try:
        found = broker.find_order(pos["order_id"])
        if found is None:
            max_close = ev["candle_close"] + ev["timeframe"]
            if plan and plan.get("expires_at"):
                max_close = max(max_close, int(plan["expires_at"]) + 3600)
            if now >= max_close:  # signal window over: do not enter late
                return _cancel(ev, pos, "signal window expired")
            with db.Session.begin() as s:
                s.execute(update(EV).where(EV.c.id == ev["id"]).values(phase="submitting"))
            if plan and plan.get("partial_enabled") and hasattr(broker, "submit_dynamic"):
                found = broker.submit_dynamic(
                    pos["order_id"], pos["symbol"], pos["side"], pos["size"], pos["stop"],
                    plan.get("tp1"), plan.get("tp2"), split=True,
                )
            else:
                found = broker.submit(pos["order_id"], pos["symbol"], pos["side"], pos["size"], pos["stop"], pos["target"])
    except Exception as exc:  # unknown outcome: keep reservation, retry after lease expiry
        return {"status": "retry", "reason": type(exc).__name__}
    if found.get("status") == "rejected":
        return _cancel(ev, pos, "broker rejected")
    values = dict(
        status="open",
        broker_order_id=found.get("broker_order_id"),
        stop_on_broker=bool(found.get("stop_attached")),
        opened_at=now,
    )
    entry_px = float(found["fill_price"]) if found.get("fill_price") is not None else float(pos["entry"])
    raw_stop = found.get("stop")
    stop_px = (
        float(raw_stop)
        if isinstance(raw_stop, (int, float))
        and not isinstance(raw_stop, bool)
        and math.isfinite(float(raw_stop))
        and float(raw_stop) > 0
        else float(pos["stop"])
    )
    if found.get("fill_price") is not None:
        values["entry"] = entry_px
    if stop_px != float(pos["stop"]):
        values["stop"] = stop_px
    if found.get("fill_price") is not None or stop_px != float(pos["stop"]):
        old_dist = abs(float(pos["entry"]) - float(pos["stop"]))
        new_dist = abs(entry_px - stop_px)
        if old_dist > 0 and new_dist > 0:
            values["risk"] = float(pos["risk"]) * (new_dist / old_dist)
    if plan is not None:
        plan["stage"] = "open"
        if found.get("fill_price") is not None:
            plan["fill_entry"] = entry_px
        if stop_px != float(pos["stop"]):
            plan["current_stop"] = stop_px
        if "split_legs" in found:
            plan["split_legs"] = bool(found["split_legs"])
        if "single_leg_fallback" in found:
            plan["single_leg_fallback"] = bool(found["single_leg_fallback"])
        tp1_pid = found.get("tp1_broker_order_id")
        if tp1_pid and not str(tp1_pid).startswith("pending:"):
            plan["tp1_broker_order_id"] = str(tp1_pid)
        values["execution_plan"] = plan
    with _locked(pos["account"]) as conn:
        res = conn.execute(update(POS).where(POS.c.id == pos["id"], POS.c.status == "pending").values(**values))
        if res.rowcount == 1:
            pos_notif = {**pos, **values}
            with OrmSession(bind=conn) as s:
                notify_runner_open(s, pos_notif, entry_px, stop_px, pos["target"], now)
                s.flush()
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
        current = conn.execute(select(POS).where(POS.c.id == position_id)).mappings().one()
        plan = dict(current.get("execution_plan") or {})
        if current["status"] == "open":
            plan["notification_close_reason"] = reason
            conn.execute(update(POS).where(POS.c.id == position_id, POS.c.status == "open")
                         .values(status="closing", execution_plan=plan))
        else:
            reason = plan.get("notification_close_reason", reason)
    try:
        res = broker.close(pos["order_id"] + ":close", pos["symbol"], pos["side"], pos["size"])
    except Exception as exc:  # stays 'closing' (still counted as exposure); recover() retries
        return {"status": "closing", "reason": type(exc).__name__}
    return _finalize(pos, res.get("net_pnl"), res.get("source") or "broker_close", now, reason,
                     paper_notified=res.get("paper_exit_reason") not in (None, "runner"))

def _finalize(pos, net_pnl, source, now, reason, paper_notified=False):
    with _locked(pos["account"]) as conn:
        cur = conn.execute(update(POS).where(POS.c.id == pos["id"], POS.c.status.in_(("open", "closing")))
                           .values(status="closed", closed_at=now, net_pnl=net_pnl))
        if cur.rowcount == 1:
            with OrmSession(bind=conn) as s:
                if net_pnl is not None and pos["trace_id"]:
                    trace = s.get(EvaluationTrace, pos["trace_id"])
                    if trace is not None:
                        label_closed_order(trace, order_id=pos["order_id"], status="closed", closed_at=now,
                                           net_pnl=net_pnl, initial_risk=pos["risk"], source=source)
                if not paper_notified:
                    notify_runner_close(s, pos, net_pnl, reason, now)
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

def _cancel_staging(account, position_id, now, reason):
    with _locked(account) as conn:
        pos = conn.execute(select(POS).where(POS.c.id == position_id)).mappings().first()
        if not pos or pos["status"] != "staging":
            return False
        plan = dict(pos.get("execution_plan") or {})
        plan["stage"] = "cancelled"
        plan["cancel_reason"] = reason
        conn.execute(
            update(POS)
            .where(POS.c.id == position_id, POS.c.status == "staging")
            .values(status="cancelled", closed_at=now, execution_plan=plan)
        )
    return True


def _apply_trailing_stop(pos, new_stop, broker, *, trail_activated=True, now=None):
    next_stop = float(new_stop)
    if not math.isfinite(next_stop) or next_stop <= 0:
        return False
    if (pos["side"] == "long" and next_stop <= float(pos["stop"]) + 1e-9) or (
        pos["side"] == "short" and next_stop >= float(pos["stop"]) - 1e-9
    ):
        return False
    if not hasattr(broker, "update_stop"):
        return False
    try:
        res = broker.update_stop(pos["order_id"], pos["symbol"], pos["side"], next_stop)
        if not isinstance(res, dict):
            return False
        if pos["venue"] == "exness":
            if res.get("confirmed") is not True:
                patches = res.get("confirmed_patches") or []
                legs_updated = int(res.get("legs_updated") or 0)
                req_stop = res.get("requested_stop")
                has_pending = (
                    legs_updated > 0
                    and isinstance(req_stop, (int, float))
                    and not isinstance(req_stop, bool)
                    and math.isfinite(float(req_stop))
                    and float(req_stop) > 0
                )
                if has_pending or patches:
                    with _locked(pos["account"]) as conn:
                        cur = conn.execute(
                            select(POS).where(POS.c.id == pos["id"], POS.c.status == "open")
                        ).mappings().first()
                        if cur:
                            if has_pending:
                                plan = dict(cur.get("execution_plan") or {})
                                plan["pending_stop"] = float(req_stop)
                                conn.execute(
                                    update(POS)
                                    .where(POS.c.id == pos["id"], POS.c.status == "open")
                                    .values(execution_plan=plan)
                                )
                            if patches:
                                with OrmSession(bind=conn) as s:
                                    for leg in patches:
                                        notify_runner_leg_stop_update(s, cur, leg, _now(now))
                                    s.flush()
                return False
            actual_stop = float(res["stop"])
            requested_stop = float(res["requested_stop"])
            if (
                not math.isfinite(actual_stop)
                or actual_stop <= 0
                or not math.isfinite(requested_stop)
                or requested_stop <= 0
                or (pos["side"] == "long" and actual_stop < requested_stop - 1e-9)
                or (pos["side"] == "short" and actual_stop > requested_stop + 1e-9)
            ):
                return False
            next_stop = actual_stop
        elif pos["venue"] == "mexc":
            actual_stop = float(res["stop"])
            confirmed = res.get("updated") is True or res.get("reason") == "not_tightened"
            if (
                not confirmed
                or not math.isfinite(actual_stop)
                or actual_stop <= 0
                or (pos["side"] == "long" and actual_stop < next_stop - 1e-9)
                or (pos["side"] == "short" and actual_stop > next_stop + 1e-9)
            ):
                return False
            next_stop = actual_stop
        else:
            if res.get("updated") is not True:
                return False
    except Exception:
        return False
    with _locked(pos["account"]) as conn:
        cur = conn.execute(select(POS).where(POS.c.id == pos["id"])).mappings().first()
        if not cur or cur["status"] != "open":
            return False
        if (cur["side"] == "long" and next_stop <= float(cur["stop"]) + 1e-9) or (
            cur["side"] == "short" and next_stop >= float(cur["stop"]) - 1e-9
        ):
            return False
        plan = dict(cur.get("execution_plan") or {})
        had_pending = plan.pop("pending_stop", None) is not None
        if plan.get("tp1_be_stop") is not None and abs(float(new_stop) - float(plan["tp1_be_stop"])) <= 1e-9:
            plan.pop("tp1_be_stop", None)
        plan["current_stop"] = next_stop
        if trail_activated:
            plan["trail_activated"] = True
        else:
            plan["be_activated"] = True
        upd = conn.execute(
            update(POS)
            .where(POS.c.id == pos["id"], POS.c.status == "open")
            .values(stop=next_stop, execution_plan=plan)
        )
        should_notify = (
            res.get("updated") is True or had_pending
            if pos["venue"] in ("exness", "mexc")
            else True
        )
        if upd.rowcount == 1 and should_notify:
            with OrmSession(bind=conn) as s:
                notify_runner_stop_update(s, cur, float(cur["stop"]), next_stop, _now(now))
                s.flush()
    return True


def advance_execution(*, account, symbol, sub_candles, quote, quote_at, broker, now=None, cost_to_risk=None):
    """Advance M15/H1 staged entries and quote-driven TP1 partial exits with immediate stop ratcheting."""
    now = _now(now)
    with db.Session() as s:
        rows = s.execute(
            select(POS).where(
                POS.c.account == account,
                POS.c.symbol == symbol,
                POS.c.status.in_(("staging", "open")),
                POS.c.execution_plan.is_not(None),
            )
        ).mappings().all()
    out = []
    for pos in rows:
        plan = dict(pos.get("execution_plan") or {})
        if not plan:
            continue
        if pos["status"] == "staging":
            dec = evaluate_staged_entry(plan, pos["side"], sub_candles, now, cost_to_risk=cost_to_risk)
            if dec["action"] == "wait":
                if dec["bars_waited"] != plan.get("bars_waited"):
                    plan["bars_waited"] = dec["bars_waited"]
                    with _locked(account) as conn:
                        conn.execute(
                            update(POS)
                            .where(POS.c.id == pos["id"], POS.c.status == "staging")
                            .values(execution_plan=plan)
                        )
                out.append({"status": "staging", "reason": dec["reason"], "bars_waited": dec["bars_waited"]})
            elif dec["action"] == "cancel":
                _cancel_staging(account, pos["id"], now, dec["reason"])
                out.append({"status": "cancelled", "reason": dec["reason"]})
            elif dec["action"] == "enter":
                try:
                    with _locked(account) as conn:
                        with OrmSession(bind=conn) as s:
                            require_entries_allowed(s, entry_environment(pos["venue"]))
                        plan["stage"] = "pending"
                        plan["fill_reason"] = dec["reason"]
                        plan["fill_entry"] = dec["ref_price"]
                        plan["bars_waited"] = dec["bars_waited"]
                        conn.execute(
                            update(POS)
                            .where(POS.c.id == pos["id"], POS.c.status == "staging")
                            .values(status="pending", entry=dec["ref_price"], execution_plan=plan)
                        )
                except Exception as exc:
                    _cancel_staging(account, pos["id"], now, f"blocked_during_staging:{exc}")
                    out.append({"status": "cancelled", "reason": str(exc)})
                    continue
                ev_stub = {
                    "id": pos["trace_id"] or pos["id"],
                    "position_id": pos["id"],
                    "candle_close": int(plan.get("signal_close") or now),
                    "timeframe": int(plan.get("entry_timeframe") or 14400) * max(1, int(plan.get("max_wait_bars") or 6)),
                }
                out.append(_submit(ev_stub, broker, now))
        elif pos["status"] == "open":
            if (
                plan.get("partial_enabled")
                and not plan.get("tp1_done")
                and not plan.get("split_legs")
                and not plan.get("single_leg_fallback")
                and plan.get("tp1") is not None
                and quote is not None
                and quote_at is not None
                and now - quote_at <= 30
            ):
                px = float(quote["bid"]) if pos["side"] == "long" else float(quote["ask"])
                hit = px >= float(plan["tp1"]) if pos["side"] == "long" else px <= float(plan["tp1"])
                if hit and hasattr(broker, "partial_close"):
                    p_res = broker.partial_close(pos["order_id"], symbol, pos["side"], plan.get("partial_fraction", 0.5))
                    if p_res.get("status") == "single_leg_fallback":
                        plan["single_leg_fallback"] = True
                        with _locked(account) as conn:
                            conn.execute(
                                update(POS).where(POS.c.id == pos["id"], POS.c.status == "open").values(execution_plan=plan)
                            )
                    elif p_res.get("status") == "partial_closed":
                        direction = 1 if pos["side"] == "long" else -1
                        risk_dist = float(plan.get("risk_dist") or abs(float(pos["entry"]) - float(pos["stop"])))
                        be_stop = float(pos["entry"]) + direction * 0.10 * risk_dist
                        plan["tp1_done"] = True
                        plan["tp1_be_stop"] = be_stop
                        plan["partial_realized_net"] = p_res.get("realized_net")
                        with _locked(account) as conn:
                            upd = conn.execute(
                                update(POS)
                                .where(POS.c.id == pos["id"], POS.c.status == "open")
                                .values(size=float(p_res["remaining_size"]), execution_plan=plan)
                            )
                            if upd.rowcount == 1:
                                with OrmSession(bind=conn) as s:
                                    notify_runner_partial(s, pos, p_res, be_stop, now)
                                    s.flush()
                        pos_copy = {**pos, "execution_plan": plan}
                        _apply_trailing_stop(pos_copy, be_stop, broker, now=now)
                        out.append({"status": "partial_closed", "position_id": pos["id"], "realized_net": p_res.get("realized_net")})
            elif plan.get("tp1_done") and plan.get("tp1_be_stop") is not None:
                be_stop = float(plan["tp1_be_stop"])
                needs_be = (
                    (pos["side"] == "long" and float(pos["stop"]) < be_stop - 1e-9)
                    or (pos["side"] == "short" and float(pos["stop"]) > be_stop + 1e-9)
                )
                if needs_be:
                    _apply_trailing_stop(pos, be_stop, broker, now=now)
    return out


def recover(account, broker, now=None):
    """Reconcile after restart: finish closes, adopt broker-side stop exits, drop expired pendings/stagings."""
    now = _now(now)
    with db.Session() as s:
        rows = s.execute(select(POS).where(POS.c.account == account, POS.c.status.in_(ACTIVE))).mappings().all()
    for p in rows:
        if p["status"] == "staging":
            exp = int((p.get("execution_plan") or {}).get("expires_at") or now)
            if now >= exp + 3600:
                _cancel_staging(account, p["id"], now, "staging expired on recover")
            continue
        if p["status"] == "closing":
            close_position(p["id"], "retry", broker, now)
            continue
        try:
            found = broker.find_order(p["order_id"])
        except Exception:
            continue
        if p["status"] == "open" and found and found.get("closed"):
            reason = (p.get("execution_plan") or {}).get("notification_close_reason", "broker_exit")
            _finalize(p, found.get("net_pnl"), "broker_stop_reconcile", now, reason,
                      paper_notified=found.get("paper_exit_reason") not in (None, "runner"))
        elif p["status"] == "pending" and found is None:
            with db.Session() as s:
                ev = s.execute(select(EV).where(EV.c.position_id == p["id"])).mappings().first()
            if ev and now >= ev["candle_close"] + ev["timeframe"] and ev["lease_until"] <= now:
                _cancel(dict(ev), p, "signal window expired")
