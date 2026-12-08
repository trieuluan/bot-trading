"""Bollinger squeeze breakout on closed H4 candles."""
from ._common import atr, bands, check, decision, parameters

id = 'bb_squeeze_breakout'
version = '1.0.0'
requires = ()
config_schema = {'version': 1, 'strategy': id, 'bb_period': 20, 'bb_std': 2.0, 'squeeze_lookback': 100, 'stop_atr': 2.0}


def evaluate(candles, context):
    p = parameters(context, {k: v for k, v in config_schema.items() if k not in ('version', 'strategy')})
    if context['interval'] != 14400:
        return {'state': 'invalid'}
    if len(candles) < max(p['bb_period'] + p['squeeze_lookback'] + 1, 15):
        return {'state': 'unavailable'}
    previous = candles[:-1]
    widths = []
    for end in range(len(previous) - p['squeeze_lookback'], len(previous) + 1):
        middle, upper, lower = bands(previous[:end], p['bb_period'], p['bb_std'])
        widths.append((upper - lower) / middle)
    _, upper, lower = bands(previous, p['bb_period'], p['bb_std'])
    squeeze = widths[-1] <= min(widths[:-1])
    close = candles[-1].close
    side = ('long' if close > upper else 'short' if close < lower else None) if squeeze else None
    checks = [check(context, 'squeeze', squeeze, widths[-1], min(widths[:-1])),
              check(context, 'breakout', side is not None, {'close': close, 'upper': upper, 'lower': lower}, 'close outside previous bands')]
    return decision(candles, context, side, atr(candles, 14) * p['stop_atr'], True, checks)
