"""Bot Brain: point-in-time market sensors, Nấc 1 physical gates, and counterfactual shadow labeling."""

import math
from datetime import datetime, timezone

from sqlalchemy import select

from . import macro_calendar
from .db import EvaluationTrace
from .evaluation_trace import label_shadow_trace
from .risk_admission import btc_beta, currency_legs
from .strategies import atr_regime
from .strategies._common import atr, bands


def utc_session_name(timestamp: int) -> str:
    """UTC session bucket for physical rollover & liquidity telemetry.

    "rollover" = 21:00-22:59 UTC only. H4/D1 closes (00/04/08/12/16/20 UTC) never land there, see
    `evaluate_physical_gates`.
    """
    hour = datetime.fromtimestamp(timestamp, timezone.utc).hour
    if 21 <= hour < 23:
        return "rollover"
    if 0 <= hour < 7:
        return "asia"
    if 7 <= hour < 13:
        return "london"
    if 13 <= hour < 17:
        return "overlap"
    return "ny"


def efficiency_ratio(candles, period: int = 20) -> float | None:
    """Kaufman Efficiency Ratio in [0, 1] using strictly closed candles."""
    if not candles or len(candles) < period + 1:
        return None
    net = abs(candles[-1].close - candles[-1 - period].close)
    path = sum(abs(candles[i].close - candles[i - 1].close) for i in range(len(candles) - period, len(candles)))
    if not math.isfinite(net) or not math.isfinite(path) or path <= 0:
        return 0.0
    return min(1.0, max(0.0, net / path))


def bollinger_bandwidth(candles, period: int = 20, mult: float = 2.0) -> float | None:
    """Relative Bollinger band width (upper - lower) / mid."""
    if not candles or len(candles) < period:
        return None
    mid, upper, lower = bands(candles, period, mult)
    if not math.isfinite(mid) or mid <= 0:
        return None
    width = (upper - lower) / mid
    return width if math.isfinite(width) and width >= 0 else None


def compute_currency_strength(symbol: str, h4_by_symbol: dict | None, period: int = 20) -> tuple[float | None, int | None]:
    """Cross-sectional relative currency strength (base minus quote) across closed H4 FX bars."""
    legs = currency_legs(symbol)
    if legs is None or not h4_by_symbol:
        return None, None
    scores: dict[str, list[float]] = {}
    latest_as_of: int | None = None
    for pair, rows in h4_by_symbol.items():
        pair_legs = currency_legs(pair)
        if pair_legs is None or not rows or len(rows) < period + 1:
            continue
        prev_close = rows[-1 - period].close
        last_close = rows[-1].close
        if prev_close <= 0 or last_close <= 0:
            continue
        ret = math.log(last_close / prev_close)
        if not math.isfinite(ret):
            continue
        for ccy, sign in pair_legs:
            scores.setdefault(ccy, []).append(sign * ret)
        latest_as_of = max(latest_as_of or 0, rows[-1].time + 14400)
    (base, _), (quote, _) = legs
    if base not in scores or quote not in scores:
        return None, None
    strength = (sum(scores[base]) / len(scores[base])) - (sum(scores[quote]) / len(scores[quote]))
    return (strength if math.isfinite(strength) else None), latest_as_of


def compute_btc_correlation(symbol: str, timeframe: int, as_of: int, beta_candles: dict | None) -> float | None:
    """90-day Pearson return correlation with BTC_USDT at `as_of`."""
    if not beta_candles or symbol not in beta_candles or "BTC_USDT" not in beta_candles:
        return None
    if symbol == "BTC_USDT":
        return 1.0
    if timeframe not in (14400, 86400) or type(as_of) is not int:
        return None
    count = 90 * 86400 // timeframe + 1
    end = as_of // timeframe * timeframe

    def returns(name: str):
        rows = [(t, p) for t, p in beta_candles.get(name, ()) if end - (count - 1) * timeframe <= t <= end]
        if len(rows) != count:
            return None
        rows.sort()
        if any(
            t != end - (count - 1 - i) * timeframe or not isinstance(p, (int, float)) or not math.isfinite(p) or p <= 0
            for i, (t, p) in enumerate(rows)
        ):
            return None
        return [rows[i][1] / rows[i - 1][1] - 1 for i in range(1, count)]

    a, b = returns("BTC_USDT"), returns(symbol)
    if a is None or b is None:
        return None
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((x - mb) ** 2 for x in b)
    if va <= 0 or vb <= 0:
        return 1.0 if btc_beta(symbol, beta_candles, as_of, timeframe) else None
    corr = sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)
    return max(-1.0, min(1.0, corr)) if math.isfinite(corr) else None


