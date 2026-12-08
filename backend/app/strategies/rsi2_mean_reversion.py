"""RSI(2) mean reversion on closed D1 candles. exploratory / paper_only.

Hypothesis: a short-term overshoot inside a long-term trend (RSI(2) extreme,
close on the trend side of SMA200) reverts within days. Exit: close crosses SMA5
(`exit_signal`) or `bars_held` >= max_hold. SL = stop_atr * ATR; no TP.
"""
from ._common import atr, check, decision, parameters

id = 'rsi2_mean_reversion'
version = '1.0.0'
requires = ()
config_schema = {'version': 1, 'strategy': id, 'rsi_period': 2, 'rsi_low': 10, 'trend_sma': 200,
                 'exit_sma': 5, 'max_hold': 5, 'atr_period': 14, 'stop_atr': 2.0}
_WARM = 50  # Wilder seed window: result depends on the last rsi_period+_WARM closes only.

def _sma(candles, n):
    return sum(c.close for c in candles[-n:]) / n

def _rsi(candles, n):
    closes = [c.close for c in candles[-(n + _WARM):]]
    gain = loss = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gain, loss = gain + max(d, 0) / n, loss + max(-d, 0) / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        gain = (gain * (n - 1) + max(d, 0)) / n
        loss = (loss * (n - 1) + max(-d, 0)) / n
    return 100.0 if loss == 0 and gain > 0 else 50.0 if loss == 0 else 100 - 100 / (1 + gain / loss)

def evaluate(candles, context):
    p = parameters(context, {k: v for k, v in config_schema.items() if k not in ('version', 'strategy')})
    if context['interval'] != 86400 or p['rsi_low'] >= 50:
        return {'state': 'invalid'}
    if len(candles) < max(p['trend_sma'], p['exit_sma'], p['atr_period'] + 1, p['rsi_period'] + _WARM + 1):
        return {'state': 'unavailable'}
    rsi, trend, fast, close = _rsi(candles, p['rsi_period']), _sma(candles, p['trend_sma']), _sma(candles, p['exit_sma']), candles[-1].close
    long = rsi < p['rsi_low'] and close > trend
    short = rsi > 100 - p['rsi_low'] and close < trend
    side = 'long' if long else 'short' if short else None
    position, held = context.get('position'), context.get('bars_held')
    exit_signal = ((position == 'long' and close > fast) or (position == 'short' and close < fast) or
                   (position in ('long', 'short') and isinstance(held, int) and held >= p['max_hold']))
    checks = [check(context, 'oversold_in_trend', side is not None, {'rsi': rsi, 'close': close, 'trend_sma': trend}, 'rsi extreme on trend side of SMA'),
              check(context, 'sma_exit', exit_signal, {'close': close, 'exit_sma': fast, 'bars_held': held}, 'close crossed exit SMA or max_hold')]
    result = decision(candles, context, side, atr(candles, p['atr_period']) * p['stop_atr'], False, checks)
    result['exit_signal'] = exit_signal
    return result
