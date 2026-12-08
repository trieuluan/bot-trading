"""Indicator checklist plugin; execution sizing remains a separate risk gate."""
import math
import statistics

id = "blocks"
version = "1.0.0"
requires = ()
config_schema = {
    "version": 1, "strategy": "blocks",
    "blocks": [{"id": "unique string", "type": "ema|atr|donchian|bollinger", "period": "positive integer"}],
}


def evaluate(candles, context):
    config = context["config"]
    blocks = config["blocks"]
    if not isinstance(blocks, list) or not blocks:
        return {"state": "invalid"}
    checks = []
    ids = set()
    for block in blocks:
        name, kind, period = block["id"], block["type"], block["period"]
        if (not isinstance(name, str) or not name or name in ids or kind not in ("ema", "atr", "donchian", "bollinger") or
            type(period) is not int or period < 1):
            return {"state": "invalid", "checklist": checks}
        ids.add(name)
        # Donchian and Bollinger exclude the signal candle for breakout checks.
        data = candles[:-1] if kind in ("donchian", "bollinger") else candles
        if len(data) < period + (kind == "atr"):
            return {"state": "unavailable", "checklist": checks}
        if kind == "ema":
            value = data[0].close
            for candle in data[1:]:
                value += 2 / (period + 1) * (candle.close - value)
        elif kind == "atr":
            values = [max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close)) for p, c in zip(data[-period-1:-1], data[-period:])]
            value = sum(values) / period
        elif kind == "donchian":
            value = {"upper": max(c.high for c in data[-period:]), "lower": min(c.low for c in data[-period:])}
        else:
            std = block.get("std", 2)
            if isinstance(std, bool) or not isinstance(std, (int, float)) or not math.isfinite(std) or std <= 0:
                return {"state": "invalid", "checklist": checks}
            closes = [c.close for c in data[-period:]]
            mean = statistics.fmean(closes)
            deviation = statistics.pstdev(closes) * std
            value = {"middle": mean, "upper": mean + deviation, "lower": mean - deviation}
        checks.append({"id": name, "passed": True, "observed": value, "expected": "indicator available",
                       "reason": "calculated", "as_of": data[-1].time + context["interval"]})
    # ponytail: C4 supplies trading rules; C3 supplies cost-aware portfolio sizing.
    return {"state": "no_signal", "checklist": checks}
