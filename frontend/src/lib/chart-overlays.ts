import type { Candle } from '../types/trading';

export interface SwingPivotPoint {
  time: number;
  price: number;
  type: 'high' | 'low';
}

export interface FibZoneData {
  startTime: number;
  fib50: number;
  fib618: number;
  swingHigh: number;
  swingLow: number;
}

export interface AtrBandPoint {
  time: number;
  upper: number;
  lower: number;
}

export interface BbSqueezeSpan {
  startTime: number;
  endTime: number;
  minBandwidth: number;
  barCount: number;
}

export interface KeyPivotLevel {
  price: number;
  label: string;
  kind: 'resistance' | 'support' | 'obstacle';
}

export interface ConfluenceZoneData {
  startTime: number;
  endTime: number;
  topPrice: number;
  bottomPrice: number;
  label: string;
}

/**
 * Confirmed swing pivots matching backend `execution_policy.confirmed_pivots(left=3, right=3)`.
 */
export function computeSwingPivots(
  candles: Candle[],
  left = 3,
  right = 3,
  maxMarkers = 10,
): SwingPivotPoint[] {
  if (candles.length < left + right + 1) return [];
  const pivots: SwingPivotPoint[] = [];
  for (let i = left; i < candles.length - right; i += 1) {
    const hi = candles[i].high;
    const lo = candles[i].low;
    let isHigh = true;
    let isLow = true;
    for (let j = i - left; j <= i + right; j += 1) {
      if (j === i) continue;
      if (candles[j].high >= hi) isHigh = false;
      if (candles[j].low <= lo) isLow = false;
      if (!isHigh && !isLow) break;
    }
    if (isHigh) {
      pivots.push({ time: candles[i].time, price: hi, type: 'high' });
    }
    if (isLow) {
      pivots.push({ time: candles[i].time, price: lo, type: 'low' });
    }
  }
  return pivots.slice(-maxMarkers);
}

/**
 * Unbroken key levels from recent confirmed pivots (up to 1 resistance + 1 support).
 */
export function computeKeyPivotLevels(
  candles: Candle[],
  nearestObstacle: number | null | undefined,
  decimals: number,
): KeyPivotLevel[] {
  const levels: KeyPivotLevel[] = [];
  if (typeof nearestObstacle === 'number' && Number.isFinite(nearestObstacle)) {
    levels.push({
      price: nearestObstacle,
      label: `Obstacle · ${nearestObstacle.toFixed(decimals)}`,
      kind: 'obstacle',
    });
  }
  if (candles.length < 15) return levels;

  const lastClose = candles[candles.length - 1].close;
  const pivots = computeSwingPivots(candles.slice(-120), 3, 3, 24);
  const res = pivots
    .filter((p) => p.type === 'high' && p.price > lastClose)
    .sort((a, b) => a.price - b.price)[0];
  const sup = pivots
    .filter((p) => p.type === 'low' && p.price < lastClose)
    .sort((a, b) => b.price - a.price)[0];

  if (
    res &&
    (nearestObstacle == null || Math.abs(res.price - nearestObstacle) / Math.max(1e-9, res.price) > 0.0008)
  ) {
    levels.push({
      price: res.price,
      label: `Key Resistance · ${res.price.toFixed(decimals)}`,
      kind: 'resistance',
    });
  }
  if (
    sup &&
    (nearestObstacle == null || Math.abs(sup.price - nearestObstacle) / Math.max(1e-9, sup.price) > 0.0008)
  ) {
    levels.push({
      price: sup.price,
      label: `Key Support · ${sup.price.toFixed(decimals)}`,
      kind: 'support',
    });
  }
  return levels;
}

/**
 * Fib 0.50–0.618 retracement zone over recent 60-bar swing (matching `brain.compute_confluence_quality`).
 */
export function computeFibZone(
  candles: Candle[],
  side: 'long' | 'short' | null,
): FibZoneData | null {
  if (candles.length < 15) return null;
  const win = candles.slice(-Math.min(candles.length, 60));
  let swHigh = -Infinity;
  let swLow = Infinity;
  let highIdx = 0;
  let lowIdx = 0;
  for (let i = 0; i < win.length; i += 1) {
    if (win[i].high > swHigh) {
      swHigh = win[i].high;
      highIdx = i;
    }
    if (win[i].low < swLow) {
      swLow = win[i].low;
      lowIdx = i;
    }
  }
  const range = swHigh - swLow;
  if (!Number.isFinite(range) || range <= 0) return null;

  const inferredSide = side ?? (lowIdx <= highIdx ? 'long' : 'short');
  const fib50 = inferredSide === 'short' ? swLow + 0.5 * range : swHigh - 0.5 * range;
  const fib618 = inferredSide === 'short' ? swLow + 0.618 * range : swHigh - 0.618 * range;
  const startIdx = Math.min(highIdx, lowIdx);

  return {
    startTime: win[startIdx].time,
    fib50,
    fib618,
    swingHigh: swHigh,
    swingLow: swLow,
  };
}

