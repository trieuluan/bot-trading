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
import html
import logging
import math
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import func, insert, select, text, update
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
    WorkspaceCandle,
)
from .evaluation_trace import label_closed_order, persist_evaluation
from .execution_policy import build_execution_plan, compute_trailing_stop, evaluate_staged_entry, leg_never_opened, take_profits
from .notifications import (
    notify_runner_close,
    notify_runner_close_uncertain,
    notify_runner_leg_close,
    notify_runner_leg_stop_update,
    notify_runner_open,
    notify_runner_pending_alert,
    notify_runner_partial,
    notify_runner_partial_submission,
    notify_runner_stop_update,
    notify_runner_stop_alert,
    notify_runner_unknown_position,
    queue,
    runner_approval_command,
)
from .risk_admission import AdmissionRejected, Exposure, account_lock_key, admit, check_admission
from .risk_halt import require_entries_allowed

TIMEFRAMES = (14400, 86400)
MODES = ("shadow", "paper", "demo", "live")
POS = RunnerPosition.__table__
EV = RunnerEvaluation.__table__
ACTIVE = ("staging", "pending", "open", "closing")

def entry_environment(venue, mode=None):
    """Runtime switch governing a runner venue (mexc = futures paper, anything else = Exness demo/live)."""
    from .runtime_controls import exness_environment
    return "futures_paper" if venue == "mexc" else (f"forex_{mode}" if mode in ("demo", "live") else exness_environment())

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
    legs = (pos.get("execution_plan") or {}).get("exness_legs") or {}
    if any(leg.get("stop_sync") or (not leg_never_opened(leg) and not leg.get("pid")) for leg in legs.values()):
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
def snapshot_opening_equity(equity, sampled_at, source, tolerance=60, *, venue, account):
    """Record the day's baseline only if sampled within `tolerance`s after 00:00 UTC; insert-once."""
    at = sampled_at.astimezone(timezone.utc)
    midnight = at.replace(hour=0, minute=0, second=0, microsecond=0)
    if not 0 <= (at - midnight).total_seconds() <= tolerance or not source or not venue or not account:
        return False
    try:
        if not math.isfinite(float(equity)) or float(equity) <= 0:
            return False
    except (TypeError, ValueError, OverflowError):
        return False
    try:
        with db.Session.begin() as s:
            s.add(EquitySnapshot(venue=venue, account=account, utc_day=midnight.date().isoformat(), equity=str(equity),
                                 as_of=int(at.timestamp()), source=source))
    except IntegrityError:
        return False
    return True

def _daily_loss_blocker(equity, equity_at, now, limit=0.05, *, venue, account):
    when = datetime.fromtimestamp(now, timezone.utc)
    midnight = when.replace(hour=0, minute=0, second=0, microsecond=0)
    with db.Session() as s:
        snap = s.get(EquitySnapshot, (venue, account, midnight.date().isoformat()))
    if snap is None:
        return "daily loss opening equity unavailable"
    if not evaluate_daily_loss(venue=venue, account=account, opening_equity=snap.equity, opening_at=midnight, equity=equity,
                               equity_at=equity_at, now=when, limit=limit):
        return "daily loss or HALT blocks entries"
    return None

def observe_daily_loss(equity, now, limit=0.05, epoch_id=None, *, venue, account):
    """Paper study: never latch HALT or block. Record `would_halt` (equity <= (1-limit) of the UTC-midnight baseline)
    or `daily_loss_nobase` (baseline missing) once per UTC day, with timestamp."""
    when = datetime.fromtimestamp(now, timezone.utc)
    day = when.date().isoformat()
    with db.Session.begin() as s:
        prefix = f"{day} {venue}/{account} "
        snap = s.get(EquitySnapshot, (venue, account, day))
        if snap is None:
            kind, msg = "daily_loss_nobase", f"{prefix}opening snapshot missing at={when.isoformat()}"
        elif float(equity) <= float(snap.equity) * (1 - limit):
            kind = "would_halt"
            msg = f"{prefix}at={when.isoformat()} equity={float(equity):.2f} opening={float(snap.equity):.2f}"
        else:
            return None
        if s.scalar(select(Event.id).where(Event.kind == kind, func.substr(Event.message, 1, len(prefix)) == prefix).limit(1)) is None:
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
                  would_block=None, gate_mode="observe", execution_policy=None, d1_candles=None, entry_context=None):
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
        return _submit(ev, broker, now, entry_context=entry_context)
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
        if not candles:
            evaluation.update(information_start=None, strategy_information_start=None,
                              information_windows={}, information_missing=["strategy_candles"])
        # prefix kept for status_api's `missing_candle%` count; suffix separates the cause (all fail-closed)
        blocked = ("missing_candle:no_data_yet" if not candles else
                   f"missing_candle:gap gaps={gaps[:5]}" if gaps else "missing_candle:stale_last")
    else:
        ctx = {"as_of": candle_close, "interval": timeframe, "position": position, "size": size, "bars_held": bars_held,
               "config": config or {"version": 1, "strategy": strategy}}
        evaluation = strategies.evaluate(candles, ctx)
        if evaluation.get("input_as_of") is not None:
            strategy_start = None
            windows, missing = {}, []
            try:
                strategy_start = candles[0].time
                windows["strategy"] = strategy_start
                if venue == "exness" and not symbol.endswith("USD"):
                    missing.append("quote_to_account_timestamp")
                if features:
                    feature_windows = features.get("_information_windows")
                    if not isinstance(feature_windows, dict) or "feature_eval" not in feature_windows:
                        missing.append("feature_windows")
                    else:
                        windows.update(feature_windows)
                for name, rows in (beta_candles or {}).items():
                    if rows:
                        windows[f"risk_beta:{name}"] = min(row[0] - timeframe for row in rows)
                if execution_policy is not None and getattr(execution_policy, "enabled", False) and d1_candles:
                    windows["execution_d1"] = min(candle.time for candle in d1_candles[-90:])
                if any(type(value) is not int or value > candle_close for value in windows.values()):
                    missing.append("invalid_window_timestamp")
                    windows = {name: value for name, value in windows.items()
                               if type(value) is int and value <= candle_close}
            except (TypeError, ValueError, AttributeError, IndexError):
                windows, missing = ({"strategy": strategy_start}, ["input_windows"]) if strategy_start is not None else (
                    {}, ["strategy_candles"])
            evaluation = {**evaluation, "strategy_information_start": strategy_start,
                          "information_start": min(windows.values()) if not missing else None,
                          "information_windows": windows, "information_missing": missing}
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
            _mark_closing(conn, held, "channel_exit", now)
            conn.execute(update(EV).where(EV.c.id == ev["id"]).values(status="done", outcome="exit_signal"))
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
                or any(plan_cur.get(f"{part['name']}_done") for part in take_profits(plan_cur) if part["name"] != "main")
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
            _mark_closing(conn, held, "weekend_flatten", now)
            conn.execute(update(EV).where(EV.c.id == ev["id"]).values(status="done", outcome="weekend_flatten"))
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
                   or (_daily_loss_blocker(equity, equity_at, now, caps.daily_loss if caps else 0.05, venue=venue, account=account)
                       if mode == "live" or daily_loss == "halt" else None)
                   or ("brain_gate:" + ",".join(would_block) if gate_mode == "enforce" and would_block else None))
    if entry and not blocked:
        try:
            return _reserve(ev, evaluation, mode, features, equity, quote_to_account, beta_candles, broker, now,
                            pair_policy, caps, cluster, would_block, planned, execution_plan=plan, entry_context=entry_context)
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
             execution_plan=None, entry_context=None):
    side = evaluation["side"]
    if execution_plan is not None:
        execution_plan = {**execution_plan, "signal_timeframe": ev["timeframe"]}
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
                POS.c.execution_plan,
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
            require_entries_allowed(s, entry_environment(ev["venue"], mode))  # HALT, then DB switch, under the account lock
        if pair_policy != "per_plugin" and _active(conn, ev["account"], ev["symbol"]) is not None:
            raise AdmissionRejected("pair already occupied")  # one position per pair (account lock held)
        try:
            conn.execute(insert(POS).values(
                id=pid, venue=ev["venue"], account=ev["account"], symbol=ev["symbol"], strategy=ev["strategy"],
                side=side, status=initial_status, size=evaluation["size"], entry=evaluation["entry"],
                stop=evaluation["SL"], target=evaluation["TP"], risk=risk, notional=notional,
                stop_on_broker=False, order_id=key, trace_id=ev["id"], epoch_id=ev.get("epoch_id"),
                execution_plan={**(execution_plan or {}), "entry_environment": entry_environment(ev["venue"], mode)} if ev["venue"] == "exness" else execution_plan))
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
    return _submit({**ev, "position_id": pid}, broker, now, entry_context=entry_context)


def _entry_values(pos, context):
    entry = float(context.get("entry", pos["entry"]))
    distance = (entry - float(pos["stop"])) * (1 if pos["side"] == "long" else -1)
    q = context["conversion"]
    if not math.isfinite(distance) or distance <= 0 or not math.isfinite(q) or q <= 0:
        raise AdmissionRejected("entry, stop or conversion unavailable")
    size = float(pos["size"])
    if distance * size * q > float(pos["risk"]):
        size = float(pos["risk"]) / (distance * q)
    if not math.isfinite(size) or size <= 0:
        raise AdmissionRejected("entry size unavailable")
    return dict(entry=entry, size=size, risk=distance * size * q, notional=entry * size * q)


def _check_entry_exposure(conn, pos, context, values):
    rows = conn.execute(select(POS).where(POS.c.account == pos["account"], POS.c.id != pos["id"],
                                         POS.c.status.in_(ACTIVE))).mappings()
    exposures = [Exposure(p["symbol"], p["side"], 0.0 if _is_be_locked(p) else p["risk"], p["notional"]) for p in rows]
    caps = context["caps"]
    limits = {} if caps is None else dict(portfolio_limit=caps.risk_total, order_limit=caps.risk_per_trade,
                                         beta_limit=caps.beta_max, notional_limit=caps.gross_max, pair_limit=caps.risk_per_pair)
    check_admission(context["equity"], exposures, Exposure(pos["symbol"], pos["side"], values["risk"], values["notional"]),
                    context["beta"], context["candle_close"], context["timeframe"],
                    allow_same_pair=context["allow_same_pair"], cluster=context["cluster"], **limits)


