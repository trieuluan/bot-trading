import assert from 'node:assert/strict';
import test from 'node:test';
import {
  computeAtrBand,
  computeBbSqueezeSpans,
  computeConfluenceZone,
  computeFibZone,
  computeKeyPivotLevels,
  computeSwingPivots,
} from '../src/lib/chart-overlays.ts';

function makeSampleCandles(count = 70) {
  const candles = [];
  const start = 1700000000;
  let price = 1.084;
  for (let i = 0; i < count; i += 1) {
    const wave = Math.sin(i / 5) * 0.0025 + (i > 45 ? 0.0012 : 0);
    const open = price;
    const close = 1.084 + wave;
    const high = Math.max(open, close) + (i === 20 ? 0.003 : 0.0008);
    const low = Math.min(open, close) - (i === 35 ? 0.003 : 0.0008);
    candles.push({
      time: start + i * 14400,
      open,
      high,
      low,
      close,
      volume: 100 + i,
    });
    price = close;
  }
  return candles;
}

test('computeSwingPivots detects confirmed swing highs and lows', () => {
  const candles = makeSampleCandles(70);
  const pivots = computeSwingPivots(candles, 3, 3, 10);
  assert.ok(pivots.length > 0, 'Expected at least one swing pivot');
  assert.ok(
    pivots.some((p) => p.type === 'high') && pivots.some((p) => p.type === 'low'),
    'Expected both swing high and swing low pivots',
  );
});

test('computeFibZone computes 0.50 and 0.618 inside swing range', () => {
  const candles = makeSampleCandles(70);
  const fib = computeFibZone(candles, 'long');
  assert.ok(fib !== null);
  assert.ok(fib.fib50 > fib.fib618, 'For long pullback, 0.50 should be above 0.618');
  assert.ok(fib.fib50 < fib.swingHigh && fib.fib618 > fib.swingLow);
});

test('computeAtrBand produces upper > lower around EMA', () => {
  const candles = makeSampleCandles(70);
  const band = computeAtrBand(candles, 14, 20, 1.5);
  assert.ok(band.length > 30);
  for (const pt of band) {
    assert.ok(pt.upper > pt.lower, 'ATR upper band must exceed lower band');
  }
});

test('computeBbSqueezeSpans detects low-bandwidth squeeze spans', () => {
  const candles = makeSampleCandles(70);
  // Inject a tight compression region
  for (let i = 25; i < 36; i += 1) {
    candles[i].open = 1.085;
    candles[i].close = 1.08505;
    candles[i].high = 1.0852;
    candles[i].low = 1.0849;
  }
  const spans = computeBbSqueezeSpans(candles, 20, 2.0);
  assert.ok(spans.length > 0, 'Expected at least one BB squeeze span');
});

test('computeKeyPivotLevels and computeConfluenceZone return valid overlays', () => {
  const candles = makeSampleCandles(70);
  const keys = computeKeyPivotLevels(candles, 1.0912, 5);
  assert.ok(keys.some((k) => k.kind === 'obstacle' && k.price === 1.0912));

  const fib = computeFibZone(candles, 'long');
  const ema50 = candles.map((c) => ({ time: c.time, value: 1.0845 }));
  const conf = computeConfluenceZone(candles, fib, ema50);
  assert.ok(conf !== null && conf.topPrice >= conf.bottomPrice);
});
