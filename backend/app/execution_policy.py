"""Pure offline dynamic execution policy: HTF structure obstacles, M15/H1 staged entry, and trailing SL.

All calculations run strictly on closed candles up to `as_of` (zero lookahead) with zero DB or network I/O.
"""

import math
from dataclasses import asdict, dataclass

from .strategies._common import atr


def leg_never_opened(leg):
    return leg.get("state") in ("unsent", "not_opened")


@dataclass(frozen=True)
class TakeProfit:
    fraction: float
    r: float | None = None
    stop_r: float | None = None


@dataclass(frozen=True)
class ExecutionPolicy:
    """Execution & trade-management wrapper bound directly to each of the 4 strategies."""

    enabled: bool = True
    entry_timeframe: int = 900  # 900 (M15) for H4 signals, 3600 (H1) for D1 signals
    max_wait_bars: int = 6
    pullback_atr: float = 0.25
    breakout_fallback_atr: float = 0.15
    room_to_run_min_r: float | None = 1.2
    structure_tp_enabled: bool = True
    structure_tp_min_r: float = 1.4
    structure_tp_max_r: float = 3.2
    structure_tp_buffer_atr: float = 0.15
    fallback_tp_r: float = 2.0
    take_profits: tuple[TakeProfit, ...] = (TakeProfit(0.5, 1.5, 0.10), TakeProfit(0.5))
    trail_enabled: bool = True
    trail_activate_r: float = 1.5
    trail_swing_only: bool = True
    trail_buffer_atr: float = 0.20
    be_activate_r: float | None = 1.0
    weekend_flatten_fx: bool = False

    def __post_init__(self):
        parts = self.take_profits
        if not parts:
            return
        if not math.isclose(sum(part.fraction for part in parts), 1.0, abs_tol=1e-9) or any(
            not math.isfinite(part.fraction) or part.fraction <= 0 for part in parts
        ):
            raise ValueError("TP fractions must be positive and sum to one")
        previous_r = 0.0
        previous_stop = float("-inf")
        for index, part in enumerate(parts):
            if part.r is None:
                if index != len(parts) - 1:
                    raise ValueError("Only the final TP can use the native target")
            elif not math.isfinite(part.r) or part.r <= previous_r:
                raise ValueError("TP R values must increase")
            else:
                previous_r = part.r
            if part.stop_r is not None:
                if (not math.isfinite(part.stop_r) or part.stop_r < previous_stop
                        or (part.r is not None and part.stop_r >= part.r)):
                    raise ValueError("Invalid TP stop R")
                previous_stop = part.stop_r

    @property
    def partial_tp_enabled(self):
        return len(self.take_profits) > 1

    @property
    def partial_tp_r(self):
        return self.take_profits[0].r if self.partial_tp_enabled else 1.5

    @property
    def partial_fraction(self):
        return self.take_profits[0].fraction if self.partial_tp_enabled else 0.5


DEFAULT_POLICIES: dict[str, ExecutionPolicy] = {
    "donchian_ts_momentum": ExecutionPolicy(
        entry_timeframe=900,
        max_wait_bars=6,
        pullback_atr=0.25,
        breakout_fallback_atr=0.15,
        room_to_run_min_r=None,
        structure_tp_enabled=False,
        take_profits=(),
        be_activate_r=None,
        trail_enabled=True,
        trail_activate_r=2.0,
        trail_swing_only=True,
        trail_buffer_atr=0.20,
    ),
    "ema_pullback": ExecutionPolicy(
        entry_timeframe=900,
        max_wait_bars=6,
        pullback_atr=0.25,
        breakout_fallback_atr=0.15,
        room_to_run_min_r=1.2,
        structure_tp_enabled=True,
        structure_tp_min_r=1.4,
        structure_tp_max_r=3.2,
        structure_tp_buffer_atr=0.15,
        fallback_tp_r=2.0,
        take_profits=(TakeProfit(0.5, 1.5, 0.10), TakeProfit(0.5)),
        trail_enabled=True,
        trail_activate_r=1.5,
        trail_swing_only=True,
        trail_buffer_atr=0.20,
    ),
    "bb_squeeze_breakout": ExecutionPolicy(
        entry_timeframe=900,
        max_wait_bars=4,
        pullback_atr=0.25,
        breakout_fallback_atr=0.15,
        room_to_run_min_r=1.2,
        structure_tp_enabled=True,
        structure_tp_min_r=1.4,
        structure_tp_max_r=3.2,
        structure_tp_buffer_atr=0.15,
        fallback_tp_r=2.0,
        take_profits=(TakeProfit(0.5, 1.5, 0.10), TakeProfit(0.5)),
        trail_enabled=True,
        trail_activate_r=1.5,
        trail_swing_only=True,
        trail_buffer_atr=0.20,
    ),
    "rsi2_mean_reversion": ExecutionPolicy(
        entry_timeframe=3600,
        max_wait_bars=4,
        pullback_atr=0.20,
        breakout_fallback_atr=0.15,
        room_to_run_min_r=1.0,
        structure_tp_enabled=False,
        take_profits=(),
        trail_enabled=True,
        trail_activate_r=1.2,
        trail_swing_only=False,
        trail_buffer_atr=0.10,
    ),
}