def _submit(ev, broker, now, *, entry_context=None):
    """Reconcile by idempotency key BEFORE submitting; unknown broker state keeps the reservation."""
    with db.Session() as s:
        pos = s.execute(select(POS).where(POS.c.id == ev["position_id"])).mappings().one()
    if pos["status"] != "pending":
        _done(ev["id"], pos["status"])
        return {"status": pos["status"]}
    plan = dict(pos["execution_plan"]) if isinstance(pos.get("execution_plan"), dict) else None
    exness = getattr(broker, "leg_reconciliation", False)
    manifest = (plan or {}).get("exness_legs") or {}
    all_unsent = bool(manifest) and all(leg.get("state") == "unsent" for leg in manifest.values())
    try:
        found = broker.find_order(pos["order_id"])
        if found is not None:
            return _adopt(ev, pos, found, now)
        max_close = ev["candle_close"] + ev["timeframe"]
        if plan and plan.get("expires_at"):
            max_close = max(max_close, int(plan["expires_at"]) + 3600)
        if now >= max_close:
            if exness and ev.get("phase") == "submitting" and not all_unsent:
                return {"status": "retry", "reason": "legacy submit outcome unknown"}
            return _cancel(ev, pos, "signal window expired")
        if exness and ev.get("phase") == "submitting" and not all_unsent:
            return {"status": "retry", "reason": "legacy submit outcome unknown"}

        context = entry_context(pos, ev) if entry_context else None
        sizing = _entry_values(pos, context) if context else None
        if sizing:
            pos = {**pos, **sizing}

        def intent(leg=None, stop=None, quote=None, evidence=None):
            checked_values = sizing
            if context and quote:
                actual_ref = float(quote["ask" if pos["side"] == "long" else "bid"])
                direction = 1 if pos["side"] == "long" else -1
                actual_risk = (actual_ref - float(stop)) * direction * pos["size"] * context["conversion"]
                if not math.isfinite(actual_risk) or actual_risk <= 0:
                    raise AdmissionRejected("dispatch quote crossed stop")
                checked_values = {**sizing, "risk": max(sizing["risk"], actual_risk),
                                  "notional": max(sizing["notional"], actual_ref * pos["size"] * context["conversion"])}
            with _locked(pos["account"]) as conn:
                current = conn.execute(select(POS).where(POS.c.id == pos["id"])).mappings().one()
                if current["status"] != "pending":
                    raise RuntimeError("Entry no longer pending")
                current_plan = dict(current["execution_plan"] or {})
                with OrmSession(bind=conn) as session:
                    try:
                        mode = ("live" if getattr(broker.client, "is_live", False) else "demo") if exness else None
                        require_entries_allowed(session, current_plan.get("entry_environment") or entry_environment(pos["venue"], mode))
                    except RuntimeError as exc:
                        raise AdmissionRejected(str(exc)) from exc
                if leg:
                    legs = dict(current_plan.get("exness_legs") or {})
                    if leg in legs and legs[leg].get("state") != "unsent":
                        raise RuntimeError("Leg already authorized; reconcile first")
                    evidence = evidence or {}
                    legs[leg] = {**legs.get(leg, {}), "state": "submitting", "at": evidence.get("submitted_at") or now, "stop": stop,
                                 **{key: evidence[key] for key in ("before_ids", "request") if key in evidence}}
                    current_plan["exness_legs"] = legs
                    conn.execute(update(POS).where(POS.c.id == pos["id"]).values(execution_plan=current_plan))
                if context:
                    _check_entry_exposure(conn, current, context, checked_values)
                    conn.execute(update(POS).where(POS.c.id == pos["id"]).values(**checked_values))
                conn.execute(update(EV).where(EV.c.id == ev["id"]).values(phase="submitting"))

        def accepted(leg, pid):
            with _locked(pos["account"]) as conn:
                current = conn.execute(select(POS).where(POS.c.id == pos["id"])).mappings().one()
                current_plan = dict(current["execution_plan"] or {})
                current_plan["exness_legs"][leg].update(state="accepted", response_pid=pid)
                conn.execute(update(POS).where(POS.c.id == pos["id"]).values(execution_plan=current_plan))

        def prepare_manifest(legs, skipped):
            with _locked(pos["account"]) as conn:
                current = conn.execute(select(POS).where(POS.c.id == pos["id"])).mappings().one()
                current_plan = dict(current["execution_plan"] or {})
                existing = current_plan.get("exness_legs") or {}
                if current["status"] != "pending" or any(leg.get("state") != "unsent" for leg in existing.values()):
                    raise RuntimeError("Entry already prepared")
                for part in take_profits(current_plan):
                    current_plan.pop(f"{part['name']}_skipped", None)
                current_plan.update({f"{name}_skipped": True for name in skipped})
                if legs:
                    current_plan["exness_legs"] = legs
                else:
                    current_plan.pop("exness_legs", None)
                conn.execute(update(POS).where(POS.c.id == pos["id"]).values(execution_plan=current_plan))

        if not exness:
            intent()
        kwargs = dict(intent=intent, accepted=accepted) if exness else {}
        if plan and plan.get("partial_enabled") and hasattr(broker, "submit_dynamic"):
            if exness:
                kwargs.update(parts=take_profits(plan), prepare_manifest=prepare_manifest)
            found = broker.submit_dynamic(pos["order_id"], pos["symbol"], pos["side"], pos["size"], pos["stop"],
                                          plan.get("tp1"), plan.get("tp2"), split=True, **kwargs)
        else:
            found = broker.submit(pos["order_id"], pos["symbol"], pos["side"], pos["size"], pos["stop"], pos["target"], **kwargs)
        if found.get("status") == "rejected":
            return _cancel(ev, pos, "broker rejected")
        if exness:
            with db.Session() as session:
                pos = session.execute(select(POS).where(POS.c.id == pos["id"])).mappings().one()
            found = broker.find_order(pos["order_id"])
            if found is None:
                return {"status": "retry", "reason": "awaiting Exness snapshot"}
    except AdmissionRejected as exc:
        return _cancel(ev, pos, str(exc))
    except Exception as exc:
        return {"status": "retry", "reason": type(exc).__name__}
    return _adopt(ev, pos, found, now)


