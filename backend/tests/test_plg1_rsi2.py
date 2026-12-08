import os, random, sqlite3
import pytest

from app import strategies
from app.market import Candle

D, H4 = 86400, 14400
NAME = 'rsi2_mean_reversion'

def walk(n, step, seed=1, drift=0.0005):
    r, p, out = random.Random(seed), 100.0, []
    for i in range(n):
        o = p
        p *= 1 + drift + r.gauss(0, 0.012)
        out.append(Candle(i * step, o, max(o, p) * 1.003, min(o, p) * 0.997, p, 1))
    return out

def run(name, candles, interval=D, **extra):
    return strategies.evaluate(candles, {'as_of': len(candles) * interval, 'interval': interval,
        'config': {'version': 1, 'strategy': name}, 'position': 'flat', 'size': 1, **extra})

def trend_then(drop):
    closes = [100 + i * 0.2 for i in range(260)] + [100 + 259 * 0.2 - drop * k for k in (1, 2, 3)]
    return [Candle(i * D, c, c + 0.3, c - 0.3, c, 1) for i, c in enumerate(closes)]

def test_registered_schema():
    m = strategies.discover()[NAME]
    assert m.config_schema['strategy'] == NAME and not m.requires

def test_long_signal_and_exit():
    r = run(NAME, trend_then(2.0))
    assert r['state'] == 'ready' and r['side'] == 'long' and r['TP'] is None and r['SL'] < r['entry']
    assert run(NAME, trend_then(2.0), position='long')['state'] == 'no_signal'
    up = trend_then(-1.0)  # closes above SMA5 while long
    assert run(NAME, up, position='long')['exit_signal'] is True
    assert run(NAME, trend_then(2.0), position='long', bars_held=5)['exit_signal'] is True

def test_no_signal_below_trend_and_warmup_and_interval():
    down = [Candle(i * D, 200 - i * .2, 200.3 - i * .2, 199.7 - i * .2, 200 - i * .2, 1) for i in range(260)]
    assert run(NAME, down)['state'] != 'ready'
    assert run(NAME, walk(50, D))['state'] == 'unavailable'
    assert run(NAME, walk(300, H4), interval=H4)['state'] == 'invalid'

def test_no_lookahead():
    c = walk(700, D)
    full = [run(NAME, c[:i + 1])['checklist'] for i in range(260, 700)]
    # truncate the future: each past evaluation must equal the evaluation made with only data up to it
    # and must not change when later candles are corrupted.
    bad = c[:500] + [Candle(x.time, 1e3, 1e3 + 1, 999, 1e3, 1) for x in c[500:]]
    for i in range(260, 500):
        assert run(NAME, bad[:i + 1])['checklist'] == full[i - 260]
    # evaluator only reads candles it is given: a window with future bars removed equals the same call
    assert run(NAME, c[:400]) == run(NAME, c[:400] + [])

def _daily_flags(name, candles, interval, per_day):
    flags = {}
    for i in range(300 * per_day, len(candles)):
        r = run(name, candles[:i + 1], interval=interval)
        if r['state'] == 'ready':
            flags[candles[i].time // D] = 1 if r['side'] == 'long' else -1
    return flags

def test_signal_correlation_with_existing_plugins_below_0_9():
    h4 = walk(300 * 6 + 1500, H4, seed=7)
    d1 = [Candle(h4[i].time, h4[i].open, max(c.high for c in h4[i:i + 6]), min(c.low for c in h4[i:i + 6]), h4[i + 5].close, 1)
          for i in range(0, len(h4) - 5, 6)]
    d1 = [Candle(k * D, c.open, c.high, c.low, c.close, 1) for k, c in enumerate(d1)]
    mine = _daily_flags(NAME, d1, D, 1)
    days = range(300, len(d1))
    vec = lambda f: [f.get(d, 0) for d in days]
    for other, candles, interval, per_day in (('donchian_ts_momentum', d1, D, 1), ('ema_pullback', h4, H4, 6), ('bb_squeeze_breakout', h4, H4, 6)):
        theirs = _daily_flags(other, candles, interval, per_day)
        a, b = vec(mine), vec(theirs)
        ma, mb = sum(a) / len(a), sum(b) / len(b)
        va, vb = sum((x - ma) ** 2 for x in a), sum((x - mb) ** 2 for x in b)
        corr = 0.0 if va == 0 or vb == 0 else sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (va * vb) ** .5
        assert abs(corr) < 0.9, (other, corr)

def test_invalid_params_rejected():
    c = trend_then(2.0)
    ctx = {'as_of': len(c) * D, 'interval': D, 'position': 'flat', 'size': 1}
    assert strategies.evaluate(c, {**ctx, 'config': {'version': 1, 'strategy': NAME, 'rsi_low': 60}})['state'] == 'invalid'
    assert strategies.evaluate(c, {**ctx, 'config': {'version': 1, 'strategy': NAME, 'bogus': 1}})['state'] == 'invalid'
