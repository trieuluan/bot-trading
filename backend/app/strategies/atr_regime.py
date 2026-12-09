"""Offline H4 ATR regime snapshots and strategy filter adapter.

Candle timestamps are UTC opening seconds. Inputs must contain only closed,
contiguous candles; 21 are needed for both 14-period true-range averages.
"""
import math
from dataclasses import dataclass

from ._common import atr

H4 = 4 * 60 * 60


@dataclass(frozen=True)
class AtrRegime:
    as_of: int  # close time of the last candle
    current: float
    previous: float
    regime: str


def snapshot(candles, as_of):
    """Return an AtrRegime or None when the H4 data is unavailable."""
    try:
        if type(as_of) is not int or len(candles) < 21:
            return None
        previous_time = None
        for candle in candles:
            t = candle.time
            values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
            if (type(t) is not int or t % H4 or t + H4 > as_of or
                    (previous_time is not None and t != previous_time + H4) or
                    any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in values) or
                    candle.low <= 0 or candle.volume < 0 or candle.low > min(candle.open, candle.close) or
                    candle.high < max(candle.open, candle.close)):
                return None
            previous_time = t
        close_time = previous_time + H4
        if as_of >= close_time + H4:
            return None
        current, previous = atr(candles, 14), atr(candles[:-6], 14)
        if not all(math.isfinite(value) and value > 0 for value in (current, previous)):
            return None
        return AtrRegime(close_time, current, previous, "expansion" if current > previous else "contraction")
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def filter_block(regime_snapshot, allowed):
    """Build strategies.evaluate's filter callback for one fixed regime."""
    if allowed not in ("expansion", "contraction"):
        raise ValueError("allowed must be expansion or contraction")

    def check(features):
        as_of = features["as_of"]
        valid = (isinstance(regime_snapshot, AtrRegime) and type(as_of) is int and
                 type(regime_snapshot.as_of) is int and regime_snapshot.as_of % H4 == 0 and
                 regime_snapshot.as_of <= as_of < regime_snapshot.as_of + H4 and
                 all(type(v) in (int, float) and math.isfinite(v) and v > 0
                     for v in (regime_snapshot.current, regime_snapshot.previous)) and
                 regime_snapshot.regime == ("expansion" if regime_snapshot.current > regime_snapshot.previous else "contraction"))
        passed = valid and regime_snapshot.regime == allowed
        return {"passed": bool(passed), "reason": ("atr_regime_unavailable" if not valid else
                "atr_regime_match" if passed else "atr_regime_mismatch"),
                "as_of": regime_snapshot.as_of if valid else as_of}

    return check