def _adopt(ev, pos, found, now):
    if found.get("recovered_legs"):
        return {"status": "retry", "reason": "recovered broker legs require reconciliation"}
    legs = {name: dict(leg) for name, leg in ((pos.get("execution_plan") or {}).get("exness_legs") or {}).items()}
    if pos["venue"] == "exness" and found.get("unprotected") and len(legs) == 1:
        submitted_at = next(iter(legs.values())).get("at")
        if type(submitted_at) in (int, float) and math.isfinite(submitted_at) and submitted_at > 0 and now < submitted_at + 60:
            return {"status": "retry", "reason": "broker stop not confirmed"}
    unsent = [name for name, leg in legs.items() if leg_never_opened(leg)]
    missing = list(found.get("unresolved") or []) + unsent
    if any("before_ids" in leg for leg in legs.values()) and not found.get("known_complete"):
        return {"status": "retry", "reason": "broker legs not fully confirmed"}
    if any("before_ids" in leg for leg in legs.values()) and not found.get("closed") and found.get("unresolved"):
        sent_times = [leg.get("at") for leg in legs.values() if not leg_never_opened(leg)]
        if (not found.get("open_ids") or not found.get("known_complete") or not sent_times
                or any(type(stamp) not in (int, float) or not math.isfinite(stamp) for stamp in sent_times)
                or now < max(sent_times) + 30):
            return {"status": "retry", "reason": "broker legs not fully confirmed"}
    if not found.get("complete", True) and not found.get("open_ids"):
        return {"status": "retry", "reason": "broker outcome unknown"}
    plan = dict(pos["execution_plan"]) if isinstance(pos.get("execution_plan"), dict) else None
    names = [part["name"] for part in take_profits(pos.get("execution_plan") or {})]
    names += [name for name in legs if name not in names]
    open_ids = found.get("open_ids") or ()
    first_open = next((found.get("leg_ids", {}).get(name) for name in names
                       if found.get("leg_ids", {}).get(name) in open_ids), None)
    values = dict(
        status="closing" if found.get("closed") else "open",
        broker_order_id=found.get("broker_order_id") or first_open,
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
        values["notional"] = float(pos["notional"]) * entry_px / float(pos["entry"])
    if stop_px != float(pos["stop"]):
        values["stop"] = stop_px
    if found.get("fill_price") is not None or stop_px != float(pos["stop"]):
        old_dist = abs(float(pos["entry"]) - float(pos["stop"]))
        new_dist = abs(entry_px - stop_px)
        if old_dist > 0 and new_dist > 0:
            values["risk"] = float(pos["risk"]) * (new_dist / old_dist)
    if unsent:
        try:
            volumes = {name: float(leg["request"]["volume"]) for name, leg in legs.items()}
            if any(not math.isfinite(volume) or volume <= 0 for volume in volumes.values()):
                raise ValueError("invalid volume")
            fraction = sum(volume for name, volume in volumes.items() if name not in unsent) / sum(volumes.values())
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            return {"status": "retry", "reason": "unknown unsent volume"}
        for name in unsent:
            if legs[name].get("state") == "not_opened":
                legs[name]["unopened_reduction"] = {
                    field: float(values.get(field, pos[field])) * volumes[name] / sum(volumes.values())
                    for field in ("size", "risk", "notional")}
        for field in ("size", "risk", "notional"):
            values[field] = float(values.get(field, pos[field])) * fraction
    if plan is not None:
        if legs:
            plan["exness_legs"] = legs
        plan["stage"] = "open"
        plan["initial_stop"] = stop_px
        plan["risk_dist"] = abs(entry_px - stop_px)
        if found.get("fill_price") is not None:
            plan["fill_entry"] = entry_px
        if stop_px != float(pos["stop"]):
            plan["current_stop"] = stop_px
        if "split_legs" in found:
            plan["split_legs"] = bool(found["split_legs"])
            if plan.get("partial_enabled") and not plan["split_legs"]:
                plan["single_leg_fallback"] = True
            for name, pid in found.get("leg_ids", {}).items():
                if name in plan.get("exness_legs", {}):
                    plan["exness_legs"][name]["pid"] = pid
        if "single_leg_fallback" in found:
            plan["single_leg_fallback"] = bool(found["single_leg_fallback"])
        tp1_pid = found.get("tp1_broker_order_id")
        if tp1_pid and not str(tp1_pid).startswith("pending:"):
            plan["tp1_broker_order_id"] = str(tp1_pid)
        values["execution_plan"] = plan
    with _locked(pos["account"]) as conn:
        current = conn.execute(select(POS).where(POS.c.id == pos["id"], POS.c.status == "pending")).mappings().first()
        if not current or current["execution_plan"] != pos["execution_plan"]:
            return {"status": "retry", "reason": "position changed during reconciliation"}
        if pos["venue"] == "exness" and found.get("leg_ids"):
            ids = set(found["leg_ids"].values())
            others = conn.execute(select(POS).where(POS.c.account == pos["account"], POS.c.venue == "exness", POS.c.id != pos["id"])).mappings().all()
            for other in others:
                other_plan = other["execution_plan"] or {}
                claimed = {str(value) for value in (other["broker_order_id"], other_plan.get("tp1_broker_order_id")) if value}
                claimed.update(str(value) for leg in (other_plan.get("exness_legs") or {}).values()
                               for value in (leg.get("pid"), leg.get("response_pid")) if value)
                if ids & claimed:
                    return {"status": "retry", "reason": "broker position already claimed"}
        res = conn.execute(update(POS).where(POS.c.id == pos["id"], POS.c.status == "pending").values(**values))
        if res.rowcount != 1:
            return {"status": "retry", "reason": "position no longer pending"}
        if res.rowcount == 1:
            pos_notif = {**pos, **values, **{key: found[key] for key in ("open_fee",) if key in found}}
            with OrmSession(bind=conn) as s:
                if not found.get("closed"):
                    notify_runner_open(s, pos_notif, entry_px, stop_px, pos["target"], now)
                    if missing:
                        notify_runner_partial_submission(s, pos_notif, missing)
                s.flush()
    if found.get("closed"):
        _done(ev["id"], "closed")
        return _finalize({**pos, **values}, found.get("net_pnl"), "broker_reconcile", now, "broker_exit",
                         paper_notified=found.get("paper_exit_reason") not in (None, "runner"),
                         broker_closed_at=found.get("broker_closed_at"), deal_time=found.get("deal_time"),
                         missing_close_costs=found.get("missing_close_costs"), inferred_reason=found.get("inferred_close_reason"),
                         notification_details=found)
    _done(ev["id"], "opened")
    return {"status": "opened", "position_id": pos["id"], "stop_on_broker": bool(found.get("stop_attached"))}

def _cancel(ev, pos, reason, *, expected_plan=None):
    with _locked(pos["account"]) as conn:
        current = conn.execute(select(POS).where(POS.c.id == pos["id"])).mappings().one()
        if expected_plan is not None and current["execution_plan"] != expected_plan:
            return {"status": "retry", "reason": reason}
        legs = (current["execution_plan"] or {}).get("exness_legs") or {}
        if any(not leg_never_opened(leg) for leg in legs.values()):
            return {"status": "retry", "reason": reason}
        conn.execute(update(POS).where(POS.c.id == pos["id"], POS.c.status == "pending").values(status="cancelled"))
    _done(ev["id"], reason)
    return {"status": "cancelled", "reason": reason}

# --- exits, stops, labels --------------------------------------------------------------------
def _mark_closing(conn, pos, reason, now):
    pos = conn.execute(select(POS).where(POS.c.id == pos["id"])).mappings().one()
    if pos["status"] == "open":
        plan = {**(pos["execution_plan"] or {}), "notification_close_reason": reason, "closing_since": now}
        conn.execute(update(POS).where(POS.c.id == pos["id"], POS.c.status == "open")
                     .values(status="closing", execution_plan=plan))
    return (pos["execution_plan"] or {}).get("notification_close_reason", reason)


def close_position(position_id, reason, broker, now=None):
    """Protective/channel exit. Deliberately ignores HALT and health. Idempotent by close key."""
    now = _now(now)
    with db.Session() as s:
        pos = s.execute(select(POS).where(POS.c.id == position_id)).mappings().one()
    if pos["status"] not in ("open", "closing"):
        return {"status": pos["status"]}
    with _locked(pos["account"]) as conn:
        current = conn.execute(select(POS).where(POS.c.id == position_id)).mappings().one()
        if current["status"] not in ("open", "closing"):
            return {"status": current["status"]}
        reason = _mark_closing(conn, current, reason, now)
        retry = (current["execution_plan"] or {}).get("manual_retry") or {}
        retry = retry if retry.get("pending_ids") else {}

    attempt_tokens = {}
    prior_attempts = {}

    def intent(pid, submitted_at=None):
        with _locked(pos["account"]) as conn:
            current = conn.execute(select(POS).where(POS.c.id == position_id)).mappings().one()
            updated = dict(current["execution_plan"] or {})
            sent = list(updated.get("close_requested_ids") or [])
            permit = dict(updated.get("manual_retry") or {})
            attempts = dict(updated.get("close_attempt_tokens") or {})
            is_retry = bool(retry)
            if (current["status"] != "closing" or (not is_retry and pid in sent)
                    or (is_retry and (permit.get("token") != retry.get("token")
                        or pid not in permit.get("pending_ids", [])
                        or attempts.get(pid) != (permit.get("attempt_tokens") or {}).get(pid)))):
                raise RuntimeError("Close already authorized; reconcile first")
            token = str(uuid.uuid4())
            records = dict(updated.get("close_attempts") or {})
            if is_retry:
                prior_attempts[pid] = (pid in sent, attempts.get(pid), records.get(pid), updated.get("notification_close_reason"))
                history = dict(updated.get("close_attempt_history") or {})
                history[pid] = [*(history.get(pid) or []), {"token": attempts.get(pid), "record": records.get(pid)}]
                updated["close_attempt_history"] = history
                permit["pending_ids"] = [item for item in permit["pending_ids"] if item != pid]
                updated["manual_retry"] = permit
                updated["notification_close_reason"] = "manual"
            attempts[pid] = token
            updated["close_attempt_tokens"] = attempts
            updated["close_requested_ids"] = sent if pid in sent else [*sent, pid]
            records[pid] = {"submitted_at": submitted_at if submitted_at is not None else time.time(), "outcome": "unknown"}
            updated["close_attempts"] = records
            conn.execute(update(POS).where(POS.c.id == position_id).values(execution_plan=updated))
            attempt_tokens[pid] = token
            return True

    def not_sent(pid):
        with _locked(pos["account"]) as conn:
            current = conn.execute(select(POS).where(POS.c.id == position_id)).mappings().one()
            plan = dict(current["execution_plan"] or {})
            attempts = dict(plan.get("close_attempt_tokens") or {})
            if current["status"] == "closing" and attempts.get(pid) == attempt_tokens.get(pid) and pid in attempt_tokens:
                previous = prior_attempts.get(pid)
                if previous and previous[1] is not None:
                    attempts[pid] = previous[1]
                else:
                    attempts.pop(pid)
                plan["close_attempt_tokens"] = attempts
                if not previous or not previous[0]:
                    plan["close_requested_ids"] = [p for p in plan.get("close_requested_ids", []) if p != pid]
                records = dict(plan.get("close_attempts") or {})
                if previous:
                    if previous[2] is not None:
                        records[pid] = previous[2]
                    else:
                        records.pop(pid, None)
                    permit = dict(plan.get("manual_retry") or {})
                    if permit.get("token") == retry.get("token"):
                        permit["pending_ids"] = [*permit.get("pending_ids", []), pid]
                        plan["manual_retry"] = permit
                        if all(attempts.get(item) == (permit.get("attempt_tokens") or {}).get(item)
                               for item in permit.get("open_ids", [])):
                            plan["notification_close_reason"] = previous[3]
                else:
                    records[pid] = {**records.get(pid, {}), "outcome": "not_sent"}
                plan["close_attempts"] = records
                conn.execute(update(POS).where(POS.c.id == position_id).values(execution_plan=plan))

    def outcome(pid, result, status_code=None, broker_code=None):
        if pid not in attempt_tokens:
            return
        status_code = status_code if type(status_code) is int and 100 <= status_code <= 599 else None
        with _locked(pos["account"]) as conn:
            current = conn.execute(select(POS).where(POS.c.id == position_id)).mappings().one()
            plan = dict(current["execution_plan"] or {})
            if (plan.get("close_attempt_tokens") or {}).get(pid) != attempt_tokens[pid]:
                return
            records = dict(plan.get("close_attempts") or {})
            records[pid] = {**records.get(pid, {}), "outcome": result, "status_code": status_code}
            if type(broker_code) is int and 0 <= broker_code <= 999999999:
                records[pid]["broker_code"] = broker_code
            plan["close_attempts"] = records
            conn.execute(update(POS).where(POS.c.id == position_id).values(execution_plan=plan))

    try:
        kwargs = {"intent": intent, "not_sent": not_sent, "outcome": outcome} if getattr(broker, "leg_reconciliation", False) else {}
        if retry and getattr(broker, "leg_reconciliation", False):
            kwargs["retry"] = retry
        if getattr(broker, "supports_close_reason", False) and reason == "manual":
            kwargs["reason"] = "manual"
        res = broker.close(pos["order_id"] + ":close", pos["symbol"], pos["side"], pos["size"], **kwargs)
    except Exception as exc:  # stays 'closing' (still counted as exposure); recover() retries
        if pos["venue"] == "exness":
            _alert_close_uncertain(pos, now)
        return {"status": "closing", "reason": type(exc).__name__}
    if res.get("retry_changed"):
        with _locked(pos["account"]) as conn:
            current = conn.execute(select(POS).where(POS.c.id == position_id)).mappings().one()
            plan = dict(current["execution_plan"] or {})
            if (plan.get("manual_retry") or {}).get("token") == retry.get("token"):
                plan["manual_retry"] = {}
                plan["manual_recheck"] = {"state": "changed"}
                conn.execute(update(POS).where(POS.c.id == position_id).values(execution_plan=plan))
    if res.get("closed") is False:
        if pos["venue"] == "exness":
            _alert_close_uncertain(pos, now)
        return {"status": "closing", "reason": "broker close outcome unknown; reconcile before retry"}
    if retry and attempt_tokens:
        reason = "manual"
    return _finalize(pos, res.get("net_pnl"), res.get("source") or "broker_close", now, reason,
                     paper_notified=res.get("paper_exit_reason") not in (None, "runner"),
                     broker_closed_at=res.get("broker_closed_at"), deal_time=res.get("deal_time"),
                     missing_close_costs=res.get("missing_close_costs"), inferred_reason=res.get("inferred_close_reason"),
                     notification_details=res)

def _finalize(pos, net_pnl, source, now, reason, paper_notified=False, broker_closed_at=None, deal_time=None, missing_close_costs=None, inferred_reason=None, notification_details=None):
    if net_pnl is not None and not math.isfinite(net_pnl):
        net_pnl = None
    with _locked(pos["account"]) as conn:
        current = conn.execute(select(POS).where(POS.c.id == pos["id"])).mappings().one()
        plan = dict(current["execution_plan"] or {})
        closed_at = now
        if pos["venue"] == "exness":
            plan["close_reconciled_at"] = now
            plan["inferred_close_reason"] = inferred_reason or (
                "runner_channel_exit" if reason == "channel_exit" and plan.get("close_requested_ids") else "unknown")
            if type(broker_closed_at) is int and broker_closed_at > 0:
                plan["deal_time"] = deal_time if deal_time is not None else broker_closed_at
                closed_at = broker_closed_at
            plan["missing_close_costs"] = missing_close_costs if missing_close_costs is not None else ["commission", "swap"]
            plan["close_deals_complete"] = (notification_details or {}).get("close_deals_complete") is True
            plan["net_pnl_incomplete"] = bool(plan["missing_close_costs"])
        cur = conn.execute(update(POS).where(POS.c.id == pos["id"], POS.c.status.in_(("open", "closing")))
                           .values(status="closed", closed_at=closed_at, net_pnl=net_pnl, execution_plan=plan))
        if cur.rowcount == 1:
            with OrmSession(bind=conn) as s:
                if plan.get("close_unknown_alerted"):
                    notify_runner_close_uncertain(s, current, resolved=True)
                if pos["trace_id"] and type(broker_closed_at) is int:
                    trace = s.get(EvaluationTrace, pos["trace_id"])
                    if trace is not None and isinstance(trace.snapshot, dict) and trace.as_of <= broker_closed_at <= now:
                        trace.snapshot = {**trace.snapshot, "broker_closed_at": broker_closed_at}
                if net_pnl is not None and pos["trace_id"]:
                    trace = s.get(EvaluationTrace, pos["trace_id"])
                    if trace is not None:
                        label_closed_order(trace, order_id=pos["order_id"], status="closed", closed_at=closed_at,
                                           net_pnl=net_pnl, initial_risk=pos["risk"], source=source)
                if not paper_notified:
                    details = {key: value for key, value in (notification_details or {}).items()
                               if key in ("exit_price", "close_fee", "funding", "swap", "leg_summaries")}
                    notify_runner_close(s, {**current, **details, "execution_plan": plan, "closed_at": closed_at}, net_pnl, reason, now)
                s.flush()
    return {"status": "closed", "reason": reason}

def _alert_close_uncertain(pos, now):
    with _locked(pos["account"]) as conn:
        current = conn.execute(select(POS).where(POS.c.id == pos["id"], POS.c.status == "closing")).mappings().first()
        if not current:
            return
        plan = dict(current["execution_plan"] or {})
        since = plan.get("closing_since")
        if not isinstance(since, (int, float)) or not math.isfinite(since):
            plan["closing_since"] = now
        elif now >= since + 900 and not plan.get("close_unknown_alerted"):
            with OrmSession(bind=conn) as session:
                notify_runner_close_uncertain(session, current)
                session.flush()
            plan["close_unknown_alerted"] = True
        conn.execute(update(POS).where(POS.c.id == pos["id"]).values(execution_plan=plan))

def _reconcile_closed_costs(pos, broker, now):
    plan = pos["execution_plan"] or {}
    if not plan.get("net_pnl_incomplete") or plan.get("fee_data_available") or now < plan.get("cost_checked_at", 0) + 900:
        return
    try:
        found = broker.find_order(pos["order_id"])
    except Exception:
        return
    if not found or not found.get("closed") or found.get("missing_close_costs") is None:
        return
    with _locked(pos["account"]) as conn:
        current = conn.execute(select(POS).where(POS.c.id == pos["id"], POS.c.status == "closed")).mappings().first()
        if not current:
            return
        plan = dict(current["execution_plan"] or {})
        if not plan.get("net_pnl_incomplete"):
            return
        plan["cost_checked_at"] = now
        plan["missing_close_costs"] = found["missing_close_costs"]
        if not found["missing_close_costs"]:
            plan["fee_data_available"] = True
            plan["net_pnl_requires_reconciliation"] = True
        conn.execute(update(POS).where(POS.c.id == pos["id"]).values(execution_plan=plan))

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
                                # Demo claims persist their own pending target before HTTP.
                                if "exness_stop_intents" not in plan:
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
    should_notify = res.get("updated") is True if pos["venue"] in ("exness", "mexc") else True
    return _commit_stop(pos, next_stop, new_stop, trail_activated, should_notify, now)


def _commit_stop(pos, next_stop, new_stop, trail_activated, notify, now):
    with _locked(pos["account"]) as conn:
        cur = conn.execute(select(POS).where(POS.c.id == pos["id"])).mappings().first()
        if not cur or cur["status"] != "open":
            return False
        if (cur["side"] == "long" and next_stop <= float(cur["stop"]) + 1e-9) or (
            cur["side"] == "short" and next_stop >= float(cur["stop"]) - 1e-9
        ):
            return False
        plan = dict(cur.get("execution_plan") or {})
        if plan.get("exness_stop_intents"):
            return False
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
        should_notify = notify or (had_pending and pos["venue"] in ("exness", "mexc"))
        if upd.rowcount == 1 and should_notify:
            with OrmSession(bind=conn) as s:
                notify_runner_stop_update(s, {**cur, "execution_plan": plan}, float(cur["stop"]), next_stop, _now(now))
                s.flush()
    return True


def advance_execution(*, account, symbol, sub_candles, quote, quote_at, broker, now=None, cost_to_risk=None,
                      strategy=None, entry_context=None):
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
        if not plan or (strategy is not None and pos["strategy"] != strategy):
            continue
        if pos["status"] == "staging":
            try:
                with _locked(account) as conn, OrmSession(bind=conn) as session:
                    require_entries_allowed(session, plan.get("entry_environment") or entry_environment(pos["venue"]))
            except RuntimeError as exc:
                _cancel_staging(account, pos["id"], now, f"blocked_during_staging:{exc}")
                out.append({"status": "cancelled", "reason": str(exc)})
                continue
            dec = evaluate_staged_entry(plan, pos["side"], sub_candles, now, cost_to_risk=cost_to_risk)
            if dec["action"] == "wait":
                if dec["bars_waited"] != plan.get("bars_waited"):
                    with _locked(account) as conn:
                        current = conn.execute(select(POS).where(POS.c.id == pos["id"], POS.c.status == "staging")).mappings().first()
                        if not current or current["execution_plan"] != pos["execution_plan"]:
                            continue
                        plan = dict(current["execution_plan"] or {})
                        plan["bars_waited"] = dec["bars_waited"]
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
                        current = conn.execute(select(POS).where(POS.c.id == pos["id"], POS.c.status == "staging")).mappings().first()
                        if not current or current["execution_plan"] != pos["execution_plan"]:
                            continue
                        plan = dict(current["execution_plan"] or {})
                        with OrmSession(bind=conn) as s:
                            require_entries_allowed(s, plan.get("entry_environment") or entry_environment(pos["venue"]))
                        plan["stage"] = "pending"
                        plan["fill_reason"] = dec["reason"]
                        plan["fill_entry"] = dec["ref_price"]
                        plan["bars_waited"] = dec["bars_waited"]
                        if not conn.execute(
                            update(POS).where(POS.c.id == pos["id"], POS.c.status == "staging")
                            .values(status="pending", entry=dec["ref_price"], execution_plan=plan)
                        ).rowcount:
                            continue
                except Exception as exc:
                    _cancel_staging(account, pos["id"], now, f"blocked_during_staging:{exc}")
                    out.append({"status": "cancelled", "reason": str(exc)})
                    continue
                with db.Session() as session:
                    event = session.execute(select(EV).where(EV.c.position_id == pos["id"])).mappings().first()
                ev_stub = {
                    "id": event["id"] if event else None,
                    "position_id": pos["id"],
                    "candle_close": int(plan.get("signal_close") or now),
                    "timeframe": int(event["timeframe"] if event else plan.get("signal_timeframe") or 14400),
                }
                out.append(_submit(ev_stub, broker, now, entry_context=entry_context))
        elif pos["status"] == "open":
            if (
                plan.get("partial_enabled")
                and not plan.get("split_legs")
                and not plan.get("single_leg_fallback")
                and quote is not None
                and quote_at is not None
                and now - quote_at <= 30
            ):
                px = float(quote["bid"]) if pos["side"] == "long" else float(quote["ask"])
                for part in take_profits(plan):
                    if part["name"] == "main" or part.get("price") is None:
                        continue
                    hit = px >= float(part["price"]) if pos["side"] == "long" else px <= float(part["price"])
                    if hit and hasattr(broker, "partial_close"):
                        result = _partial(pos, broker, now, part=part, apply_stop=False)
                        if result:
                            out.append(result)
            if pos["venue"] != "exness":
                with db.Session() as session:
                    pos = session.execute(select(POS).where(POS.c.id == pos["id"])).mappings().one()
                plan = pos.get("execution_plan") or {}
            if pos["venue"] != "exness" and plan.get("tp1_be_stop") is not None:
                be_stop = float(plan["tp1_be_stop"])
                needs_be = (
                    (pos["side"] == "long" and float(pos["stop"]) < be_stop - 1e-9)
                    or (pos["side"] == "short" and float(pos["stop"]) > be_stop + 1e-9)
                )
                if needs_be:
                    _apply_trailing_stop(pos, be_stop, broker, now=now)
    return out


def _tp1_be_stop(pos, plan):
    direction = 1 if pos["side"] == "long" else -1
    risk_dist = float(plan.get("risk_dist") or abs(float(pos["entry"]) - float(plan.get("initial_stop") if plan.get("initial_stop") is not None else pos["stop"])))
    return float(pos["entry"]) + direction * 0.10 * risk_dist


def _partial(pos, broker, now, *, recover_only=False, part=None, apply_stop=True):
    # PaperCommand is committed with the wallet mutation, so replay cannot cut twice.
    with _locked(pos["account"]) as conn:
        current = conn.execute(select(POS).where(POS.c.id == pos["id"])).mappings().one()
        plan = dict(current["execution_plan"] or {})
        part = part or next((item for item in take_profits(plan) if item["name"] == "tp1"), None)
        if not part:
            return None
        name = part["name"]
        if current["status"] != "open" or plan.get(f"{name}_done") or plan.get(f"{name}_skipped") or plan.get("single_leg_fallback"):
            return None
        if recover_only and not plan.get(f"{name}_pending"):
            return None
        plan[f"{name}_pending"] = True
        conn.execute(update(POS).where(POS.c.id == pos["id"]).values(execution_plan=plan))
    dynamic = name != "tp1" or len(take_profits(plan)) > 2 or part["fraction"] != 0.5
    result = (broker.find_partial(pos["order_id"], name) if dynamic else broker.find_partial(pos["order_id"])) if hasattr(broker, "find_partial") else None
    if result is None:
        if recover_only:
            return None
        kwargs = {"name": name, "parts": take_profits(plan)} if dynamic else {}
        result = broker.partial_close(pos["order_id"], pos["symbol"], pos["side"], part["fraction"], **kwargs)
    with _locked(pos["account"]) as conn:
        cur = conn.execute(select(POS).where(POS.c.id == pos["id"])).mappings().one()
        plan = dict(cur["execution_plan"] or {})
        if cur["status"] != "open" or not plan.pop(f"{name}_pending", False):
            return None
        if result["status"] == "skipped":
            plan[f"{name}_skipped"] = True
            conn.execute(update(POS).where(POS.c.id == pos["id"]).values(execution_plan=plan))
            return None
        if result["status"] == "single_leg_fallback":
            plan["single_leg_fallback"] = True
            conn.execute(update(POS).where(POS.c.id == pos["id"]).values(execution_plan=plan))
            return None
        if result["status"] != "partial_closed":
            return None
        stop_r = part.get("stop_r")
        initial_stop = plan.get("initial_stop") if plan.get("initial_stop") is not None else cur["stop"]
        risk_dist = float(plan.get("risk_dist") or abs(float(cur["entry"]) - float(initial_stop)))
        be_stop = None if stop_r is None else float(cur["entry"]) + (1 if cur["side"] == "long" else -1) * float(stop_r) * risk_dist
        plan[f"{name}_done"] = True
        if result.get("realized_net") is not None:
            plan["partial_realized_net"] = float(plan.get("partial_realized_net") or 0) + float(result["realized_net"])
        if be_stop is not None:
            previous = plan.get("tp1_be_stop")
            plan["tp1_be_stop"] = (max if cur["side"] == "long" else min)(be_stop, previous) if previous is not None else be_stop
        conn.execute(update(POS).where(POS.c.id == pos["id"]).values(size=float(result["remaining_size"]), execution_plan=plan))
        with OrmSession(bind=conn) as session:
            notify_runner_partial(session, cur, {**result, "tp_name": name}, be_stop, now)
            session.flush()
    if apply_stop and be_stop is not None:
        _apply_trailing_stop({**cur, "execution_plan": plan}, plan["tp1_be_stop"], broker, now=now)
    return {"status": "partial_closed", "position_id": pos["id"], "realized_net": result.get("realized_net")}


def _observe_stop_alerts(pos, now):
    from .exness_feed import workspace_for_mode
    from .exness_mode import demo_account_id, live_account_id
    from .runner_stop import STOP_INTENT_NO_OPID_ALERT_S, TRAIL_STALL_H4_BARS, StopChanges, age_ref

    intents = (pos.get("execution_plan") or {}).get("exness_stop_intents") or {}
    if not intents:
        return
    matching = [mode for mode, account in (("demo", demo_account_id()), ("real", live_account_id()))
                if account and account == pos["account"]]
    workspace_id = workspace_for_mode(matching[0]) if len(matching) == 1 else None
    changes = StopChanges(pos["id"], pos["account"], pos["order_id"], pos["symbol"], pos["side"])
    changes.observe(intents, now)
    with _locked(pos["account"]) as conn:
        cur = conn.execute(select(POS).where(POS.c.id == pos["id"], POS.c.status == "open")).mappings().first()
        if not cur:
            return
        plan = dict(cur.get("execution_plan") or {})
        alerts = dict(plan.get("exness_stop_alerts") or {})
        seen = plan.get("exness_stop_seen") or {}
        changed = False
        with OrmSession(bind=conn) as session:
            for pid, item in (plan.get("exness_stop_intents") or {}).items():
                token = item.get("token")
                if not isinstance(token, str):
                    continue
                token_hash = hashlib.sha256(token.encode()).hexdigest()
                observation = seen.get(pid) or {}
                claimed = item.get("claimed_at")
                if type(claimed) is int and 0 < claimed <= now:
                    first = age_ref(item, observation)
                elif not claimed and observation.get("token_hash") == token_hash and type(observation.get("first_seen_at")) is int:
                    first = age_ref(item, observation)
                else:
                    continue
                kinds = []
                if not item.get("operation_id") and now - first >= STOP_INTENT_NO_OPID_ALERT_S:
                    kinds.append("no_opid")
                candle_start = (first // 14400 + 1) * 14400
                closed_candles = session.execute(select(WorkspaceCandle.time).where(
                    WorkspaceCandle.workspace_id == workspace_id, WorkspaceCandle.symbol == pos["symbol"],
                    WorkspaceCandle.timeframe == "4h", WorkspaceCandle.price_type == "bid",
                    WorkspaceCandle.time >= candle_start, WorkspaceCandle.time <= now - 14400,
                ).limit(TRAIL_STALL_H4_BARS)).all()
                if len(closed_candles) >= TRAIL_STALL_H4_BARS:
                    kinds.append("trail_stall")
                per_pid = dict(alerts.get(pid) or {})
                for kind in kinds:
                    if (per_pid.get(kind) or {}).get("token_hash") == token_hash:
                        continue
                    per_pid[kind] = {"at": now, "token_hash": token_hash}
                    notify_runner_stop_alert(session, cur, pid, kind, token_hash, now)
                    changed = True
                if kinds:
                    alerts[pid] = per_pid
            if changed:
                plan["exness_stop_alerts"] = alerts
                conn.execute(update(POS).where(POS.c.id == pos["id"], POS.c.status == "open").values(execution_plan=plan))
                session.flush()


def _alert_unconfirmed_submission(pos, now):
    with _locked(pos["account"]) as conn:
        current = conn.execute(select(POS).where(POS.c.id == pos["id"], POS.c.status == "pending")).mappings().first()
        if not current:
            return
        legs = (current["execution_plan"] or {}).get("exness_legs") or {}
        if legs and all(leg.get("state") == "unsent" for leg in legs.values()):
            return
        if not legs and not current["broker_order_id"]:
            phase = conn.execute(select(EV.c.phase).where(EV.c.position_id == pos["id"])).scalar()
            if phase != "submitting":
                return
        times = [leg["at"] for leg in legs.values() if leg.get("state") in ("submitting", "accepted", "not_opened")
                 and type(leg.get("at")) in (int, float) and math.isfinite(leg["at"]) and leg["at"] > 0]
        if not times:
            candle = conn.execute(select(EV.c.candle_close).where(EV.c.position_id == pos["id"])).scalar()
            times = [candle] if candle else []
        if times and now < min(times) + 300:
            return
        with OrmSession(bind=conn) as session:
            notify_runner_pending_alert(session, current)
            session.flush()


def approve_legacy_position(position_id, broker_pid, broker, now=None):
    with db.Session() as session:
        pos = session.execute(select(POS).where(POS.c.id == position_id, POS.c.venue == "exness", POS.c.status == "pending")).mappings().first()
        if not pos:
            raise ValueError("Pending Exness position not found")
        legs = {name: leg for name, leg in ((pos["execution_plan"] or {}).get("exness_legs") or {}).items()
                if not leg_never_opened(leg)}
        if len(legs) != 1 or any("before_ids" in leg or leg.get("pid") for leg in legs.values()):
            raise ValueError("Not an unresolved legacy submission")
        ev = session.execute(select(EV).where(EV.c.position_id == position_id)).mappings().first()
    found = broker.find_order(pos["order_id"], approved_pid=str(broker_pid))
    if not found or not found.get("complete") or found.get("closed") or str(broker_pid) not in found.get("open_ids", set()):
        raise ValueError("Candidate no longer uniquely matches an open broker position")
    return _adopt(ev or {"id": pos["trace_id"]}, pos, found, _now(now))


def _recover_exness_tp1(pos, found, broker, now):
    if take_profits(pos.get("execution_plan") or {}):
        with _locked(pos["account"]) as conn:
            current = conn.execute(select(POS).where(POS.c.id == pos["id"], POS.c.status == "open")).mappings().first()
            if not current:
                return
            plan = dict(current.get("execution_plan") or {})
            requested = {str(pid) for pid in plan.get("close_requested_ids") or []}
            changed = False
            for part in take_profits(plan):
                name = part["name"]
                summary = (found.get("leg_summaries") or {}).get(name) or {}
                pid = (found.get("leg_ids") or {}).get(name)
                if (name == "main" or plan.get(f"{name}_done") or not pid or str(pid) in requested
                        or str(summary.get("pid")) != str(pid) or summary.get("at_target") is not True):
                    continue
                stop_r = part.get("stop_r")
                if stop_r is not None:
                    try:
                        risk = float(plan.get("risk_dist") or abs(float(current["entry"]) - float(plan["initial_stop"])))
                        target = float(current["entry"]) + (1 if current["side"] == "long" else -1) * float(stop_r) * risk
                        if not math.isfinite(target) or target <= 0 or not math.isfinite(risk) or risk <= 0:
                            continue
                    except (KeyError, TypeError, ValueError, ArithmeticError):
                        continue
                    tighter = max if current["side"] == "long" else min
                    plan["tp1_be_stop"] = tighter(target, plan.get("tp1_be_stop", target))
                plan[f"{name}_done"] = True
                changed = True
            if changed:
                conn.execute(update(POS).where(POS.c.id == pos["id"]).values(execution_plan=plan))
            target = plan.get("tp1_be_stop")
            if (target is None or plan.get("pending_stop") is not None or not found.get("open_ids")
                    or any(leg.get("stop_sync") for leg in (plan.get("exness_legs") or {}).values())):
                return
            current = {**current, "execution_plan": plan}
        _apply_trailing_stop(current, target, broker, now=now)
        return True
    ids = found.get("leg_ids") or {}
    main_id, tp1_id = ids.get("main"), ids.get("tp1")
    if (found.get("complete") is not True or found.get("closed") or not main_id or not tp1_id
            or main_id == tp1_id or main_id not in (found.get("open_ids") or ())
            or tp1_id in (found.get("open_ids") or ())):
        return
    with _locked(pos["account"]) as conn:
        current = conn.execute(select(POS).where(POS.c.id == pos["id"], POS.c.status == "open")).mappings().first()
        if not current:
            return
        plan = dict(current.get("execution_plan") or {})
        legs = plan.get("exness_legs") or {}
        if (not legs.get("main") or not legs.get("tp1")
                or str(tp1_id) in {str(pid) for pid in plan.get("close_requested_ids") or []}):
            return
        if not plan.get("tp1_done"):
            summary = (found.get("leg_summaries") or {}).get("tp1") or {}
            if str(summary.get("pid")) != str(tp1_id) or summary.get("tp1_at_target") is not True:
                return
            try:
                risk = float(plan.get("risk_dist") or abs(float(current["entry"]) - float(plan["initial_stop"])))
                if not math.isfinite(risk) or risk <= 0:
                    return
                be_stop = _tp1_be_stop(current, {**plan, "risk_dist": risk})
                if not math.isfinite(be_stop) or be_stop <= 0:
                    return
            except (KeyError, TypeError, ValueError, ArithmeticError):
                return
            plan.update(tp1_done=True, tp1_be_stop=be_stop)
            conn.execute(update(POS).where(POS.c.id == pos["id"]).values(execution_plan=plan))
        be_stop = plan.get("tp1_be_stop")
        if (be_stop is None or plan.get("pending_stop") is not None
                or any(leg.get("stop_sync") for leg in legs.values())):
            return
        current = {**current, "execution_plan": plan}
    _apply_trailing_stop(current, be_stop, broker, now=now)
    return True


def _manual_close_recheck(pos, broker, now):
    plan = pos.get("execution_plan") or {}
    request = plan.get("manual_recheck") or {}
    attempts = plan.get("close_attempt_tokens") or {}
    result = {"state": "unavailable", "checked_at": now}
    try:
        if getattr(getattr(broker, "client", None), "is_live", True):
            raise RuntimeError("Demo broker required")
        found = broker.find_order(pos["order_id"])
        if found:
            result["unresolved"] = found.get("unresolved") or []
        if found and found.get("known_complete", found.get("complete")) is True:
            open_ids = {str(pid) for pid in found.get("open_ids", [])}
            manifest = plan.get("exness_legs")
            if manifest:
                open_ids &= {str(leg["pid"]) for leg in manifest.values() if leg.get("pid")}
            open_ids = sorted(open_ids)
            volumes = found.get("open_volumes")
            if (open_ids and isinstance(volumes, dict)
                    and (set(open_ids) <= set(volumes) if manifest else set(open_ids) == set(volumes))):
                result = {"state": "open", "checked_at": now, "token": str(uuid.uuid4()),
                          "open_ids": open_ids, "attempt_tokens": attempts,
                          "open_volumes": {pid: volumes[pid] for pid in open_ids},
                          "open_lots": found.get("open_lots") if set(volumes) == set(open_ids) else None,
                          "unresolved": found.get("unresolved") or []}
            elif found.get("closed") is True:
                result = {"state": "closed", "checked_at": now, "unresolved": found.get("unresolved") or []}
    except Exception:
        logging.getLogger(__name__).warning("manual_close_recheck_failed position_id=%s", pos["id"])
    with _locked(pos["account"]) as conn:
        current = conn.execute(select(POS).where(POS.c.id == pos["id"])).mappings().first()
        current_plan = dict(current["execution_plan"] or {}) if current else {}
        if (current and current["status"] == "closing"
                and (current_plan.get("manual_recheck") or {}).get("request_id") == request.get("request_id")
                and (current_plan.get("close_attempt_tokens") or {}) == attempts):
            current_plan["manual_recheck"] = result
            conn.execute(update(POS).where(POS.c.id == pos["id"]).values(execution_plan=current_plan))


def _not_opened_values(current, manifest, leg, now):
    values = {}
    if current["status"] in ("open", "closing"):
        volumes = [float(item["request"]["volume"]) for item in manifest.values() if not leg_never_opened(item)]
        volume = float(leg["request"]["volume"])
        if not volumes or any(not math.isfinite(value) or value <= 0 for value in volumes):
            raise ValueError("invalid volume")
        fraction = 1 - volume / sum(volumes)
        values.update({field: float(current[field]) * fraction for field in ("size", "risk", "notional")})
        leg["unopened_reduction"] = {field: float(current[field]) - values[field] for field in values}
    leg.update(state="not_opened", not_opened_at=now)
    return values


def _settle_unopened(pos, found, broker, now):
    legs = (pos.get("execution_plan") or {}).get("exness_legs") or {}
    if len(legs) < 2 or not hasattr(broker, "probe_unopened"):
        return False
    changed = False
    for name in found.get("unresolved") or []:
        leg = legs.get(name) or {}
        if (leg.get("state") not in ("submitting", "accepted") or leg.get("pid")
                or not isinstance(leg.get("at"), (int, float)) or now < leg["at"] + 900
                or now < (leg.get("last_probe_at") or 0) + 300):
            continue
        try:
            result = broker.probe_unopened(pos, leg, now)
        except Exception:
            logging.getLogger(__name__).warning("runner_unopened_probe_failed position_id=%s leg=%s", pos["id"], name)
            result = None
        with _locked(pos["account"]) as conn:
            current = conn.execute(select(POS).where(POS.c.id == pos["id"], POS.c.status.in_(("pending", "open", "closing")))).mappings().first()
            if not current:
                continue
            plan = dict(current["execution_plan"] or {})
            manifest = {key: dict(value) for key, value in (plan.get("exness_legs") or {}).items()}
            current_leg = manifest.get(name) or {}
            if (current_leg.get("pid") or current_leg.get("state") != leg.get("state")
                    or current_leg.get("clean_reads", 0) != leg.get("clean_reads", 0)
                    or current_leg.get("last_probe_at") != leg.get("last_probe_at")):
                continue
            current_leg["last_probe_at"] = now
            current_leg["clean_reads"] = current_leg.get("clean_reads", 0) + 1 if result and result.get("clean") else 0
            values = {}
            if current_leg["clean_reads"] >= 3:
                try:
                    values.update(_not_opened_values(current, manifest, current_leg, now))
                except (KeyError, TypeError, ValueError, ZeroDivisionError):
                    current_leg["clean_reads"] = 0
            manifest[name] = current_leg
            plan["exness_legs"] = manifest
            values["execution_plan"] = plan
            conn.execute(update(POS).where(POS.c.id == pos["id"]).values(**values))
            if result is not None and not result.get("clean"):
                with OrmSession(bind=conn) as session:
                    queue(session, f"runner:unopened:{pos['id']}:{name}",
                          f"Vị thế {html.escape(str(pos['id']))}, phần {html.escape(str(name))}: bằng chứng mơ hồ; PID {html.escape(', '.join(result.get('pids') or []) or 'không rõ')}\n"
                          f"Kiểm tra: <code>{runner_approval_command(pos, name)}</code>")
                    session.flush()
            changed = True
    return changed


def _mark_late_stop_sync(current, plan, leg):
    old_stop = leg.get("stop") or plan.get("initial_stop")
    if old_stop is not None:
        tighter = max if current["side"] == "long" else min
        target = tighter(float(current["stop"]), float(plan.get("tp1_be_stop") or current["stop"]))
        if tighter(float(old_stop), target) != float(old_stop):
            leg["stop_sync"] = True


def _restore_unopened(pos, found, *, expected=None):
    with _locked(pos["account"]) as conn:
        current = conn.execute(select(POS).where(POS.c.id == pos["id"], POS.c.status.in_(("pending", "open", "closing")))).mappings().first()
        if not current:
            return False
        plan = dict(current["execution_plan"] or {})
        legs = {name: dict(leg) for name, leg in (plan.get("exness_legs") or {}).items()}
        others = conn.execute(select(POS).where(POS.c.account == pos["account"], POS.c.venue == "exness", POS.c.id != pos["id"])).mappings().all()
        claimed = {str(value) for other in others for value in (other["broker_order_id"], (other["execution_plan"] or {}).get("tp1_broker_order_id")) if value}
        claimed.update(str(value) for other in others for leg in ((other["execution_plan"] or {}).get("exness_legs") or {}).values()
                       for value in (leg.get("pid"), leg.get("response_pid")) if value)
        values = {field: float(current[field]) for field in ("size", "risk", "notional")}
        restored = []
        for name, pid in found.get("recovered_legs", {}).items():
            leg = legs.get(name) or {}
            observed = ((pos.get("execution_plan") or {}).get("exness_legs") or {}).get(name) or {}
            owned = {str(value) for other_name, other in legs.items() if other_name != name
                     for value in (other.get("pid"), other.get("response_pid")) if value}
            amounts = leg.get("unopened_reduction") or ({field: 0 for field in values} if current["status"] == "pending" else {})
            if (leg.get("state") != "not_opened" or leg.get("pid") or str(pid) in claimed | owned
                    or (expected is not None and leg != expected)
                    or str(pid) in set(leg.get("before_ids") or [])
                    or any(leg.get(field) != observed.get(field) for field in ("at", "request", "before_ids", "response_pid", "not_opened_at"))
                    or any(not isinstance(amounts.get(field), (int, float)) or not math.isfinite(amounts[field]) or amounts[field] < 0
                           for field in values)):
                continue
            for field in values:
                values[field] += amounts[field]
            leg.update(state="accepted", pid=str(pid))
            for field in ("clean_reads", "last_probe_at", "last_history_at", "not_opened_at", "unopened_reduction", "owner_exclusions"):
                leg.pop(field, None)
            if current["status"] == "open":
                _mark_late_stop_sync(current, plan, leg)
            legs[name] = leg
            claimed.add(str(pid))
            if name == "main":
                values["broker_order_id"] = str(pid)
            restored.append((name, pid))
        if not restored:
            return False
        plan["exness_legs"] = legs
        values["execution_plan"] = plan
        conn.execute(update(POS).where(POS.c.id == pos["id"], POS.c.status == current["status"]).values(**values))
        with OrmSession(bind=conn) as session:
            for name, pid in restored:
                queue(session, f"runner:restored:{pos['id']}:{name}",
                      f"Vị thế {html.escape(str(pos['id']))}, phần {html.escape(str(name))} đã xuất hiện và được quản lý lại; PID {html.escape(str(pid))}.")
            session.flush()
        return True


def _recover_unopened_history(pos, broker, now, found):
    if not hasattr(broker, "find_unopened_history"):
        return pos, found
    had_found = found is not None
    found = dict(found or {})
    recovered = dict(found.get("recovered_legs") or {})
    for name, leg in ((pos.get("execution_plan") or {}).get("exness_legs") or {}).items():
        if (name in recovered or leg.get("state") != "not_opened" or "before_ids" not in leg
                or now < (leg.get("last_history_at") or 0) + 300):
            continue
        with _locked(pos["account"]) as conn:
            current = conn.execute(select(POS).where(POS.c.id == pos["id"], POS.c.status == pos["status"])).mappings().first()
            if not current:
                continue
            plan = dict(current["execution_plan"] or {})
            legs = {key: dict(value) for key, value in (plan.get("exness_legs") or {}).items()}
            if legs.get(name) != leg:
                continue
            legs[name]["last_history_at"] = now
            plan["exness_legs"] = legs
            conn.execute(update(POS).where(POS.c.id == pos["id"]).values(execution_plan=plan))
            pos = {**current, "execution_plan": plan}
        try:
            pid = broker.find_unopened_history(pos["id"], name, now)
            if pid:
                recovered[name] = pid
        except Exception:
            logging.getLogger(__name__).warning("runner_unopened_history_failed position_id=%s leg=%s", pos["id"], name)
    found["recovered_legs"] = recovered
    return pos, found if had_found or recovered else None


def _save_late_leg_ids(pos, found, *, expected=None):
    ids = found.get("leg_ids") or {}
    if len(set(ids.values())) != len(ids):
        logging.getLogger(__name__).warning("runner_duplicate_leg_pid position_id=%s", pos["id"])
        return None
    with _locked(pos["account"]) as conn:
        current = conn.execute(select(POS).where(POS.c.id == pos["id"], POS.c.status == pos["status"])).mappings().first()
        if not current:
            return None
        others = conn.execute(select(POS).where(POS.c.account == pos["account"], POS.c.venue == "exness", POS.c.id != pos["id"])).mappings().all()
        claimed = {str(value) for other in others for value in (other["broker_order_id"], (other["execution_plan"] or {}).get("tp1_broker_order_id")) if value}
        claimed.update(str(value) for other in others for leg in ((other["execution_plan"] or {}).get("exness_legs") or {}).values()
                       for value in (leg.get("pid"), leg.get("response_pid")) if value)
        if claimed.intersection(ids.values()):
            logging.getLogger(__name__).warning("runner_claimed_leg_pid position_id=%s", pos["id"])
            return None
        plan = dict(current["execution_plan"] or {})
        manifest = plan.get("exness_legs")
        legs = {name: dict(leg) for name, leg in (manifest or {}).items()}
        if expected is not None and any(legs.get(name) != expected for name in ids):
            return None
        if any(name not in legs or leg_never_opened(legs[name])
               or (legs[name].get("pid") and str(legs[name]["pid"]) != str(pid))
               or any(other_name != name and str(pid) in {str(other.get("pid") or ""), str(other.get("response_pid") or "")}
                      for other_name, other in legs.items()) for name, pid in ids.items()):
            return None
        for name, pid in ids.items():
            if name in legs and not leg_never_opened(legs[name]) and not legs[name].get("pid"):
                legs[name]["pid"] = pid
                if current["status"] == "open":
                    _mark_late_stop_sync(current, plan, legs[name])
            if name in legs and str(pid) in (found.get("closed_ids") or ()):
                legs[name].pop("stop_sync", None)
        values = {}
        if legs != manifest:
            plan["exness_legs"] = legs
            values["execution_plan"] = plan
        if ids.get("main") and ids["main"] != current["broker_order_id"]:
            values["broker_order_id"] = ids["main"]
        if values:
            conn.execute(update(POS).where(POS.c.id == pos["id"], POS.c.status == current["status"]).values(**values))
        return {**current, **values}


def _cancel_unopened_pending(pos, broker, now):
    legs = (pos.get("execution_plan") or {}).get("exness_legs") or {}
    if any(leg.get("state") == "not_opened" for leg in legs.values()):
        try:
            result = broker.recheck_unopened_before_cancel(pos, now)
            if result.get("recovered_legs"):
                if not _restore_unopened(pos, result):
                    _alert_unconfirmed_submission(pos, now)
                return
            if not result.get("clean"):
                _alert_unconfirmed_submission(pos, now)
                return
        except Exception:
            logging.getLogger(__name__).warning("runner_unopened_cancel_recheck_failed position_id=%s", pos["id"])
            _alert_unconfirmed_submission(pos, now)
            return
    with db.Session() as session:
        ev = session.execute(select(EV).where(EV.c.position_id == pos["id"])).mappings().first()
    _cancel(ev or {"id": pos["trace_id"]}, pos, "no broker legs opened", expected_plan=pos.get("execution_plan"))


def recover(account, broker, now=None, *, entry_context=None):
    """Reconcile after restart: finish closes, adopt broker-side stop exits, drop expired pendings/stagings."""
    now = _now(now)
    with db.Session() as s:
        rows = s.execute(select(POS).where(POS.c.account == account, POS.c.status.in_(ACTIVE))).mappings().all()
        closed = s.execute(select(POS).where(POS.c.account == account, POS.c.venue == "exness",
                                             POS.c.status == "closed",
                                             POS.c.execution_plan["net_pnl_incomplete"].as_boolean() == True)).mappings().all()
    for p in closed:
        _reconcile_closed_costs(p, broker, now)
    for p in rows:
        if p["venue"] == "exness" and p["status"] == "pending":
            legs = (p.get("execution_plan") or {}).get("exness_legs") or {}
            if legs and all(leg_never_opened(leg) for leg in legs.values()) and any(leg.get("state") == "not_opened" for leg in legs.values()):
                _cancel_unopened_pending(p, broker, now)
                continue
        if p["status"] == "open" and (p.get("execution_plan") or {}).get("manual_close_request"):
            if p["venue"] == "exness" and getattr(getattr(broker, "client", None), "is_live", True):
                logging.getLogger(__name__).error("manual_close_live_blocked position_id=%s", p["id"])
                continue
            close_position(p["id"], "manual", broker, now)
            continue
        if p["status"] == "staging":
            exp = int((p.get("execution_plan") or {}).get("expires_at") or now)
            if now >= exp + 3600:
                _cancel_staging(account, p["id"], now, "staging expired on recover")
            continue
        if p["status"] == "closing":
            plan = p.get("execution_plan") or {}
            if p["venue"] == "exness" and (plan.get("manual_recheck") or {}).get("state") == "pending":
                _manual_close_recheck(p, broker, now)
                continue
            if (plan.get("manual_retry") or {}).get("pending_ids") and getattr(getattr(broker, "client", None), "is_live", True):
                logging.getLogger(__name__).error("manual_retry_live_blocked position_id=%s", p["id"])
                continue
            legs = plan.get("exness_legs") or {}
            if p["venue"] == "exness" and legs and any(
                    leg.get("state") == "not_opened" or (not leg_never_opened(leg) and not leg.get("pid"))
                    for leg in legs.values()):
                try:
                    found = broker.find_order(p["order_id"])
                    p, found = _recover_unopened_history(p, broker, now, found)
                    if found:
                        saved = _save_late_leg_ids(p, found)
                        if saved is not None:
                            p = saved
                            if found.get("recovered_legs") and _restore_unopened(p, found):
                                with db.Session() as session:
                                    p = session.execute(select(POS).where(POS.c.id == p["id"])).mappings().one()
                            _settle_unopened(p, found, broker, now)
                except Exception:
                    logging.getLogger(__name__).warning("runner_closing_reconcile_failed position_id=%s", p["id"])
            result = close_position(p["id"], "retry", broker, now)
            if result.get("status") == "closing":
                logging.getLogger(__name__).warning(
                    "runner_close_reconcile_required position_id=%s venue=%s reason=%s",
                    p["id"], p["venue"], result.get("reason", "unknown"),
                )
            continue
        if p["status"] == "open" and p["venue"] == "exness":
            try:
                _observe_stop_alerts(p, now)
            except Exception:
                logging.getLogger(__name__).warning("runner_stop_observation_failed position_id=%s", p["id"])
        try:
            found = broker.find_order(p["order_id"])
        except Exception:
            if p["status"] == "pending" and p["venue"] == "exness":
                _alert_unconfirmed_submission(p, now)
            continue
        if p["status"] == "open" and p["venue"] == "exness":
            p, found = _recover_unopened_history(p, broker, now, found)
        if p["status"] in ("open", "pending") and p["venue"] == "exness" and found and found.get("recovered_legs"):
            if _restore_unopened(p, found):
                continue
        if (p["status"] == "open" and p["venue"] == "exness" and found and found.get("leg_ids")
                and (p.get("execution_plan") or {}).get("exness_legs")):
            p = _save_late_leg_ids(p, found)
            if p is None:
                continue
        if p["venue"] == "exness" and found and _settle_unopened(p, found, broker, now):
            with db.Session() as session:
                current = session.execute(select(POS).where(POS.c.id == p["id"])).mappings().first()
            legs = (current["execution_plan"] or {}).get("exness_legs") or {}
            if current["status"] == "pending" and legs and all(leg_never_opened(leg) for leg in legs.values()):
                _cancel_unopened_pending(current, broker, now)
            continue
        if p["status"] == "open" and p["venue"] == "exness" and found and found.get("leg_summaries"):
            try:
                with _locked(account) as conn, OrmSession(bind=conn) as session:
                    current = conn.execute(select(POS).where(POS.c.id == p["id"], POS.c.status == "open")).mappings().first()
                    if current:
                        summaries = found["leg_summaries"]
                        if not found.get("closed") and (found.get("open_ids") or found.get("unresolved")):
                            for name, leg in summaries.items():
                                notify_runner_leg_close(session, current, name, leg, found, now)
                        elif found.get("closed") and len(summaries) == len(found.get("leg_ids", {})):
                            ordered = sorted(summaries.items(), key=lambda item: item[1].get("closed_at") or 0)
                            stamps = [leg.get("closed_at") for _, leg in ordered]
                            if all(stamps) and len(set(stamps)) == len(stamps):
                                for name, leg in ordered[:-1]:
                                    detail = {**found, "open_leg_count": None, "open_lots": None}
                                    notify_runner_leg_close(session, current, name, leg, detail, now)
                        session.flush()
            except Exception:
                logging.getLogger(__name__).exception("runner_leg_notification_failed position_id=%s", p["id"])
        stop_attempted = False
        if p["status"] == "open" and p["venue"] == "exness" and found:
            stop_attempted = bool(_recover_exness_tp1(p, found, broker, now))
        if p["status"] == "open" and found and found.get("closed") and not found.get("recovered_legs"):
            reason = (p.get("execution_plan") or {}).get("notification_close_reason", "broker_exit")
            _finalize(p, found.get("net_pnl"), "broker_stop_reconcile", now, reason,
                      paper_notified=found.get("paper_exit_reason") not in (None, "runner"),
                      broker_closed_at=found.get("broker_closed_at"), deal_time=found.get("deal_time"),
                      missing_close_costs=found.get("missing_close_costs"), inferred_reason=found.get("inferred_close_reason"),
                      notification_details=found)
        elif p["status"] == "pending":
            if p["venue"] == "exness" and (not found or not found.get("complete", True)):
                _alert_unconfirmed_submission(p, now)
            with db.Session() as s:
                ev = s.execute(select(EV).where(EV.c.position_id == p["id"])).mappings().first()
            if found is not None:
                result = _adopt(ev or {"id": p["trace_id"]}, p, found, now)
                if p["venue"] == "exness" and result.get("status") == "retry":
                    _alert_unconfirmed_submission(p, now)
            elif ev and ev["lease_until"] <= now:
                manifest = (p["execution_plan"] or {}).get("exness_legs") or {}
                all_unsent = bool(manifest) and all(leg.get("state") == "unsent" for leg in manifest.values())
                if getattr(broker, "leg_reconciliation", False) and ev["phase"] == "submitting" and not all_unsent:
                    continue
                plan = p["execution_plan"] or {}
                expires = max(ev["candle_close"] + ev["timeframe"], int(plan.get("expires_at") or 0) + 3600)
                if now >= expires:
                    _cancel(dict(ev), p, "signal window expired")
                elif entry_context and (all_unsent or ev["outcome"] == "staging"):
                    _submit(ev, broker, now, entry_context=entry_context)
        elif p["status"] == "open" and hasattr(broker, "find_partial") and any((p["execution_plan"] or {}).get(f"{part['name']}_pending") for part in take_profits(p["execution_plan"] or {})):
            for part in take_profits(p["execution_plan"] or {}):
                if (p["execution_plan"] or {}).get(f"{part['name']}_pending"):
                    _partial(p, broker, now, recover_only=True, part=part)
        elif p["status"] == "open" and found and "unprotected" in found:
            protected = bool(found["stop_attached"])
            if found.get("open_ids") and bool(p["stop_on_broker"]) != protected:
                with _locked(account) as conn:
                    conn.execute(update(POS).where(POS.c.id == p["id"], POS.c.status == "open")
                                 .values(stop_on_broker=protected))
            with db.Session() as session:
                current = session.execute(select(POS).where(POS.c.id == p["id"], POS.c.status == "open")).mappings().first()
            if not current:
                continue
            p = dict(current)
            plan = p["execution_plan"] or {}
            sync = {str(leg["pid"]) for leg in (plan.get("exness_legs") or {}).values()
                    if leg.get("stop_sync") and leg.get("pid")}
            closed_sync = sync.intersection(found.get("closed_ids") or ())
            active_sync = sync.intersection(found.get("open_ids") or ())
            confirmed = False
            ready = False
            if active_sync and not stop_attempted:
                tighter = max if p["side"] == "long" else min
                desired = tighter(float(p["stop"]), float(plan.get("tp1_be_stop") or p["stop"]))
                target = desired
                if plan.get("exness_stop_intents") and plan.get("pending_stop") is not None:
                    target = float(plan["pending_stop"])
                if tighter(float(p["stop"]), target) != float(p["stop"]):
                    confirmed = _apply_trailing_stop(p, target, broker, now=now)
                else:
                    try:
                        result = broker.update_stop(p["order_id"], p["symbol"], p["side"], target)
                        if result.get("confirmed") is True:
                            observed = float(result["stop"])
                            confirmed = math.isfinite(observed) and tighter(observed, target) == observed
                    except Exception:
                        logging.getLogger(__name__).warning("runner_stop_sync_failed position_id=%s", p["id"])
                ready = confirmed and target == desired
            elif not active_sync and not stop_attempted and plan.get("pending_stop") is not None:
                pending = float(plan["pending_stop"])
                if abs(pending - float(p["stop"])) <= 1e-9:
                    try:
                        result = broker.update_stop(p["order_id"], p["symbol"], p["side"], pending)
                        if result.get("confirmed") is True:
                            observed = float(result["stop"])
                            tighter = max if p["side"] == "long" else min
                            confirmed = math.isfinite(observed) and tighter(observed, pending) == observed
                    except Exception:
                        logging.getLogger(__name__).warning("runner_stop_reconcile_failed position_id=%s", p["id"])
                else:
                    _apply_trailing_stop(p, pending, broker, now=now)
            if closed_sync or confirmed:
                with _locked(account) as conn:
                    latest = conn.execute(select(POS).where(POS.c.id == p["id"], POS.c.status == "open")).mappings().first()
                    if latest:
                        latest_plan = dict(latest["execution_plan"] or {})
                        legs = {name: dict(leg) for name, leg in (latest_plan.get("exness_legs") or {}).items()}
                        tighter = max if latest["side"] == "long" else min
                        latest_target = tighter(float(latest["stop"]), float(latest_plan.get("tp1_be_stop") or latest["stop"]))
                        if latest_plan.get("pending_stop") is not None:
                            latest_target = tighter(latest_target, float(latest_plan["pending_stop"]))
                        intents = latest_plan.get("exness_stop_intents") or {}
                        for leg in legs.values():
                            pid = str(leg.get("pid"))
                            if (pid in closed_sync or (ready and pid in active_sync and pid not in intents
                                                       and tighter(target, latest_target) == target)):
                                leg.pop("stop_sync", None)
                        if "exness_legs" in latest_plan:
                            latest_plan["exness_legs"] = legs
                        if (confirmed and not intents and latest_plan.get("pending_stop") is not None
                                and float(latest_plan["pending_stop"]) == (target if active_sync else pending)):
                            latest_plan.pop("pending_stop", None)
                        conn.execute(update(POS).where(POS.c.id == p["id"]).values(execution_plan=latest_plan))
            legs = plan.get("exness_legs") or {}
            sent_times = [leg["at"] for leg in legs.values() if not leg_never_opened(leg) and leg.get("at") is not None]
            if sent_times and found["unprotected"] and now >= max(sent_times) + 30:
                close_position(p["id"], "initial_sl_unconfirmed", broker, now)
    if hasattr(broker, "unmatched_positions"):
        try:
            if str(broker.client.api.account_id) != str(account):
                raise ValueError("Exness runner account mismatch")
            unmatched = broker.unmatched_positions()
            with _locked(account) as conn:
                rows = conn.execute(select(POS).where(POS.c.account == account, POS.c.venue == "exness")).mappings().all()
                claimed = {str(pid) for row in rows for pid in (row["broker_order_id"], (row["execution_plan"] or {}).get("tp1_broker_order_id")) if pid}
                for row in rows:
                    claimed.update(str(leg["pid"]) for leg in ((row["execution_plan"] or {}).get("exness_legs") or {}).values() if leg.get("pid"))
                with OrmSession(bind=conn) as session:
                    for position in unmatched:
                        if str(position["position_id"]) not in claimed:
                            notify_runner_unknown_position(session, account, position)
                    session.flush()
        except Exception:
            logging.getLogger(__name__).warning("exness_unknown_position_observation_failed account=%s", account)