def policy_summary(strategy: str) -> dict:
    """Serialize the execution policy attached to `strategy` for /api/brain/strategies."""
    policy = DEFAULT_POLICIES.get(strategy, ExecutionPolicy())
    return {**asdict(policy), "partial_tp_enabled": policy.partial_tp_enabled,
            "partial_tp_r": policy.partial_tp_r, "partial_fraction": policy.partial_fraction}


def take_profits(plan: dict) -> list[dict]:
    if "take_profits" in plan:
        return list(plan["take_profits"] or [])
    parts = []
    if plan.get("partial_enabled") and plan.get("tp1") is not None:
        fraction = plan.get("partial_fraction", 0.5)
        parts.append({"name": "tp1", "price": plan["tp1"], "fraction": fraction, "stop_r": 0.10})
    if plan.get("tp2") is not None:
        parts.append({"name": "main", "price": plan["tp2"],
                      "fraction": 1.0 - parts[0]["fraction"] if parts else 1.0, "stop_r": None})
    return parts

def take_profit_labels(parts: list[dict]) -> dict[str, str]:
    names = [part["name"] for part in parts]
    numbers = [int(name[2:]) for name in names if name.startswith("tp") and name[2:].isdigit()]
    return {name: (f"TP{int(name[2:])}" if name.startswith("tp") and name[2:].isdigit()
                   else f"TP{max(numbers) + 1}" if name == "main" and numbers
                   else "TP" if name == "main" else name) for name in names}


def confirmed_pivots(candles: list, *, left: int = 3, right: int = 3) -> tuple[list[float], list[float]]:
    """Return confirmed swing highs and swing lows from strictly closed candles (zero lookahead).

    A bar at `i` is confirmed only once `right` closed bars exist to its right (`i <= n - 1 - right`).
    """
    n = len(candles) if candles else 0
    if n < left + right + 1:
        return [], []
    highs: list[float] = []
    lows: list[float] = []
    for i in range(left, n - right):
        window = candles[i - left : i + right + 1]
        hi = candles[i].high
        lo = candles[i].low
        max_hi = max(c.high for c in window)
        min_lo = min(c.low for c in window)
        if hi >= max_hi and any(c.high < hi for k, c in enumerate(window) if k != left):
            highs.append(float(hi))
        if lo <= min_lo and any(c.low > lo for k, c in enumerate(window) if k != left):
            lows.append(float(lo))
    return highs, lows


def unbroken_pivots(
    candles: list, *, left: int = 3, right: int = 3
) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    """Return confirmed (time, level) swing highs/lows that have NOT been broken by any subsequent closed bar."""
    n = len(candles) if candles else 0
    if n < left + right + 1:
        return [], []
    highs: list[tuple[int, float]] = []
    lows: list[tuple[int, float]] = []
    for i in range(left, n - right):
        window = candles[i - left : i + right + 1]
        hi = float(candles[i].high)
        lo = float(candles[i].low)
        max_hi = max(c.high for c in window)
        min_lo = min(c.low for c in window)
        t_i = int(candles[i].time)
        if (
            hi >= max_hi
            and any(c.high < hi for k, c in enumerate(window) if k != left)
            and all(float(candles[j].high) <= hi for j in range(i + 1, n))
        ):
            highs.append((t_i, hi))
        if (
            lo <= min_lo
            and any(c.low > lo for k, c in enumerate(window) if k != left)
            and all(float(candles[j].low) >= lo for j in range(i + 1, n))
        ):
            lows.append((t_i, lo))
    return highs, lows