def compute_brain_features(
    *,
    venue: str,
    symbol: str,
    as_of: int,
    timeframe: int,
    eval_candles: list,
    h4_candles: list | None = None,
    quote: dict | None = None,
    funding: dict | None = None,
    commission_price: float = 0.0,
    fee_rate: float = 0.0004,
    slip_rate: float = 0.0002,
    stop_atr: float = 2.0,
    beta_candles: dict | None = None,
    fx_h4_by_symbol: dict | None = None,
) -> dict:
    """Compute point-in-time Brain features strictly <= `as_of`."""
    features: dict = {
        "utc_session": {"value": utc_session_name(as_of), "as_of": as_of, "source": "utc_clock"}
    }
    window = int(macro_calendar.COVERAGE_START) + 4 * 3600
    if window <= as_of < int(macro_calendar.COVERAGE_END) - 4 * 3600:
        features["macro_safe"] = {
            "value": 1 if macro_calendar.is_macro_safe(as_of) else 0,
            "as_of": as_of,
            "source": "macro_calendar",
        }

    h4 = h4_candles if h4_candles is not None else (eval_candles if timeframe == 14400 else [])
    atr_val = atr(eval_candles, 14) if eval_candles and len(eval_candles) > 14 else None
    if atr_val is not None and math.isfinite(atr_val) and atr_val > 0:
        features["atr"] = {"value": atr_val, "as_of": as_of, "source": f"{venue}_candles_{timeframe}"}

    regime = atr_regime.snapshot(h4, as_of)
    if regime is not None:
        features["atr_regime"] = {"value": regime.regime, "as_of": regime.as_of, "source": f"{venue}_h4"}
    elif h4 and len(h4) >= 21:
        cur_atr, prev_atr = atr(h4, 14), atr(h4[:-6], 14)
        if all(math.isfinite(v) and v > 0 for v in (cur_atr, prev_atr)):
            features["atr_regime"] = {
                "value": "expansion" if cur_atr > prev_atr else "contraction",
                "as_of": as_of,
                "source": f"{venue}_h4",
            }

    er = efficiency_ratio(h4, 20)
    if er is not None:
        features["er_h4"] = {"value": er, "as_of": as_of, "source": f"{venue}_h4"}

    bw = bollinger_bandwidth(eval_candles, 20, 2.0)
    if bw is not None:
        features["bandwidth"] = {"value": bw, "as_of": as_of, "source": f"{venue}_candles_{timeframe}"}

    # Cost/R normalized by stop distance (stop_atr * ATR).
    if atr_val and atr_val > 0 and eval_candles:
        ref_price = eval_candles[-1].close
        if quote and quote.get("bid") and quote.get("ask") and quote.get("time") is not None:
            q_ts = int(quote["time"])
            if q_ts <= as_of and as_of - q_ts <= 300:
                spread = max(0.0, float(quote["ask"]) - float(quote["bid"]))
                rt_cost = spread + commission_price + 2.0 * ref_price * (fee_rate + slip_rate)
                c2r = rt_cost / (stop_atr * atr_val)
                if math.isfinite(c2r) and c2r >= 0:
                    features["cost_to_risk"] = {"value": c2r, "as_of": q_ts, "source": f"{venue}_quote"}
        elif venue == "mexc" and ref_price > 0:
            rt_cost = 2.0 * ref_price * (fee_rate + slip_rate)
            c2r = rt_cost / (stop_atr * atr_val)
            if math.isfinite(c2r) and c2r >= 0:
                features["cost_to_risk"] = {"value": c2r, "as_of": as_of, "source": "mexc_modeled_cost"}

    if funding and funding.get("value") is not None and type(funding.get("as_of")) is int and funding["as_of"] <= as_of:
        features["funding"] = funding

    if venue == "exness" and fx_h4_by_symbol:
        strength, s_ts = compute_currency_strength(symbol, fx_h4_by_symbol, period=20)
        if strength is not None and s_ts is not None:
            features["currency_strength"] = {
                "value": strength,
                "as_of": min(s_ts, as_of),
                "source": "exness_h4_basket",
            }

    if venue == "mexc" and beta_candles:
        corr = compute_btc_correlation(symbol, timeframe, as_of, beta_candles)
        if corr is not None:
            features["btc_correlation"] = {"value": corr, "as_of": as_of, "source": f"{venue}_beta_{timeframe}"}

    return features