/**
 * ATR(14) ± mult band around EMA(20).
 */
export function computeAtrBand(
  candles: Candle[],
  atrPeriod = 14,
  emaPeriod = 20,
  mult = 1.5,
): AtrBandPoint[] {
  if (candles.length < atrPeriod + 2) return [];
  const kEma = 2 / (emaPeriod + 1);
  let emaVal = candles[0].close;
  let atrVal = candles[0].high - candles[0].low;
  const result: AtrBandPoint[] = [];

  for (let i = 0; i < candles.length; i += 1) {
    const c = candles[i];
    emaVal = c.close * kEma + emaVal * (1 - kEma);
    const prevClose = i > 0 ? candles[i - 1].close : c.open;
    const tr = Math.max(
      c.high - c.low,
      Math.abs(c.high - prevClose),
      Math.abs(c.low - prevClose),
    );
    if (i < atrPeriod) {
      atrVal = (atrVal * i + tr) / (i + 1);
    } else {
      atrVal = (atrVal * (atrPeriod - 1) + tr) / atrPeriod;
    }
    if (i >= atrPeriod - 1) {
      result.push({
        time: c.time,
        upper: emaVal + mult * atrVal,
        lower: emaVal - mult * atrVal,
      });
    }
  }
  return result;
}

/**
 * Bollinger Bandwidth squeeze spans matching `brain.bollinger_bandwidth(period=20, mult=2.0)`.
 * Highlights spans where bandwidth is in the lowest 25% of recent values.
 */
export function computeBbSqueezeSpans(
  candles: Candle[],
  period = 20,
  mult = 2.0,
): BbSqueezeSpan[] {
  if (candles.length < period + 5) return [];
  const bws: { time: number; bw: number }[] = [];
  for (let i = period - 1; i < candles.length; i += 1) {
    let sum = 0;
    for (let j = i - period + 1; j <= i; j += 1) {
      sum += candles[j].close;
    }
    const mean = sum / period;
    if (mean <= 0) continue;
    let varSum = 0;
    for (let j = i - period + 1; j <= i; j += 1) {
      const diff = candles[j].close - mean;
      varSum += diff * diff;
    }
    const std = Math.sqrt(varSum / period);
    const bw = (2 * mult * std) / mean;
    bws.push({ time: candles[i].time, bw });
  }
  if (bws.length < 8) return [];

  const recent = bws.slice(-120);
  const sorted = [...recent].map((b) => b.bw).sort((a, b) => a - b);
  const threshold = sorted[Math.max(0, Math.floor(sorted.length * 0.22))];

  const spans: BbSqueezeSpan[] = [];
  let cur: BbSqueezeSpan | null = null;
  for (const pt of recent) {
    if (pt.bw <= threshold) {
      if (!cur) {
        cur = { startTime: pt.time, endTime: pt.time, minBandwidth: pt.bw, barCount: 1 };
      } else {
        cur.endTime = pt.time;
        cur.minBandwidth = Math.min(cur.minBandwidth, pt.bw);
        cur.barCount += 1;
      }
    } else if (cur) {
      if (cur.barCount >= 3) spans.push(cur);
      cur = null;
    }
  }
  if (cur && cur.barCount >= 3) spans.push(cur);
  return spans.slice(-3);
}

/**
 * Confluence zone where Fib 0.50–0.618, EMA50, and/or key structure overlap.
 */
export function computeConfluenceZone(
  candles: Candle[],
  fib: FibZoneData | null,
  ema50: { time: number; value: number }[],
): ConfluenceZoneData | null {
  if (!fib || candles.length < 15 || ema50.length === 0) return null;
  const fibTop = Math.max(fib.fib50, fib.fib618);
  const fibBot = Math.min(fib.fib50, fib.fib618);
  const pad = Math.max(1e-6, (fibTop - fibBot) * 0.15);

  const startSearchIdx = Math.max(0, ema50.length - 45);
  let firstOverlapIdx = -1;
  let lastOverlapIdx = -1;
  for (let i = startSearchIdx; i < ema50.length; i += 1) {
    const v = ema50[i].value;
    if (v >= fibBot - pad && v <= fibTop + pad) {
      if (firstOverlapIdx === -1) firstOverlapIdx = i;
      lastOverlapIdx = i;
    }
  }

  if (firstOverlapIdx === -1) {
    const tailStart = Math.max(0, candles.length - 10);
    return {
      startTime: candles[tailStart].time,
      endTime: candles[candles.length - 1].time,
      topPrice: fibTop,
      bottomPrice: fibBot,
      label: '✦ Confluence (Fib + Structure)',
    };
  }

  const endIdx = Math.min(ema50.length - 1, Math.max(lastOverlapIdx, firstOverlapIdx + 4));
  return {
    startTime: ema50[firstOverlapIdx].time,
    endTime: ema50[endIdx].time,
    topPrice: fibTop,
    bottomPrice: fibBot,
    label: '✦ Confluence (Fib + EMA50 + Structure)',
  };
}
