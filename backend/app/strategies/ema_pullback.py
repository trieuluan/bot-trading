"""EMA trend pullback on closed H4 candles."""
from ._common import atr, check, decision, ema, parameters

id = 'ema_pullback'
version = '1.0.0'
requires = ()
config_schema = {'version': 1, 'strategy': id, 'fast': 50, 'slow': 200, 'atr_period': 14, 'stop_atr': 2.0}


def evaluate(candles, context):
    p = parameters(context, {k: v for k, v in config_schema.items() if k not in ('version', 'strategy')})
    if context['interval'] != 14400 or p['fast'] >= p['slow']:
        return {'state': 'invalid'}
    if len(candles) < max(p['slow'] + 1, p['atr_period'] + 1):
        return {'state': 'unavailable'}
    previous = candles[:-1]
    fast_prev, slow_prev = ema(previous, p['fast']), ema(previous, p['slow'])
    fast, slow = ema(candles, p['fast']), ema(candles, p['slow'])
    long = fast_prev > slow_prev and fast > slow and previous[-1].low <= fast_prev and candles[-1].close > fast
    short = fast_prev < slow_prev and fast < slow and previous[-1].high >= fast_prev and candles[-1].close < fast
    side = 'long' if long else 'short' if short else None
    checks = [check(context, 'pullback', side is not None, {'fast': fast, 'slow': slow, 'fast_previous': fast_prev, 'slow_previous': slow_prev}, 'trend existed before pullback')]
    return decision(candles, context, side, atr(candles, p['atr_period']) * p['stop_atr'], True, checks)
