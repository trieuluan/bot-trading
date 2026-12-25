"""H4/D1 closed-candle runner worker for MEXC Futures and Exness Forex/Gold.

Per tick: heartbeat -> 00:00 UTC equity snapshot -> quote-driven stops -> new closed candles -> process_close
-> Brain sensors & Tier-1 would_block -> counterfactual shadow trace resolution.
"""

import hashlib
import inspect
import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from backend.app import brain, runner, strategies
from backend.app.execution_policy import DEFAULT_POLICIES
from backend.app.market import Candle

log = logging.getLogger("runner_worker")


def _obs(event, **fields):
    try:
        log.info("obs %s", json.dumps({"ev": event, "ts": time.time(), **fields}, separators=(",", ":")))
    except Exception:
        pass  # Observability must not affect evaluation.


# warmup bars per strategy; fewer rows = backfill still in progress, not a verdict
MIN_BARS = {"ema_pullback": 201, "rsi2_mean_reversion": 201, "bb_squeeze_breakout": 121, "donchian_ts_momentum": 55}


@dataclass
class Target:
    venue: str
    account: str
    symbol: str
    strategy: str
    mode: str  # shadow | paper | demo
    broker: object  # runner Broker (find_order/submit/close) + .stop_capable
    candles: Callable  # (timeframe, candle_close) -> list[Candle] | None, oldest first
    quote: Callable  # () -> {"bid","ask","time"} or None
    equity: Callable  # () -> (equity, as_of_epoch, source) or None
    size: float
    timeframes: tuple = runner.TIMEFRAMES
    start_at: int = 0
    risk_pct: float = 0.0
    config: dict = None
    label: str = None
    beta: Callable = None
    pair_policy: str = "one"
    daily_loss: str = "halt"
    caps: object = None
    epoch_id: int = None
    entry_from: int = 0
    cluster: str = "btc_beta"
    quote_to_account: Callable | float = 1.0
    features_fn: Callable = None
    gate_mode: str = "observe"
    raw_candles: Callable = None
    execution_policy: object = None
    sub_candles: Callable = None  # (entry_timeframe, as_of) -> list[Candle] for M15/H1 staged entry
    d1_candles: Callable = None  # (as_of) -> list[Candle] for HTF swing obstacle detection
    done: dict = field(default_factory=dict)
    waits: dict = field(default_factory=dict)  # tf -> (close, attempts, next_try): no-data retry state
    manage_only: bool = False
    entry_check: Callable = None
    min_bars: int = None  # strategy warmup; default from MIN_BARS by strategy name

    def __post_init__(self):
        if self.min_bars is None:
            self.min_bars = MIN_BARS.get(self.strategy, 0)