def find_swing_obstacles(
    *,
    side: str,
    entry: float,
    candles_htf: list,
    candles_d1: list | None = None,
) -> list[float]:
    """Return confirmed, unbroken opposing structure levels beyond `entry`, sorted nearest-first."""
    htf_slice = (candles_htf or [])[-120:]
    htf_hi, htf_lo = unbroken_pivots(htf_slice, left=3, right=3)
    raw: list[float] = [lvl for _t, lvl in (htf_hi if side == "long" else htf_lo)]
    if candles_d1:
        d1_slice = candles_d1[-90:]
        d1_hi, d1_lo = unbroken_pivots(d1_slice, left=3, right=3)
        for t_piv, lvl in d1_hi if side == "long" else d1_lo:
            after_d1 = [c for c in htf_slice if int(c.time) >= t_piv + 86400]
            still_intact = (
                all(float(c.high) <= lvl for c in after_d1)
                if side == "long"
                else all(float(c.low) >= lvl for c in after_d1)
            )
            if still_intact:
                raw.append(lvl)
    filtered = [lvl for lvl in raw if (lvl > entry if side == "long" else lvl < entry)]
    filtered.sort(key=lambda lvl: abs(lvl - entry))
    deduped: list[float] = []
    seen: set[float] = set()
    for lvl in filtered:
        key = round(lvl, 8)
        if key not in seen:
            seen.add(key)
            deduped.append(lvl)
    return deduped


def build_execution_plan(
    *,
    strategy: str,
    side: str,
    entry: float,
    stop: float,
    target: float | None,
    as_of: int,
    candles_htf: list,
    candles_d1: list | None = None,
    policy: ExecutionPolicy | None = None,
) -> dict:
    """Construct the initial dynamic execution plan and immutable Baseline 2R reference at signal close."""
    policy = policy or DEFAULT_POLICIES.get(strategy, ExecutionPolicy())
    direction = 1 if side == "long" else -1
    risk_dist = abs(float(entry) - float(stop))
    atr_htf = (
        float(atr(candles_htf, 14))
        if candles_htf and len(candles_htf) >= 15
        else risk_dist / 2.0
    )

    baseline_target = (
        float(entry) + direction * 2.0 * risk_dist
        if (target is not None or policy.structure_tp_enabled)
        else None
    )
    baseline_2r = {
        "side": side,
        "entry": float(entry),
        "stop": float(stop),
        "target": baseline_target,
        "risk_dist": risk_dist,
    }

    obstacles = find_swing_obstacles(
        side=side,
        entry=float(entry),
        candles_htf=candles_htf,
        candles_d1=candles_d1,
    )
    nearest_obstacle = obstacles[0] if obstacles else None
    room_to_run_r = (
        abs(nearest_obstacle - float(entry)) / risk_dist
        if (nearest_obstacle is not None and risk_dist > 0)
        else None
    )

    if (
        policy.room_to_run_min_r is not None
        and room_to_run_r is not None
        and room_to_run_r < policy.room_to_run_min_r
    ):
        return {
            "strategy": strategy,
            "stage": "blocked",
            "blocked_reason": f"room_to_run:{room_to_run_r:.2f}R<{policy.room_to_run_min_r:.2f}R",
            "signal_close": int(as_of),
            "entry_timeframe": policy.entry_timeframe,
            "max_wait_bars": policy.max_wait_bars,
            "bars_waited": 0,
            "signal_entry": float(entry),
            "initial_stop": float(stop),
            "current_stop": float(stop),
            "risk_dist": risk_dist,
            "atr_htf": atr_htf,
            "tp1": None,
            "tp2": baseline_target,
            "tp_source": "blocked_room_to_run",
            "nearest_obstacle": nearest_obstacle,
            "room_to_run_r": round(room_to_run_r, 4),
            "baseline_2r": baseline_2r,
        }

    tp_source = "native"
    tp2 = float(target) if target is not None else None
    if policy.structure_tp_enabled and risk_dist > 0:
        in_band = [
            obs
            for obs in obstacles
            if policy.structure_tp_min_r <= abs(obs - float(entry)) / risk_dist <= policy.structure_tp_max_r
        ]
        if in_band:
            obs = in_band[0]
            raw_tp = obs - direction * policy.structure_tp_buffer_atr * atr_htf
            if direction * (raw_tp - float(entry)) >= 1.25 * risk_dist:
                tp2 = float(raw_tp)
                tp_source = "structure"
            else:
                tp2 = float(entry) + direction * policy.fallback_tp_r * risk_dist
                tp_source = "fallback_2r"
        else:
            tp2 = float(entry) + direction * policy.fallback_tp_r * risk_dist
            tp_source = "fallback_2r"

    if policy.take_profits and policy.take_profits[-1].r is not None and risk_dist > 0:
        tp2 = float(entry) + direction * policy.take_profits[-1].r * risk_dist

    take_profits = []
    carry = 0.0
    if policy.take_profits and risk_dist > 0:
        for index, part in enumerate(policy.take_profits):
            final = index == len(policy.take_profits) - 1
            price = tp2 if part.r is None else float(entry) + direction * part.r * risk_dist
            if not final and tp2 is not None and direction * (tp2 - price) <= 0.1 * risk_dist:
                carry += part.fraction
                continue
            take_profits.append({"name": "main" if final else f"tp{index + 1}",
                                 "price": price, "r": part.r, "fraction": part.fraction + carry,
                                 "stop_r": part.stop_r})
            carry = 0.0
    elif not policy.take_profits and tp2 is not None:
        take_profits.append({"name": "main", "price": tp2, "fraction": 1.0, "stop_r": None})
    tp1 = next((part["price"] for part in take_profits if part["name"] == "tp1"), None)

    return {
        "strategy": strategy,
        "stage": "staging" if policy.max_wait_bars > 0 else "immediate",
        "signal_close": int(as_of),
        "expires_at": int(as_of) + policy.max_wait_bars * policy.entry_timeframe,
        "entry_timeframe": policy.entry_timeframe,
        "max_wait_bars": policy.max_wait_bars,
        "bars_waited": 0,
        "signal_entry": float(entry),
        "fill_entry": None,
        "fill_reason": None,
        "initial_stop": float(stop),
        "current_stop": float(stop),
        "risk_dist": risk_dist,
        "atr_htf": atr_htf,
        "tp1": tp1,
        "tp2": tp2,
        "take_profits": take_profits,
        "tp_source": tp_source,
        "partial_enabled": any(part["name"] != "main" for part in take_profits),
        "partial_fraction": policy.partial_fraction,
        "tp1_done": False,
        "split_legs": False,
        "single_leg_fallback": False,
        "trail_enabled": policy.trail_enabled,
        "trail_activate_r": policy.trail_activate_r,
        "trail_swing_only": policy.trail_swing_only,
        "trail_buffer_atr": policy.trail_buffer_atr,
        "be_activate_r": policy.be_activate_r,
        "weekend_flatten_fx": policy.weekend_flatten_fx,
        "trail_activated": False,
        "nearest_obstacle": nearest_obstacle,
        "room_to_run_r": round(room_to_run_r, 4) if room_to_run_r is not None else None,
        "baseline_2r": baseline_2r,
    }


