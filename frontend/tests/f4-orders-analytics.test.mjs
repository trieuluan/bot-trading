import test from 'node:test';
import assert from 'node:assert/strict';

import {
  DEMO_ANALYTICS_SUMMARY,
  DEMO_UNIFIED_ORDERS,
  ILLUSTRATIVE_VALIDATION_REPORT,
  filterUnifiedOrders,
  formatExpectancyR,
  formatFeeDrag,
  getDemoReplayCandles,
  isLowSampleAccount,
  sampleWarning,
  isReadOnlyLiveOrder,
  summarizeFilteredOrders,
} from '../src/lib/f4-data.ts';

test('filterUnifiedOrders filters by market, environment, status, and search query', () => {
  const liveOnly = filterUnifiedOrders(DEMO_UNIFIED_ORDERS, {
    market: 'all',
    environment: 'live',
    status: 'all',
    query: '',
  });
  assert.equal(liveOnly.length, 1);
  assert.equal(isReadOnlyLiveOrder(liveOnly[0]), true);
  assert.equal(liveOnly[0].symbol, 'GBPUSD');

  const pendingPaper = filterUnifiedOrders(DEMO_UNIFIED_ORDERS, {
    market: 'futures',
    environment: 'paper',
    status: 'pending',
    query: 'near',
  });
  assert.equal(pendingPaper.length, 1);
  assert.equal(pendingPaper[0].ticket, '#134');
});

test('summarizeFilteredOrders keeps null when no net_pnl or fee values are known', () => {
  const unknownOnly = [
    {
      ...DEMO_UNIFIED_ORDERS[0],
      net_pnl: null,
      fee: null,
      funding: null,
    },
  ];
  const summary = summarizeFilteredOrders(unknownOnly);
  assert.equal(summary.totalNet, null);
  assert.equal(summary.totalFee, null);
  assert.equal(summary.knownNetCount, 0);
  assert.equal(summary.knownFeeCount, 0);
});

test('isLowSampleAccount flags accounts below threshold 100', () => {
  for (const acc of DEMO_ANALYTICS_SUMMARY.accounts) {
    assert.equal(isLowSampleAccount(acc, 100), true);
  }
  assert.equal(
    isLowSampleAccount(
      { low_sample: false, independent_sample_count: 105, closed_trades: 120 },
      100,
    ),
    false,
  );
});

test('sample warning distinguishes unknown independence from a measured low count', () => {
  assert.match(
    sampleWarning({ closed_trades: 332, independent_sample_count: null }, 100),
    /332 lệnh đóng · Chưa xác minh/,
  );
  assert.doesNotMatch(
    sampleWarning({ closed_trades: 332, independent_sample_count: null }, 100),
    /< 100/,
  );
  assert.match(sampleWarning({ closed_trades: 24, independent_sample_count: null }, 100), /24 lệnh đóng < 100/);
  assert.match(
    sampleWarning({ closed_trades: 24, independent_sample_count: 24 }, 100),
    /24 sự kiện độc lập < 100/,
  );
});

test('formatExpectancyR and formatFeeDrag handle unavailable and partial samples', () => {
  assert.equal(formatExpectancyR(null), 'unavailable');
  assert.equal(formatExpectancyR(0.24), '+0.24R');
  assert.equal(formatFeeDrag(null, 0, 10), 'unavailable');
  assert.equal(formatFeeDrag(12.5, 5, 10), '$12.50 (5/10 lệnh)');
});

test('getDemoReplayCandles returns 36 valid OHLC candles', () => {
  const candles = getDemoReplayCandles(DEMO_UNIFIED_ORDERS[0]);
  assert.equal(candles.length, 36);
  for (const c of candles) {
    assert.ok(c.high >= c.low);
    assert.ok(Number.isFinite(c.open) && Number.isFinite(c.close));
  }
});

test('ILLUSTRATIVE_VALIDATION_REPORT has illustrative flag, 5 folds, stress 2x/3x, and unavailable swap', () => {
  assert.equal(ILLUSTRATIVE_VALIDATION_REPORT.isIllustrative, true);
  assert.equal(ILLUSTRATIVE_VALIDATION_REPORT.folds.length, 5);
  const stressLevels = ILLUSTRATIVE_VALIDATION_REPORT.stressTests.map((s) => s.level);
  assert.ok(stressLevels.some((l) => l.includes('2x')));
  assert.ok(stressLevels.some((l) => l.includes('3x')));
  const unavail = ILLUSTRATIVE_VALIDATION_REPORT.stressTests.find(
    (s) => s.status === 'unavailable',
  );
  assert.ok(unavail);
  assert.equal(unavail.returnPct, null);
});