def evaluate_physical_gates(*, venue: str, features: dict, max_cost_to_risk: float = 0.08) -> list[str]:
    """Tier-1 zero-parameter physical gates (`would_block` reasons).

    Known limit: `rollover_window` (Exness only) fires only when `as_of` is in 21-23 UTC. Runner H4/D1 closes are
    00/04/08/12/16/20 UTC, so this gate does NOT fire at H4/D1 (gate stays `observe`). It is deliberately not widened to
    20:00 UTC: that is the US-afternoon close (15:00 EST / 16:00 EDT), not rollover (17:00 New York = 21:00 UTC in
    summer, 22:00 UTC in winter); flagging it would add noise to every US-session H4 bar, and real spread widening is
    already caught by `high_cost_to_risk` from the live quote. If rollover is later verified on real Exness Demo data,
    apply it at M15/H1 fill time (`advance_execution`, staged entry), not at the 20:00 UTC H4 close.
    """
    reasons: list[str] = []
    macro = (features.get("macro_safe") or {}).get("value")
    if macro == 0:
        reasons.append("macro_window")
    session_name = (features.get("utc_session") or {}).get("value")
    if venue == "exness" and session_name == "rollover":
        reasons.append("rollover_window")
    c2r = (features.get("cost_to_risk") or {}).get("value")
    if isinstance(c2r, (int, float)) and not isinstance(c2r, bool) and c2r > max_cost_to_risk:
        reasons.append("high_cost_to_risk")
    return reasons


def _simulate_planned_r(
    planned: dict,
    future_bars: list,
    timeframe: int,
    max_hold_bars: int,
    cost_r: float,
    *,
    sl_reason: str = "shadow_sl",
    tp_reason: str = "shadow_tp",
) -> tuple[int, float, float, str] | None:
    """Simulate a single entry/stop/target setup conservatively on closed bars (SL checked before TP)."""
    side = planned.get("side")
    entry = planned.get("entry")
    stop = planned.get("stop")
    target = planned.get("target")
    if side not in ("long", "short") or entry is None or stop is None:
        return None
    risk_dist = abs(float(entry) - float(stop))
    if risk_dist <= 0 or not math.isfinite(risk_dist):
        return None
    for idx, bar in enumerate(future_bars, start=1):
        hit_sl = bar.low <= stop if side == "long" else bar.high >= stop
        hit_tp = target is not None and (bar.high >= target if side == "long" else bar.low <= target)
        if hit_sl:
            return (bar.time + timeframe, -1.0 - cost_r, float(stop), sl_reason)
        if hit_tp:
            gross_r = abs(float(target) - float(entry)) / risk_dist
            return (bar.time + timeframe, gross_r - cost_r, float(target), tp_reason)
        if idx >= max_hold_bars:
            sign = 1.0 if side == "long" else -1.0
            gross_r = sign * (float(bar.close) - float(entry)) / risk_dist
            return (bar.time + timeframe, gross_r - cost_r, float(bar.close), "horizon_close")
    return None