def evaluate_staged_entry(
    plan: dict,
    side: str,
    sub_candles: list,
    now: int,
    *,
    cost_to_risk: float | None = None,
    max_cost_to_risk: float = 0.08,
    policy: ExecutionPolicy | None = None,
) -> dict:
    """Evaluate closed M15/H1 bars inside the staging window for pullback fill or market fallback."""
    tf = int(plan.get("entry_timeframe") or 900)
    sig_close = int(plan.get("signal_close") or 0)
    max_wait = int(plan.get("max_wait_bars") or 0)
    expires_at = int(plan.get("expires_at") or (sig_close + max_wait * tf))

    window = [
        c
        for c in sorted(sub_candles or [], key=lambda row: row.time)
        if c.time >= sig_close and c.time + tf <= int(now)
    ]
    bars_waited = len(window)
    direction = 1 if side == "long" else -1
    stop = float(plan["initial_stop"])
    sig_entry = float(plan["signal_entry"])
    atr_htf = float(plan.get("atr_htf") or abs(sig_entry - stop) / 2.0)
    tp2 = plan.get("tp2")

    policy = policy or DEFAULT_POLICIES.get(plan.get("strategy", ""), ExecutionPolicy())
    pb_atr = policy.pullback_atr
    bo_atr = policy.breakout_fallback_atr

    # 1. Invalidation check: SL touched during staging cancels the setup cleanly.
    for bar in window:
        if (side == "long" and bar.low <= stop) or (side == "short" and bar.high >= stop):
            return {"action": "cancel", "reason": "staging_stop_invalidated", "bars_waited": bars_waited}

    def _rr_ok(px: float) -> bool:
        risk = direction * (px - stop)
        if risk <= 0:
            return False
        if tp2 is None:
            return True
        reward = direction * (float(tp2) - px)
        return reward / risk >= 1.1

    if window:
        last = window[-1]
        if cost_to_risk is not None and cost_to_risk > max_cost_to_risk and int(now) < expires_at:
            return {"action": "wait", "reason": "micro_spread_elevated", "bars_waited": bars_waited}

        # 2. Pullback fill: price dipped into favorable zone and closed rebounding in signal direction.
        span = last.high - last.low
        if side == "long":
            dipped = min(c.low for c in window) <= sig_entry - pb_atr * atr_htf
            wick_rebound = span > 0 and (last.close - last.low) / span >= 0.4
            rebounded = (last.close > last.open or wick_rebound) and last.close <= sig_entry
        else:
            dipped = max(c.high for c in window) >= sig_entry + pb_atr * atr_htf
            wick_rebound = span > 0 and (last.high - last.close) / span >= 0.4
            rebounded = (last.close < last.open or wick_rebound) and last.close >= sig_entry
        if dipped and rebounded and _rr_ok(last.close):
            return {
                "action": "enter",
                "reason": "pullback_fill",
                "ref_price": float(last.close),
                "bars_waited": bars_waited,
            }

        # 3. Breakout fallback: price ran ahead >= breakout_fallback_atr -> enter immediately so strong waves are never missed.
        broke_out = (
            last.close >= sig_entry + bo_atr * atr_htf
            if side == "long"
            else last.close <= sig_entry - bo_atr * atr_htf
        )
        if broke_out:
            if _rr_ok(last.close):
                return {
                    "action": "enter",
                    "reason": "market_fallback_breakout",
                    "ref_price": float(last.close),
                    "bars_waited": bars_waited,
                }
            return {"action": "cancel", "reason": "staging_chased_too_far", "bars_waited": bars_waited}

    # 4. Timeout fallback: window expired without stop breach -> enter at market so we never miss moves.
    if int(now) >= expires_at or bars_waited >= max_wait:
        ref = float(window[-1].close) if window else sig_entry
        if _rr_ok(ref):
            return {
                "action": "enter",
                "reason": "market_fallback_timeout",
                "ref_price": ref,
                "bars_waited": bars_waited,
            }
        return {"action": "cancel", "reason": "staging_chased_too_far", "bars_waited": bars_waited}

    return {"action": "wait", "reason": "awaiting_pullback", "bars_waited": bars_waited}


