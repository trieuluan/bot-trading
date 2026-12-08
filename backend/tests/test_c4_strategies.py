import pytest

from app import strategies
from app.market import Candle

INTERVAL = 14400


def make(closes, spread=0.5):
    return [Candle(i * INTERVAL, x, x + spread, x - spread, x, 1) for i, x in enumerate(closes)]


def run(name, candles, **extra):
    return strategies.evaluate(candles, {'as_of': len(candles) * INTERVAL, 'interval': INTERVAL,
        'config': {'version': 1, 'strategy': name}, 'position': 'flat', 'size': 1, **extra})


@pytest.mark.parametrize('name', ['donchian_ts_momentum', 'ema_pullback', 'bb_squeeze_breakout'])
def test_warmup(name):
    assert run(name, make([100] * 10))['state'] == 'unavailable'


@pytest.mark.parametrize('direction', [1, -1])
def test_donchian(direction):
    candles = make([100] * 20 + [100 + 3 * direction])
    result = run('donchian_ts_momentum', candles)
    assert result['state'] == 'ready' and result['side'] == ('long' if direction == 1 else 'short')
    assert result['TP'] is None and (result['entry'] - result['SL']) * direction > 0
    assert run('donchian_ts_momentum', candles, position='long')['state'] == 'no_signal'
    exit_result = run('donchian_ts_momentum', make([100] * 20 + [100 - 3 * direction]), position='long' if direction == 1 else 'short')
    assert exit_result['exit_signal']


@pytest.mark.parametrize('direction', [1, -1])
def test_bollinger(direction):
    candles = make([100] * 120 + [100 + 3 * direction])
    result = run('bb_squeeze_breakout', candles)
    assert result['state'] == 'ready' and result['side'] == ('long' if direction == 1 else 'short')
    assert result['checklist'][1]['observed']['upper'] == 100
    assert result['TP'] == pytest.approx(result['entry'] + 2 * (result['entry'] - result['SL']))
    assert run('bb_squeeze_breakout', candles, position='short')['state'] == 'no_signal'


@pytest.mark.parametrize('direction', [1, -1])
def test_ema(direction):
    candles = make([100 + direction * i * 0.1 for i in range(201)] + [120 + direction * 2 if direction == 1 else 78], spread=5)
    result = run('ema_pullback', candles)
    assert result['state'] == 'ready' and result['side'] == ('long' if direction == 1 else 'short')
    assert result['TP'] == pytest.approx(result['entry'] + 2 * (result['entry'] - result['SL']))
    assert run('ema_pullback', candles, position='long')['state'] == 'no_signal'


def test_ema_crossover_not_pullback():
    candles = make([100] * 200 + [101], spread=2)
    assert run('ema_pullback', candles)['state'] == 'no_signal'


def test_missing_position_and_interval():
    candles = make([100] * 20 + [103])
    assert run('donchian_ts_momentum', candles, position=None)['state'] == 'unavailable'
    assert run('ema_pullback', candles, interval=86400)['state'] == 'invalid'