def advance_shadow_traces(
    session,
    *,
    market: str,
    symbol: str,
    candles: list,
    timeframe: int,
    max_hold_bars: int = 30,
    strategies_filter: tuple[str, ...] | None = None,
) -> int:
    """Resolve unlabeled unexecuted traces with planned Entry/SL/TP on subsequent closed candles.

    Writes labels ONLY with `source='shadow_counterfactual'`, keeping them segregated from real fills.
    """
    if not candles:
        return 0
    query = select(EvaluationTrace).where(
        EvaluationTrace.market == market,
        EvaluationTrace.symbol == symbol,
        EvaluationTrace.order_id.is_(None),
        EvaluationTrace.label.is_(None),
    )
    if strategies_filter is not None:
        query = query.where(EvaluationTrace.strategy.in_(strategies_filter))
    traces = session.scalars(query.order_by(EvaluationTrace.as_of.asc())).all()
    if not traces:
        return 0

    ordered = sorted(candles, key=lambda c: c.time)
    labeled = 0
    for trace in traces:
        snap = trace.snapshot or {}
        planned = snap.get("planned")
        if not isinstance(planned, dict):
            continue
        future_bars = [c for c in ordered if c.time >= trace.as_of]
        if not future_bars:
            continue
        cost_r = float(((snap.get("features") or {}).get("cost_to_risk") or {}).get("value") or 0.0)
        resolved = _simulate_planned_r(planned, future_bars, timeframe, max_hold_bars, cost_r)
        if resolved is not None:
            closed_at, r_mult, exit_px, reason = resolved
            label_shadow_trace(
                trace,
                closed_at=int(closed_at),
                r_multiple=r_mult,
                exit_price=exit_px,
                reason=reason,
                source="shadow_counterfactual",
            )
            labeled += 1
    return labeled


def advance_baseline_2r_shadows(
    session,
    *,
    market: str,
    symbol: str,
    candles: list,
    timeframe: int,
    max_hold_bars: int = 30,
    strategies_filter: tuple[str, ...] | None = None,
) -> int:
    """Resolve fixed Baseline-2R shadow references inside `trace.snapshot` without mutating `trace.label`."""
    if not candles:
        return 0
    query = select(EvaluationTrace).where(
        EvaluationTrace.market == market,
        EvaluationTrace.symbol == symbol,
    )
    if strategies_filter is not None:
        query = query.where(EvaluationTrace.strategy.in_(strategies_filter))
    traces = session.scalars(query.order_by(EvaluationTrace.as_of.asc())).all()
    if not traces:
        return 0

    ordered = sorted(candles, key=lambda c: c.time)
    updated = 0
    for trace in traces:
        snap = trace.snapshot if isinstance(trace.snapshot, dict) else {}
        if snap.get("baseline_2r_outcome") is not None:
            continue
        planned = snap.get("planned")
        baseline = planned.get("baseline_2r") if isinstance(planned, dict) else None
        if not isinstance(baseline, dict):
            continue
        future_bars = [c for c in ordered if c.time >= trace.as_of]
        if not future_bars:
            continue
        cost_r = float(((snap.get("features") or {}).get("cost_to_risk") or {}).get("value") or 0.0)
        resolved = _simulate_planned_r(
            baseline,
            future_bars,
            timeframe,
            max_hold_bars,
            cost_r,
            sl_reason="baseline_sl",
            tp_reason="baseline_tp",
        )
        if resolved is not None:
            closed_at, r_mult, exit_px, reason = resolved
            trace.snapshot = {
                **snap,
                "baseline_2r_outcome": {
                    "r_multiple": round(float(r_mult), 4),
                    "exit_price": float(exit_px),
                    "reason": reason,
                    "resolved_at": int(closed_at),
                },
            }
            updated += 1
    return updated
