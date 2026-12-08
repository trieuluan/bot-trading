"""Shared offline strategy rules; execution and sizing belong to later gates."""
import math
import statistics


def parameters(context, defaults):
    config = context['config']
    if set(config) - {'version', 'strategy', *defaults}:
        raise ValueError('unknown parameter')
    values = {key: config.get(key, value) for key, value in defaults.items()}
    for key, value in values.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError('invalid parameter')
        if isinstance(defaults[key], int) and type(value) is not int:
            raise ValueError('invalid period')
    return values


def atr(candles, period):
    return sum(max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close))
               for p, c in zip(candles[-period-1:-1], candles[-period:])) / period


def ema(candles, period):
    value = candles[0].close
    for candle in candles[1:]:
        value += 2 / (period + 1) * (candle.close - value)
    return value


def bands(candles, period, std):
    closes = [c.close for c in candles[-period:]]
    mean = statistics.fmean(closes)
    deviation = statistics.pstdev(closes) * std
    return mean, mean + deviation, mean - deviation


def decision(candles, context, side, distance, target, checks):
    # ponytail: caller supplies position snapshot and provisional size; C3 owns risk sizing.
    position = context.get('position')
    if position not in ('flat', 'long', 'short'):
        return {'state': 'unavailable', 'checklist': checks}
    if position != 'flat' or side is None:
        return {'state': 'no_signal', 'checklist': checks}
    size = context.get('size')
    if isinstance(size, bool) or not isinstance(size, (int, float)) or not math.isfinite(size) or size <= 0:
        return {'state': 'unavailable', 'checklist': checks}
    entry = candles[-1].close
    direction = 1 if side == 'long' else -1
    return {'state': 'ready', 'checklist': checks, 'side': side, 'entry': entry,
            'SL': entry - direction * distance, 'TP': entry + direction * distance * 2 if target else None,
            'size': size}


def check(context, name, passed, observed, expected):
    return {'id': name, 'passed': passed, 'observed': observed, 'expected': expected,
            'reason': 'matched' if passed else 'not matched', 'as_of': context['as_of']}