def compute_trailing_stop(
    plan: dict,
    side: str,
    entry: float,
    current_stop: float,
    htf_candles: list,
    policy: ExecutionPolicy | None = None,
) -> float | None:
    """Compute a monotonic tightened SL once profit clears activation threshold and HTF swing forms."""
    if not plan or not htf_candles:
        return None
    policy = policy or DEFAULT_POLICIES.get(plan.get("strategy", ""), ExecutionPolicy())
    trail_enabled = bool(plan.get("trail_enabled", policy.trail_enabled))
    if not trail_enabled:
        return None

    direction = 1 if side == "long" else -1
    risk_dist = float(plan.get("risk_dist") or abs(float(entry) - float(plan.get("initial_stop", current_stop))))
    if risk_dist <= 0:
        return None
    atr_htf = float(plan.get("atr_htf") or risk_dist / 2.0)
    last_close = float(htf_candles[-1].close)
    activate_r = float(plan.get("trail_activate_r", policy.trail_activate_r))
    swing_only = bool(plan.get("trail_swing_only", policy.trail_swing_only))
    buf_atr = float(plan.get("trail_buffer_atr", policy.trail_buffer_atr))

    r_now = direction * (last_close - float(entry)) / risk_dist
    reached = r_now >= activate_r
    full_trail = reached
    be_activate_r = plan.get("be_activate_r", policy.be_activate_r)
    be_reached = be_activate_r is not None and r_now >= float(be_activate_r)
    if not full_trail and not be_reached:
        return None

    if not full_trail:
        candidate = float(entry) + direction * 0.05 * risk_dist
    else:
        be_buffer = 0.10 if swing_only else 0.05
        candidate = float(entry) + direction * be_buffer * risk_dist

        if swing_only and len(htf_candles) >= 5:
            swings_hi, swings_lo = confirmed_pivots(htf_candles[-60:], left=2, right=2)
            if side == "long":
                valid = [lvl - buf_atr * atr_htf for lvl in swings_lo if (lvl - buf_atr * atr_htf) < last_close]
                if valid:
                    candidate = max(candidate, max(valid))
            else:
                valid = [lvl + buf_atr * atr_htf for lvl in swings_hi if (lvl + buf_atr * atr_htf) > last_close]
                if valid:
                    candidate = min(candidate, min(valid))

    if side == "long":
        if candidate > float(current_stop) + 1e-9 and candidate < last_close:
            return float(candidate)
    else:
        if candidate < float(current_stop) - 1e-9 and candidate > last_close:
            return float(candidate)
    return None