def aggregate(candles, step, frame):
    """Complete `frame`-second buckets from `step`-second candles; partial buckets are dropped."""
    per, out, bucket = frame // step, [], {}
    for c in candles:
        bucket.setdefault(c.time // frame * frame, []).append(c)
    for start in sorted(bucket):
        rows = bucket[start]
        if len(rows) == per and all(r.time == start + i * step for i, r in enumerate(rows)):
            out.append(
                Candle(
                    start,
                    rows[0].open,
                    max(r.high for r in rows),
                    min(r.low for r in rows),
                    rows[-1].close,
                    sum(r.volume for r in rows),
                )
            )
    return out


def prepare_forex_candles(h4_rows, timeframe, candle_close, symbol, verified_gaps=None, *, workspace_id="exness_forex"):
    """Clean & re-time closed Exness H4/D1 candles across scheduled weekend/daily & broker-verified closures.

    Returns None when the market is closed for that bucket so the worker skips evaluation without
    recording false missing_candle errors; returns a list ending at `candle_close - timeframe` when active,
    or fails closed with incomplete/gapped data if an unscheduled data hole is present.
    """
    from backend.app.exness_gaps import is_verified_h4_gap, verified_closed_intervals
    from backend.app.exness_sessions import _closed_bucket, regular_session_gap

    loaded_intervals = verified_gaps

    def _intervals():
        nonlocal loaded_intervals
        if loaded_intervals is None:
            loaded_intervals = verified_closed_intervals(symbol, workspace_id=workspace_id)
        return loaded_intervals

    def _can_bridge_h4(after, before):
        if regular_session_gap(after, before, step=14400, symbol=symbol):
            return True
        return is_verified_h4_gap(after, before, symbol=symbol, verified_intervals=_intervals())

    if timeframe == 14400:
        if _closed_bucket(candle_close - 14400, 14400, symbol=symbol):
            return None
        closed = [c for c in sorted(h4_rows, key=lambda x: x.time) if c.time + 14400 <= candle_close]
        if not closed:
            return []
        if closed[-1].time + 14400 < candle_close and _can_bridge_h4(closed[-1].time, candle_close):
            return None
        seq = [closed[0]]
        for cur in closed[1:]:
            prev = seq[-1]
            diff = cur.time - prev.time
            if diff == 14400:
                seq.append(cur)
            elif diff > 14400 and _can_bridge_h4(prev.time, cur.time):
                seq.append(cur)
            elif diff > 14400:
                seq = [cur]
        end_open = seq[-1].time
        n = len(seq)
        return [
            Candle(end_open - (n - 1 - i) * 14400, c.open, c.high, c.low, c.close, c.volume)
            for i, c in enumerate(seq)
        ]

    if timeframe == 86400:
        closed_h4 = [c for c in sorted(h4_rows, key=lambda x: x.time) if c.time + 14400 <= candle_close]
        have_h4 = {c.time for c in closed_h4}
        day_buckets: dict[int, list[Candle]] = {}
        for c in closed_h4:
            day_open = c.time // 86400 * 86400
            if day_open + 86400 <= candle_close:
                day_buckets.setdefault(day_open, []).append(c)
        d_bars = [
            Candle(
                day_open,
                rows[0].open,
                max(r.high for r in rows),
                min(r.low for r in rows),
                rows[-1].close,
                sum(r.volume for r in rows),
            )
            for day_open, rows in sorted(day_buckets.items())
            if len(rows) >= 3
        ]

        def _closed_or_verified_day(day_open: int) -> bool:
            if datetime.fromtimestamp(day_open, timezone.utc).weekday() in (5, 6):
                return True
            ivs = _intervals()
            if not ivs:
                return False
            return all(
                _closed_bucket(t, 14400, symbol) or any(lo <= t and t + 14400 <= hi for lo, hi in ivs)
                for t in range(day_open, day_open + 86400, 14400)
                if t not in have_h4
            )

        target_day = candle_close - 86400
        # Weekend or broker-verified holiday UTC day (fewer than 3 H4 bars): skip cleanly when market is closed
        if target_day not in {d.time for d in d_bars} and _closed_or_verified_day(target_day):
            return None
        if not d_bars:
            return []
        seq = [d_bars[0]]
        for cur in d_bars[1:]:
            prev = seq[-1]
            diff = cur.time - prev.time
            if diff == 86400:
                seq.append(cur)
            elif diff > 86400 and all(
                _closed_or_verified_day(t) for t in range(prev.time + 86400, cur.time, 86400)
            ):
                seq.append(cur)
            else:
                seq = [cur]
        end_open = seq[-1].time
        n = len(seq)
        return [
            Candle(end_open - (n - 1 - i) * 86400, c.open, c.high, c.low, c.close, c.volume)
            for i, c in enumerate(seq)
        ]

    raise ValueError(f"unsupported timeframe {timeframe}")


def risk_size(rows, equity, risk_pct, strategy_config, quote_to_account=1.0):
    """Units so that the stop distance (stop_atr x ATR * q2a) risks risk_pct of equity; 0 if inputs unusable."""
    from backend.app.strategies._common import atr

    cfg = strategy_config or {}
    period, mult = cfg.get("atr_period", 14), cfg.get("stop_atr", 2.0)
    if (
        not rows
        or len(rows) <= period
        or not equity
        or equity <= 0
        or not quote_to_account
        or quote_to_account <= 0
    ):
        return 0.0
    distance = atr(rows, period) * mult * float(quote_to_account)
    return risk_pct * 0.99 * equity / distance if distance > 0 else 0.0


def snapshot_tick(targets, now):
    """Record the day's baseline once per account inside the 60s window after 00:00 UTC."""
    at = datetime.fromtimestamp(now, timezone.utc)
    if at.hour or at.minute:
        return False
    sampled = False
    seen = set()
    for t in targets:
        key = (t.venue, t.account)
        if t.mode == "shadow" or key in seen:
            continue
        seen.add(key)
        try:
            got = t.equity()
            if got:
                equity, as_of, source = got
                if runner.snapshot_opening_equity(equity, datetime.fromtimestamp(as_of, timezone.utc), source,
                                                  venue=t.venue, account=t.account):
                    sampled = True
        except Exception:
            log.exception("Opening equity unavailable for %s", t.account)
    return sampled

def startup(targets, now=None):
    for account in {(t.account, id(t.broker)): t for t in targets}.values():
        runner.recover(account.account, account.broker, now)


def _advance_shadows(venue, symbol, tf, raw_rows):
    from backend.app.db import Session

    if not raw_rows:
        return
    try:
        with Session.begin() as s:
            if tf == 14400:
                strats = ("donchian_ts_momentum", "ema_pullback", "bb_squeeze_breakout")
                brain.advance_shadow_traces(
                    s,
                    market=venue,
                    symbol=symbol,
                    candles=raw_rows,
                    timeframe=tf,
                    max_hold_bars=30,
                    strategies_filter=strats,
                )
                brain.advance_baseline_2r_shadows(
                    s,
                    market=venue,
                    symbol=symbol,
                    candles=raw_rows,
                    timeframe=tf,
                    max_hold_bars=30,
                    strategies_filter=strats,
                )
            else:
                brain.advance_shadow_traces(
                    s,
                    market=venue,
                    symbol=symbol,
                    candles=raw_rows,
                    timeframe=tf,
                    max_hold_bars=5,
                    strategies_filter=("rsi2_mean_reversion",),
                )
                brain.advance_baseline_2r_shadows(
                    s,
                    market=venue,
                    symbol=symbol,
                    candles=raw_rows,
                    timeframe=tf,
                    max_hold_bars=5,
                    strategies_filter=("rsi2_mean_reversion",),
                )
    except Exception:
        log.exception("shadow advance failed %s %s %s", venue, symbol, tf)


NO_DATA_RETRIES, NO_DATA_BACKOFF, NO_DATA_BACKOFF_MAX = 8, 5, 60


def _awaiting_data(t, tf, close, now):
    """True = candles not there yet (empty/behind/below warmup, not a gap): skip this tick, no claim, no trace, not done.

    Bounded: after NO_DATA_RETRIES the caller evaluates anyway and records fail-closed `no_data_yet`.
    ponytail: after that the bar stays frozen; add a late re-eval if backfills routinely take > ~4 min."""
    c, n, nxt = t.waits.get(tf, (close, 0, 0))
    if c != close:
        c, n, nxt = close, 0, 0
    if n >= NO_DATA_RETRIES:
        return False
    if now >= nxt:
        n, nxt = n + 1, now + min(NO_DATA_BACKOFF * 2 ** (n - 1), NO_DATA_BACKOFF_MAX)
    t.waits[tf] = (c, n, nxt)
    return True


# ponytail: tolerate 0.5s source clock skew; revisit if measured skew exceeds it.
FUTURE_TOLERANCE = 0.5


def _entry_context(target, check_c6, now, clock=None):
    def load(pos, ev):
        if target.mode == "shadow" or target.manage_only:
            raise runner.AdmissionRejected("Entry target is manage-only")
        timeframe = int((pos["execution_plan"] or {}).get("signal_timeframe") or ev["timeframe"])
        close = now // timeframe * timeframe
        rows = target.candles(timeframe, close) or []
        if runner.find_gaps(rows, timeframe, close):
            raise runner.AdmissionRejected("Entry candle gap")
        quote = target.quote()
        equity = target.equity()
        now_check = clock() if clock else now
        issues = runner.check_health(now=int(now_check), timeframe=timeframe,
                                     last_candle_close=rows[-1].time + timeframe if rows else None,
                                     quote_at=min(int(quote["time"]), int(now_check)) if quote else None,
                                     stop_capable=bool(getattr(target.broker, "stop_capable", False)))
        if target.entry_check and not target.entry_check(int(now_check)):
            issues.append("instrument_spec_unavailable")

        def clock_issue(kind, timestamp):
            age = now_check - timestamp
            if not -FUTURE_TOLERANCE <= age <= 30:
                return (f"{kind}_future", -age) if age < 0 else (f"{kind}_stale", age)
            return None

        reason = (("quote_missing", None) if not quote else
                  ("equity_missing", None) if not equity else
                  clock_issue("quote", quote["time"]) or clock_issue("equity", equity[1]) or
                  (("health", None) if issues else None))
        if reason:
            log.warning("entry_health_reject reason=%s seconds=%s now=%s now_check=%s issues=%s venue=%s symbol=%s",
                        reason[0], reason[1], now, now_check, issues, target.venue, target.symbol)
            if clock:
                _obs("entry_reject", reason=reason[0], seconds=reason[1], now=now, now_check=now_check,
                     issues=issues, venue=target.venue, symbol=target.symbol)
            raise runner.AdmissionRejected("Entry health, quote or equity unavailable")
        if target.mode in ("demo", "live") and not check_c6():
            raise runner.AdmissionRejected("C6 not passed")
        environment = runner.entry_environment(target.venue, target.mode)
        if pos["epoch_id"] is not None:
            if pos["epoch_id"] != target.epoch_id or runner._epoch_blocker(target.epoch_id, close, target.entry_from, environment):
                raise runner.AdmissionRejected("Risk epoch no longer active")
        if target.mode == "live" or target.daily_loss == "halt":
            blocker = runner._daily_loss_blocker(equity[0], datetime.fromtimestamp(equity[1], timezone.utc), now,
                                                 target.caps.daily_loss if target.caps else 0.05,
                                                 venue=target.venue, account=target.account)
            if blocker:
                raise runner.AdmissionRejected(blocker)
        conversion = target.quote_to_account() if callable(target.quote_to_account) else target.quote_to_account
        return dict(equity=equity[0], conversion=float(conversion or 0), caps=target.caps,
                    beta=(target.beta(timeframe, close) or {}) if target.beta else {},
                    candle_close=close, timeframe=timeframe, allow_same_pair=target.pair_policy == "per_plugin",
                    cluster=target.cluster, entry=float(quote["ask" if pos["side"] == "long" else "bid"]))
    return load


def tick(targets, *, worker="runner", c6_passed=lambda: False, now=None, pre=None):
    clock = time.time if now is None else None
    now = int(time.time()) if now is None else int(now)
    snapshot_tick(targets, now)
    for t in {(t.venue, t.account): t for t in targets if t.daily_loss == "observe" and t.mode not in ("shadow", "live")}.values():
        got = t.equity()
        if got:
            runner.observe_daily_loss(got[0], now, t.caps.daily_loss if t.caps else 0.05, t.epoch_id, venue=t.venue, account=t.account)
    current_targets = {(t.venue, t.account, t.symbol, t.strategy): t for t in targets}

    def recovery_context(pos, ev):
        target = current_targets.get(tuple(pos[k] for k in ("venue", "account", "symbol", "strategy")))
        if target is None:
            raise runner.AdmissionRejected("Entry target no longer available")
        return _entry_context(target, c6_passed, now, clock=clock)(pos, ev)

    for t in {(t.account, id(t.broker)): t for t in targets}.values():
        try:
            runner.recover(t.account, t.broker, now, entry_context=recovery_context)
        except Exception:
            log.exception("reconcile failed account_tag=%s", hashlib.sha256(t.account.encode()).hexdigest()[:12])
    results = []
    shadow_done: set[tuple[str, str, int, int]] = set()
    for t in targets:
        context = _entry_context(t, c6_passed, now, clock=clock)
        quote = t.quote()
        quote_at = int(quote["time"]) if quote else None
        if quote:
            results += runner.on_quote(
                account=t.account,
                symbol=t.symbol,
                bid=quote["bid"],
                ask=quote["ask"],
                quote_at=quote_at,
                broker=t.broker,
                now=now,
            )
        if t.execution_policy is not None and getattr(t.execution_policy, "enabled", False):
            try:
                entry_tf = int(getattr(t.execution_policy, "entry_timeframe", 900))
                sub_rows = t.sub_candles(entry_tf, now) if t.sub_candles else []
                results += runner.advance_execution(
                    account=t.account,
                    symbol=t.symbol,
                    sub_candles=sub_rows,
                    quote=quote,
                    quote_at=quote_at,
                    broker=t.broker,
                    now=now,
                    strategy=t.strategy,
                    entry_context=context,
                )
            except Exception:
                log.exception("advance_execution failed %s %s", t.symbol, t.strategy)
        for tf in t.timeframes:
            close = now // tf * tf
            if close < t.start_at:
                continue
            try:
                rows = t.candles(tf, close) if t.done.get(tf) != close else []
            except Exception:
                log.exception("candle fetch failed %s %s", t.symbol, tf)
                rows = []
            if rows is None:
                runner.heartbeat(
                    f"{worker}:{t.account}:{t.symbol}",
                    now=now,
                    timeframe=tf,
                    last_candle_close=close,
                    quote_at=quote_at,
                    stop_capable=bool(getattr(t.broker, "stop_capable", False)),
                )
                t.done[tf] = close
                continue
            last = rows[-1].time + tf if rows else t.done.get(tf)
            issues = runner.heartbeat(
                f"{worker}:{t.account}:{t.symbol}",
                now=now,
                timeframe=tf,
                last_candle_close=last,
                quote_at=quote_at,
                stop_capable=bool(getattr(t.broker, "stop_capable", False)),
            )
            if t.done.get(tf) == close:
                continue
            obs_fields = {"venue": t.venue, "symbol": t.symbol, "strategy": t.strategy, "tf": tf, "close": close,
                          "last_present": bool(rows and rows[-1].time + tf == close), "n_rows": len(rows)}
            if (not rows or rows[-1].time + tf != close or len(rows) < t.min_bars) and not runner.find_gaps(
                rows, tf, rows[-1].time + tf if rows else close
            ):
                waiting = _awaiting_data(t, tf, close, now)
                _, attempts, next_try = t.waits.get(tf, (close, 0, 0))
                _obs("await" if waiting else "await_exhausted", **obs_fields, attempts=attempts, next_try=next_try)
                if waiting:
                    continue
            else:
                wait_close, attempts, _ = t.waits.get(tf, (close, 0, 0))
                if wait_close != close:
                    attempts = 0
                t.waits.pop(tf, None)
                _obs("candle_attempt", **obs_fields, attempts=attempts)
            s_key = (t.venue, t.symbol, tf, close)
            if s_key not in shadow_done:
                shadow_done.add(s_key)
                raw = t.raw_candles(tf, close) if t.raw_candles else rows
                _advance_shadows(t.venue, t.symbol, tf, raw or rows)
            try:
                got = t.equity()
                q2a = t.quote_to_account() if callable(t.quote_to_account) else t.quote_to_account
                local_issues = list(issues) + ([] if got else ["equity_unavailable"])
                if t.entry_check and not t.entry_check(now):
                    local_issues.append("instrument_spec_unavailable")
                if not q2a or q2a <= 0:
                    local_issues.append("conversion_unavailable")
                    q2a_val = 1.0
                    size = 0.0
                else:
                    q2a_val = float(q2a)
                    size = (
                        risk_size(rows, got[0] if got else 0, t.risk_pct, t.config, q2a_val)
                        if t.risk_pct
                        else t.size
                    )
                beta_map = t.beta(tf, close) if t.beta else None
                signal_side = None
                if t.features_fn and rows and rows[-1].time + tf == close and not runner.find_gaps(rows, tf, close):
                    ev_ctx = {
                        "as_of": close,
                        "interval": tf,
                        "position": "flat",
                        "size": size,
                        "bars_held": 0,
                        "config": t.config or {"version": 1, "strategy": t.strategy},
                    }
                    ev_preview = strategies.evaluate(rows, ev_ctx)
                    if ev_preview.get("state") == "ready":
                        signal_side = ev_preview.get("side")
                if t.features_fn:
                    if "side" in inspect.signature(t.features_fn).parameters:
                        features = t.features_fn(tf, close, rows, quote, beta_map, side=signal_side)
                    else:
                        features = t.features_fn(tf, close, rows, quote, beta_map)
                else:
                    features = None
                would_block = brain.evaluate_physical_gates(venue=t.venue, features=features) if features else None
                d1_rows = t.d1_candles(close) if (t.d1_candles and tf != 86400) else None
                _obs("eval_start", **obs_fields, attempts=attempts)
                res = runner.process_close(
                    venue=t.venue,
                    account=t.account,
                    symbol=t.symbol,
                    strategy=t.strategy,
                    timeframe=tf,
                    candle_close=close,
                    candles=rows,
                    mode=t.mode,
                    broker=t.broker,
                    entry_context=context,
                    size=size,
                    quote_to_account=q2a_val,
                    config=t.config,
                    label=t.label,
                    daily_loss=t.daily_loss,
                    pair_policy=t.pair_policy,
                    beta_candles=beta_map,
                    equity=got[0] if got else 0,
                    equity_at=datetime.fromtimestamp(got[1] if got else 0, timezone.utc),
                    health_issues=local_issues,
                    c6_passed=bool(c6_passed()),
                    now=now,
                    caps=t.caps,
                    epoch_id=t.epoch_id,
                    entry_from=t.entry_from,
                    cluster=t.cluster,
                    features=features,
                    would_block=would_block,
                    gate_mode=t.gate_mode,
                    execution_policy=t.execution_policy,
                    d1_candles=d1_rows,
                )
                _obs("eval_end", **obs_fields, attempts=attempts, status=res.get("status"))
            except Exception:
                _obs("eval_error", **obs_fields, attempts=attempts)
                log.exception("process_close failed %s %s", t.symbol, tf)
                continue
            if res["status"] not in ("retry", "busy"):
                t.done[tf] = close
            results.append(res)
    return results


def main(targets, interval=5, c6_passed=lambda: False, stop=None, run_id=None):
    startup(targets)
    while not (stop and stop.is_set()):
        try:
            tick(targets, c6_passed=c6_passed)
            if run_id is not None:
                touch_epoch_run(run_id, int(time.time()))
        except Exception:
            log.exception("runner tick failed")
        time.sleep(interval)


# --- process entrypoint: python -m bot.runner_worker ---------------------------------------------
def c6_passed(account, now=None, max_age=300, expected_mode="demo"):
    """Real C6 gate: the executor recently verified this broker account AND stop modification works."""
    from backend.app.db import ExnessExecutionState, Session

    now = time.time() if now is None else now
    try:
        with Session() as s:
            row = s.get(ExnessExecutionState, account)
            snap = row.snapshot if row else {}
    except Exception:
        return False
    return (
        snap.get("stop_management_available") is True
        and snap.get("account_mode") == expected_mode
        and 0 <= now - snap.get("verified_at", 0) <= max_age
    )


def _stored(source, symbol, timeframe, price_type=None):
    from sqlalchemy import select

    from backend.app.db import MarketCandle, Session, WorkspaceCandle

    def read(tf, close, bars=400):
        with Session() as s:
            if price_type is None:
                rows = s.execute(
                    select(
                        MarketCandle.time,
                        MarketCandle.open,
                        MarketCandle.high,
                        MarketCandle.low,
                        MarketCandle.close,
                        MarketCandle.volume,
                    )
                    .where(
                        MarketCandle.source == source,
                        MarketCandle.symbol == symbol,
                        MarketCandle.timeframe == timeframe,
                        MarketCandle.time < close,
                    )
                    .order_by(MarketCandle.time.desc())
                    .limit(bars * tf // 900)
                ).all()
            else:
                rows = s.execute(
                    select(
                        WorkspaceCandle.time,
                        WorkspaceCandle.open,
                        WorkspaceCandle.high,
                        WorkspaceCandle.low,
                        WorkspaceCandle.close,
                        WorkspaceCandle.tick_volume,
                    )
                    .where(
                        WorkspaceCandle.workspace_id == source,
                        WorkspaceCandle.symbol == symbol,
                        WorkspaceCandle.timeframe == timeframe,
                        WorkspaceCandle.price_type == price_type,
                        WorkspaceCandle.time < close,
                    )
                    .order_by(WorkspaceCandle.time.desc())
                    .limit(max(400 * tf // 14400 + 24, bars))
                ).all()
        return [Candle(t, o, h, lo, c, float(v or 0)) for t, o, h, lo, c, v in reversed(rows)]

    return read


FWD1_LABEL = "exploratory/paper_only"
FWD1_CONFIGS = {
    "donchian_ts_momentum": {
        "version": 1,
        "strategy": "donchian_ts_momentum",
        "entry_window": 20,
        "exit_window": 10,
        "atr_period": 14,
        "stop_atr": 2.0,
    },
    "ema_pullback": {
        "version": 1,
        "strategy": "ema_pullback",
        "fast": 50,
        "slow": 200,
        "atr_period": 14,
        "stop_atr": 2.0,
    },
    "bb_squeeze_breakout": {
        "version": 1,
        "strategy": "bb_squeeze_breakout",
        "bb_period": 20,
        "bb_std": 2.0,
        "squeeze_lookback": 100,
        "stop_atr": 2.0,
    },
    "rsi2_mean_reversion": {
        "version": 1,
        "strategy": "rsi2_mean_reversion",
        "rsi_period": 2,
        "rsi_low": 10,
        "trend_sma": 200,
        "exit_sma": 5,
        "max_hold": 5,
        "atr_period": 14,
        "stop_atr": 2.0,
    },
}
FWD1_TIMEFRAMES = {
    "donchian_ts_momentum": (14400,),
    "ema_pullback": (14400,),
    "bb_squeeze_breakout": (14400,),
    "rsi2_mean_reversion": (86400,),
}
FWD1_RISK_PCT = 0.005


def load_epoch(now=None, environment="futures_paper"):
    """Current risk cap epoch for an environment -> (RiskCaps, epoch_id)."""
    from sqlalchemy import select

    from backend.app import risk_caps
    from backend.app.db import RiskCapEpoch, Session

    with Session() as s:
        e = s.scalar(
            select(RiskCapEpoch)
            .where(RiskCapEpoch.environment == environment)
            .order_by(RiskCapEpoch.id.desc())
            .limit(1)
        )
        if e is None:
            if environment == "futures_paper":
                raise SystemExit("No risk cap epoch: run migrations")
            return risk_caps.defaults_for(environment), None
        return risk_caps.validate_caps(risk_caps.from_row(e)), e.id


def study_spec_inputs():
    """The study's `start_at` = the env the runner boots with. Changing it moves spec_hash (new study, UI1)."""
    return {"start_at": int(os.environ.get("RUNNER_FUTURES_START_AT", "0"))}


def start_epoch_run(epoch_id, now):
    """Append a run interval (clock counts running time only). New caps apply from the next H4 close after `now`."""
    from backend.app.db import RiskCapEpochRuntime, Session

    h4 = runner.TIMEFRAMES[0]
    effective = (now // h4 + 1) * h4
    with Session.begin() as s:
        run = RiskCapEpochRuntime(epoch_id=epoch_id, started_at=now, effective_from=effective, ended_at=now)
        s.add(run)
        s.flush()
        return run.id, effective


def touch_epoch_run(run_id, now):
    from backend.app.db import RiskCapEpochRuntime, Session

    with Session.begin() as s:
        s.get(RiskCapEpochRuntime, run_id).ended_at = now


def fwd1_targets(symbols, start_at, caps=None, epoch_id=None, entry_from=0):
    """All 4 plugins x symbols enter paper in ONE shared MEXC paper wallet."""
    if start_at <= 0 or start_at % runner.TIMEFRAMES[0]:
        raise ValueError("RUNNER_FUTURES_START_AT must be an H4 boundary (UTC epoch)")
    from backend.app import risk_caps
    from backend.app.runner_broker import MexcPaperBroker

    out, broker = [], MexcPaperBroker()
    caps = caps or risk_caps.DEFAULTS
    for name, cfg in FWD1_CONFIGS.items():
        out += futures_targets(
            symbols,
            0.0,
            name,
            timeframes=FWD1_TIMEFRAMES[name],
            start_at=start_at,
            risk_pct=caps.risk_per_trade,
            config=cfg,
            label=FWD1_LABEL,
            daily_loss="observe" if caps.daily_loss_mode == "would_halt" else "halt",
            pair_policy="per_plugin",
            broker=broker,
        )
    for t in out:
        t.caps, t.epoch_id, t.entry_from = caps, epoch_id, entry_from
        t.execution_policy = DEFAULT_POLICIES.get(t.strategy)
    out.sort(key=lambda t: (t.symbol, t.strategy))
    assert all(t.mode == "paper" and t.venue == "mexc" and t.account == "mexc_paper" for t in out)
    return out


_BETA_CACHE = {}


def beta_series(symbols, read_for):
    """beta_candles for risk_admission.btc_beta: {symbol: [(close_ts, close)]}, 90d+1 closed bars at the target timeframe."""

    def get(tf, close):
        key = (tf, close)
        if key not in _BETA_CACHE:
            if len(_BETA_CACHE) > 4:
                _BETA_CACHE.clear()
            need = 90 * 86400 // tf + 1
            _BETA_CACHE[key] = {
                sym: [(c.time + tf, c.close) for c in aggregate(read_for[sym](tf, close, bars=need + 1), 900, tf)[-need:]]
                for sym in symbols
            }
        return _BETA_CACHE[key]

    return get


def _mexc_features(symbol, h4_read, fee_getter, funding_getter):
    def build(tf, close, eval_rows, quote, beta_map, *, side=None):
        h4_rows = eval_rows if tf == 14400 else aggregate(h4_read(14400, close), 900, 14400)
        return brain.compute_brain_features(
            venue="mexc",
            symbol=symbol,
            as_of=close,
            timeframe=tf,
            eval_candles=eval_rows or [],
            h4_candles=h4_rows,
            quote=quote,
            funding=funding_getter(close),
            fee_rate=fee_getter(),
            beta_candles=beta_map,
            side=side,
        )

    return build


def futures_targets(
    symbols,
    size,
    strategy="donchian_ts_momentum",
    *,
    mode="paper",
    timeframes=runner.TIMEFRAMES,
    start_at=0,
    risk_pct=0.0,
    config=None,
    label=None,
    daily_loss="halt",
    broker=None,
    pair_policy="one",
):
    from backend.app import paper
    from backend.app.db import PaperFunding, PaperWallet, Session
    from backend.app.futures_symbols import SYMBOLS
    from backend.app.mexc import SOURCE, TIMEFRAME
    from backend.app.runner_broker import MexcPaperBroker

    broker, out, readers = broker or MexcPaperBroker(), [], {}
    beta = beta_series(list(symbols), readers) if "BTC_USDT" in symbols else None

    def equity():
        with Session() as s:
            cash, unrealized, _ = paper.portfolio(s)
        return cash + unrealized, int(time.time()), "mexc_paper_wallet"

    for symbol in symbols:
        if symbol not in SYMBOLS:
            raise ValueError(f"unsupported futures symbol {symbol}")

        def quote(symbol=symbol):
            with Session() as s:
                q = (s.get(PaperWallet, SYMBOLS.index(symbol) + 1) or PaperWallet()).quote
            return {"bid": q["bid1"], "ask": q["ask1"], "time": q["time"]} if q else None

        def fee_rate(symbol=symbol):
            with Session() as s:
                w = s.get(PaperWallet, 1)
                return float(w.fee_bps) / 10000.0 if w else 0.0008

        def funding_info(close, symbol=symbol):
            with Session() as s:
                w = s.get(PaperWallet, SYMBOLS.index(symbol) + 1)
                q = w.quote if w else None
                if q and q.get("fundingRate") is not None and q.get("time"):
                    q_ts = min(int(q["time"]), close)
                    if close - q_ts <= 8 * 3600:
                        return {"value": float(q["fundingRate"]), "as_of": q_ts, "source": "mexc_quote"}
                from sqlalchemy import select as sel

                pf = s.scalar(sel(PaperFunding).where(PaperFunding.time <= close).order_by(PaperFunding.time.desc()).limit(1))
                if pf:
                    return {"value": float(pf.rate), "as_of": int(pf.time), "source": "paper_funding"}
            return None

        read = _stored(SOURCE, symbol.replace("_", "/") + ":USDT", TIMEFRAME)
        readers[symbol] = read

        def raw_fn(tf, close, read=read):
            return aggregate(read(tf, close), 900, tf)

        def sub_fn(entry_tf, as_of, read=read):
            return aggregate(read(entry_tf, as_of, bars=16), 900, entry_tf)

        def d1_fn(as_of, read=read):
            return aggregate(read(86400, as_of, bars=120), 900, 86400)

        out.append(
            Target(
                "mexc",
                "mexc_paper",
                symbol,
                strategy,
                mode,
                broker,
                raw_fn,
                quote,
                equity,
                size,
                timeframes=timeframes,
                start_at=start_at,
                risk_pct=risk_pct,
                config=config,
                label=label,
                daily_loss=daily_loss,
                pair_policy=pair_policy,
                beta=beta,
                cluster="btc_beta",
                features_fn=_mexc_features(symbol, read, fee_rate, funding_info),
                raw_candles=raw_fn,
                sub_candles=sub_fn,
                d1_candles=d1_fn,
            )
        )
    return out


def _exness_q2a_factory(symbol, workspace_id="exness_forex"):
    from backend.app.forex_conversion import conversion_to_usd

    quote_ccy = "USD" if symbol.endswith("USD") else symbol[3:]

    def q2a():
        if quote_ccy == "USD":
            return 1.0
        try:
            conv = conversion_to_usd(quote_ccy, workspace_id=workspace_id)
        except Exception:
            return None
        if not conv.get("verified") or not conv.get("rate"):
            return None
        return float(conv["rate"])

    return q2a


def _exness_live_spec_check(account, symbol, workspace_id):
    from backend.app.db import Session
    from backend.app.forex_costs import account_tag, spec_summary

    def check(now):
        try:
            with Session() as session:
                result = spec_summary(session, now, symbol, workspace_id=workspace_id)
            profile = result.get("profile") or {}
            return (result.get("status") == "partial" and profile.get("instrument") == symbol
                    and profile.get("account_tag") == account_tag(account))
        except Exception:
            return False

    return check


def _exness_features_factory(symbol, h4_readers, q2a_fn, workspace_id="exness_forex"):
    def build(tf, close, eval_rows, quote, _beta, *, side=None):
        fx_map = {}
        for sym, r_fn in h4_readers.items():
            prep = prepare_forex_candles(r_fn(14400, close), 14400, close, sym, workspace_id=workspace_id)
            if prep:
                fx_map[sym] = prep
        h4_rows = eval_rows if tf == 14400 else fx_map.get(symbol, [])
        q2a = q2a_fn() or 1.0
        # Standard raw Exness commission ~ \$7/lot = 0.00007 USD/unit on 100k contract (zero on Raw zero/gold fallback)
        comm_price = 0.00007 / q2a if symbol != "XAUUSD" and q2a > 0 else 0.0
        return brain.compute_brain_features(
            venue="exness",
            symbol=symbol,
            as_of=close,
            timeframe=tf,
            eval_candles=eval_rows or [],
            h4_candles=h4_rows,
            quote=quote,
            commission_price=comm_price,
            fee_rate=0.0,
            slip_rate=0.0001,
            fx_h4_by_symbol=fx_map,
            side=side,
        )

    return build


def fwd_exness_targets(api, symbols, start_at=0, caps=None, epoch_id=None, entry_from=0, mode="demo"):
    """All 4 plugins x Exness Forex/Gold pairs with currency cluster, USD conversion & Brain sensors."""
    from backend.app import risk_caps
    from backend.app.db import WorkspaceCandle
    from backend.app.exness_execution import execution_client, history, live_quote
    from backend.app.exness_feed import workspace_for_mode
    from backend.app.forex_symbols import checked_symbol
    from backend.app.runner_broker import ExnessDemoBroker

    caps = caps or risk_caps.DEFAULTS
    account = api.account_id if api is not None else "exness_shadow"
    connection_mode = getattr(api, "_mode", None) if api is not None else "demo"
    workspace_id = workspace_for_mode(connection_mode)
    if api is not None and mode != {"demo": "demo", "real": "live"}[connection_mode]:
        raise ValueError("Exness target and connection mode mismatch")
    if api is not None:
        client = execution_client(api)
        if getattr(client, "is_live", connection_mode == "real") != (connection_mode == "real"):
            raise ValueError("Exness execution client and connection mode mismatch")
        broker = ExnessDemoBroker(client, lambda symbol: live_quote(symbol, account=account), history)

        def equity():
            return float(client.snapshot()["account_state"]["equity"]), int(time.time()), "exness_snapshot"
    else:
        mode = "shadow"

        class _ShadowBroker:
            stop_capable = True

            def find_order(self, key):
                return None

        broker = _ShadowBroker()

        def equity():
            return 10000.0, int(time.time()), "exness_shadow"

    h4_readers = {checked_symbol(sym): _stored(workspace_id, checked_symbol(sym), "4h", "bid") for sym in symbols}
    out = []
    for sym in symbols:
        sym = checked_symbol(sym)
        read = h4_readers[sym]
        q2a_fn = _exness_q2a_factory(sym, workspace_id)
        feat_fn = _exness_features_factory(sym, h4_readers, q2a_fn, workspace_id)

        def quote(symbol=sym):
            if api is not None:
                try:
                    return live_quote(symbol, account=account)
                except Exception:
                    pass
            from sqlalchemy import select as sel

            from backend.app.db import Session

            with Session() as s:
                bid = s.scalar(
                    sel(WorkspaceCandle)
                    .where(
                        WorkspaceCandle.workspace_id == workspace_id,
                        WorkspaceCandle.symbol == symbol,
                        WorkspaceCandle.timeframe == "15m",
                        WorkspaceCandle.price_type == "bid",
                    )
                    .order_by(WorkspaceCandle.time.desc())
                    .limit(1)
                )
                ask = (
                    s.scalar(
                        sel(WorkspaceCandle)
                        .where(
                            WorkspaceCandle.workspace_id == workspace_id,
                            WorkspaceCandle.symbol == symbol,
                            WorkspaceCandle.timeframe == "15m",
                            WorkspaceCandle.price_type == "ask",
                            WorkspaceCandle.time == bid.time,
                        )
                        .limit(1)
                    )
                    if bid
                    else None
                )
            if bid and ask:
                return {"bid": bid.close, "ask": ask.close, "time": bid.time + 900}
            return None

        def candles_for(tf, close, read=read, sym=sym):
            return prepare_forex_candles(read(tf, close), tf, close, sym, workspace_id=workspace_id)

        def sub_for(entry_tf, as_of, sym=sym):
            tf_name = "1h" if entry_tf == 3600 else "15m"
            return _stored(workspace_id, sym, tf_name, "bid")(entry_tf, as_of, bars=16)

        def d1_for(as_of, read=read, sym=sym):
            return prepare_forex_candles(read(14400, as_of, bars=720), 86400, as_of, sym, workspace_id=workspace_id)

        def raw_for(tf, close, read=read):
            rows = read(tf, close)
            return rows if tf == 14400 else aggregate(rows, 14400, tf)

        for name, cfg in FWD1_CONFIGS.items():
            out.append(
                Target(
                    "exness",
                    account,
                    sym,
                    name,
                    mode,
                    broker,
                    candles_for,
                    quote,
                    equity,
                    0.0,
                    timeframes=FWD1_TIMEFRAMES[name],
                    start_at=start_at,
                    risk_pct=caps.risk_per_trade,
                    config=cfg,
                    label=FWD1_LABEL,
                    daily_loss="observe" if mode != "live" and caps.daily_loss_mode == "would_halt" else "halt",
                    pair_policy="per_plugin",
                    caps=caps,
                    epoch_id=epoch_id,
                    entry_from=entry_from,
                    cluster="currency",
                    quote_to_account=q2a_fn,
                    features_fn=feat_fn,
                    raw_candles=raw_for,
                    execution_policy=DEFAULT_POLICIES.get(name),
                    sub_candles=sub_for,
                    d1_candles=d1_for,
                    entry_check=_exness_live_spec_check(account, sym, workspace_id) if mode == "live" else None,
                )
            )
    out.sort(key=lambda t: (t.symbol, t.strategy))
    return out


def exness_targets(api, symbols, size, strategy="donchian_ts_momentum"):
    """Single-strategy Exness compatibility builder."""
    from backend.app.exness_execution import execution_client, history, live_quote
    from backend.app.exness_feed import workspace_for_mode
    from backend.app.runner_broker import ExnessDemoBroker

    workspace_id = workspace_for_mode(getattr(api, "_mode", None))
    account = api.account()
    if account.get("is_demo") is not (api._mode == "demo") or str(account.get("account_id")) != str(api.account_id):
        raise ValueError("Exness account and connection mode mismatch")
    client = execution_client(api)
    if getattr(client, "is_live", api._mode == "real") != (api._mode == "real"):
        raise ValueError("Exness execution client and connection mode mismatch")
    broker = ExnessDemoBroker(client, lambda symbol: live_quote(symbol, account=api.account_id), history)

    def equity():
        return float(client.snapshot()["account_state"]["equity"]), int(time.time()), "exness_snapshot"

    out = []
    for symbol in symbols:
        read = _stored(workspace_id, symbol, "4h", "bid")
        q2a_fn = _exness_q2a_factory(symbol, workspace_id)

        def candles(tf, close, read=read, symbol=symbol):
            return prepare_forex_candles(read(tf, close), tf, close, symbol, workspace_id=workspace_id)

        out.append(
            Target(
                "exness",
                api.account_id,
                symbol,
                strategy,
                "live" if api._mode == "real" else "demo",
                broker,
                candles,
                lambda symbol=symbol: live_quote(symbol, account=api.account_id),
                equity,
                size,
                cluster="currency",
                quote_to_account=q2a_fn,
                entry_check=_exness_live_spec_check(api.account_id, symbol, workspace_id) if api._mode == "real" else None,
            )
        )
    return out


class ExnessRuntimeController:
    """Dynamically switches runner Exness targets, broker client, and per-env risk cap epochs between Demo, Live, and Shadow."""

    def __init__(self, symbols, *, caps=None, epoch_id=None, entry_from=0):
        self.symbols = list(symbols)
        self.caps = caps
        self.epoch_id = epoch_id
        self.entry_from = entry_from
        self.current_mode = None
        self.current_account = None
        self.current_epoch_id = None
        self.api = None
        self.targets = []
        self._manage = {}

    def close(self):
        for api, _ in self._manage.values():
            api.client.close()
        self._manage.clear()
        self._close_entry_client()

    def _close_entry_client(self):
        if self.api is not None:
            try:
                self.api.client.close()
            except Exception:
                pass
            self.api = None

    def sync_targets(self):
        from backend.app.exness_feed import connect_exness
        from backend.app.exness_mode import active_credentials, active_mode

        if os.getenv("RUNNER_EXNESS_MODE", "").strip().lower() == "shadow":
            desired_mode, creds = "shadow", ("", "", "", "")
            desired_account = "exness_shadow"
        else:
            desired_mode = active_mode()
            creds = active_credentials(desired_mode)
            desired_account = creds[2]

        caps_env = "forex_live" if desired_mode == "real" else "forex_demo"
        active_caps, active_epoch_id = load_epoch(environment=caps_env)
        if active_epoch_id is None and self.caps is not None:
            active_caps, active_epoch_id = self.caps, self.epoch_id

        mode_changed = (desired_mode, desired_account) != (self.current_mode, self.current_account)
        epoch_changed = active_epoch_id != self.current_epoch_id

        if mode_changed or epoch_changed:
            if mode_changed:
                self._close_entry_client()
                if desired_mode == "shadow" or not all(creds[:3]):
                    self.api = None
                    runner_mode = "shadow"
                else:
                    try:
                        self.api = connect_exness(desired_mode)
                        if (getattr(self.api, "_mode", None) != desired_mode
                                or self.api.account_id != desired_account or active_mode() != desired_mode):
                            raise ValueError("Exness connection changed during target setup")
                        account = self.api.account()
                        if (account.get("is_demo") is not (desired_mode == "demo")
                                or str(account.get("account_id")) != str(desired_account)
                                or active_mode() != desired_mode):
                            raise ValueError("Exness account changed during target setup")
                    except Exception:
                        if self.api is not None:
                            self.api.client.close()
                        log.exception("Failed connecting Exness (%s); disabling Exness targets for this tick", desired_mode)
                        self.api = None
                        self.targets = []
                        self.current_mode = None
                        self.current_account = None
                        self.current_epoch_id = None
                        return self._management_targets(desired_account=None), (lambda: False)
                    runner_mode = "live" if desired_mode == "real" else "demo"
            else:
                runner_mode = "shadow" if self.api is None else ("live" if desired_mode == "real" else "demo")

            if epoch_changed and not mode_changed:
                self.entry_from = (int(time.time()) // runner.TIMEFRAMES[0] + 1) * runner.TIMEFRAMES[0]
            try:
                targets = fwd_exness_targets(
                    self.api,
                    self.symbols,
                    caps=active_caps,
                    epoch_id=active_epoch_id,
                    entry_from=self.entry_from,
                    mode=runner_mode,
                )
                if self.api is not None and active_mode() != desired_mode:
                    raise ValueError("Exness mode changed during target setup")
            except Exception:
                log.exception("Failed setting up Exness targets for %s", desired_mode)
                self._close_entry_client()
                self.targets = []
                self.current_mode = self.current_account = self.current_epoch_id = None
                return self._management_targets(desired_account=None), (lambda: False)
            self.targets = targets
            startup(self.targets)
            self.current_mode = desired_mode
            self.current_account = desired_account
            self.current_epoch_id = active_epoch_id
            log.info(
                "Runner synced Exness target mode=%s account_tag=%s caps_env=%s epoch=%s",
                runner_mode,
                hashlib.sha256((desired_account or "shadow").encode()).hexdigest()[:12],
                caps_env,
                active_epoch_id,
            )

        def c6_fn(acc=desired_account, em=desired_mode):
            return bool(acc) and em in ("demo", "real") and c6_passed(acc, expected_mode=em)

        return self.targets + self._management_targets(desired_account if self.api else None), c6_fn


    def _management_targets(self, desired_account):
        from backend.app.db import RunnerPosition, Session
        from backend.app.exness_demo_client import ExnessDemoClient, ExnessLiveClient
        from backend.app.exness_execution import history, live_quote
        from backend.app.exness_feed import connect_exness
        from backend.app.exness_mode import active_credentials
        from backend.app.runner_broker import ExnessDemoBroker
        from sqlalchemy import select

        with Session() as session:
            rows = session.execute(select(RunnerPosition.account, RunnerPosition.symbol, RunnerPosition.strategy)
                                   .where(RunnerPosition.venue == "exness", RunnerPosition.status.in_(runner.ACTIVE))).all()
        credentials = {mode: active_credentials(mode) for mode in ("demo", "real")}
        modes = {creds[2]: mode for mode, creds in credentials.items() if all(creds[:3])}
        accounts = {row.account for row in rows if row.account != desired_account}
        for account in self._manage.keys() - accounts:
            api, _ = self._manage.pop(account)
            api.client.close()
        targets = []
        for account in accounts:
            mode = modes.get(account)
            if not mode:
                log.error("Cannot manage inactive Exness position: account credentials unavailable")
                continue
            if account not in self._manage:
                api = None
                try:
                    api = connect_exness(mode, manage_only=True)
                    if api.account_id != account:
                        raise RuntimeError("Management account mismatch")
                    client = (ExnessLiveClient if mode == "real" else ExnessDemoClient)(api, manage_only=True)
                    client.verify_account()
                    self._manage[account] = (api, ExnessDemoBroker(client, None, history))
                except Exception:
                    if api is not None:
                        api.client.close()
                    log.exception("Cannot reconnect inactive Exness account")
                    continue
            _, broker = self._manage[account]
            for _, symbol, strategy in set(row for row in rows if row.account == account):
                # Active SSE is not evidence for another account. Native SL/TP, reconciliation and DELETE remain available.
                def quote(symbol=symbol, account=account):
                    try:
                        return live_quote(symbol, account=account)
                    except Exception:
                        return None
                targets.append(Target("exness", account, symbol, strategy, "live" if mode == "real" else "demo",
                                      broker, lambda *_: [], quote, lambda: None, 0, timeframes=(), manage_only=True))
        return targets


def run():
    import signal
    import threading

    logging.basicConfig(level=logging.INFO)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    futures_targets_list, accounts, legacy_exness_targets = [], set(), []
    caps, epoch_id = load_epoch()
    run_id, entry_from = start_epoch_run(epoch_id, int(time.time()))
    fsyms = [x for x in os.getenv("RUNNER_FUTURES_SYMBOLS", "").split(",") if x]
    if fsyms and os.getenv("RUNNER_FUTURES_START_AT"):
        futures_targets_list += fwd1_targets(fsyms, int(os.environ["RUNNER_FUTURES_START_AT"]), caps, epoch_id, entry_from)
    elif fsyms:
        futures_targets_list += futures_targets(fsyms, float(os.environ["RUNNER_FUTURES_SIZE"]))
    esyms = [x for x in os.getenv("RUNNER_EXNESS_SYMBOLS", "").split(",") if x]
    if esyms and os.getenv("RUNNER_EXNESS_SIZE"):
        from backend.app.exness_feed import connect_exness

        api = connect_exness()
        legacy_exness_targets += exness_targets(api, esyms, float(os.environ["RUNNER_EXNESS_SIZE"]))
        accounts.add(api.account_id)
    if not futures_targets_list and not esyms:
        raise SystemExit("No runner targets: set RUNNER_FUTURES_SYMBOLS and/or RUNNER_EXNESS_SYMBOLS")

    if esyms and not os.getenv("RUNNER_EXNESS_SIZE"):
        fx_ctrl = ExnessRuntimeController(esyms, caps=caps, epoch_id=epoch_id, entry_from=entry_from)
        startup(futures_targets_list)
        try:
            while not stop.is_set():
                try:
                    ex_targets, c6_fn = fx_ctrl.sync_targets()
                    tick(futures_targets_list + ex_targets, c6_passed=c6_fn)
                    if run_id is not None:
                        touch_epoch_run(run_id, int(time.time()))
                except Exception:
                    log.exception("runner tick failed")
                stop.wait(5)
        finally:
            fx_ctrl.close()
        return

    targets = futures_targets_list + legacy_exness_targets
    main(
        targets,
        c6_passed=lambda: bool(accounts) and all(c6_passed(a) for a in accounts),
        stop=stop,
        run_id=run_id,
    )


if __name__ == "__main__":
    run()
