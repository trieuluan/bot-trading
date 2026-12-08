"""Donchian breakout and close-based channel exit."""
from ._common import atr, check, decision, parameters

id = 'donchian_ts_momentum'
version = '1.0.0'
requires = ()
config_schema = {'version': 1, 'strategy': id, 'entry_window': 20, 'exit_window': 10, 'atr_period': 14, 'stop_atr': 2.0}


def evaluate(candles, context):
    p = parameters(context, {k: v for k, v in config_schema.items() if k not in ('version', 'strategy')})
    if context['interval'] not in (14400, 86400):
        return {'state': 'invalid'}
    if len(candles) < max(p['entry_window'] + 1, p['exit_window'] + 1, p['atr_period'] + 1):
        return {'state': 'unavailable'}
    prior = candles[:-1]
    upper = max(c.high for c in prior[-p['entry_window']:])
    lower = min(c.low for c in prior[-p['entry_window']:])
    exit_upper = max(c.high for c in prior[-p['exit_window']:])
    exit_lower = min(c.low for c in prior[-p['exit_window']:])
    close = candles[-1].close
    side = 'long' if close > upper else 'short' if close < lower else None
    position = context.get('position')
    exit_signal = (position == 'long' and close < exit_lower) or (position == 'short' and close > exit_upper)
    checks = [check(context, 'breakout', side is not None, {'close': close, 'upper': upper, 'lower': lower}, 'close outside previous channel'),
              check(context, 'channel_exit', exit_signal, {'close': close, 'upper': exit_upper, 'lower': exit_lower}, 'close beyond opposite channel')]
    result = decision(candles, context, side, atr(candles, p['atr_period']) * p['stop_atr'], False, checks)
    result['exit_signal'] = exit_signal
    return result
