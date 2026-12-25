import test from 'node:test';
import assert from 'node:assert/strict';
import { computeLiveOrderMetrics, matchesChartSource } from '../src/lib/forex-order-source.ts';

test('Forex tick and aggregate source matches selected account', () => {
  assert.equal(matchesChartSource('forex', 'demo', 'demo'), true);
  assert.equal(matchesChartSource('forex', 'live', 'demo'), false);
  assert.equal(matchesChartSource('forex', 'live', 'real'), true);
  assert.equal(matchesChartSource('forex', 'demo', 'real'), false);
  assert.equal(matchesChartSource('forex', 'demo', undefined), false);
  assert.equal(matchesChartSource('futures', 'paper', undefined), true);
});

test('other Forex account keeps broker price and PnL', () => {
  const pair = { market: 'forex', symbol: 'EURUSD' };
  const tick = { symbol: 'EURUSD', bid: 110, ask: 111, price: 110 };
  const order = { environment: 'live', side: 'long', entry: 100, current_price: 102,
    floating_pnl: 17, floating_r: 0.17, usd_per_price_unit: 10, risk_amount: 100 };
  const inactive = computeLiveOrderMetrics(order, pair, tick, 'demo');
  assert.equal(inactive.closePrice, 102);
  assert.equal(inactive.pnlMoney, 17);
  assert.equal(inactive.pnlR, 0.17);
  const active = computeLiveOrderMetrics(order, pair, tick, 'real');
  assert.equal(active.closePrice, 110);
  assert.equal(active.pnlMoney, 100);
  const demo = { ...order, environment: 'demo' };
  assert.equal(computeLiveOrderMetrics(demo, pair, tick, 'real').pnlMoney, 17);
  assert.equal(computeLiveOrderMetrics(demo, pair, tick, 'demo').pnlMoney, 100);
  assert.equal(computeLiveOrderMetrics({ ...order, environment: 'paper' },
    { ...pair, market: 'futures' }, tick).pnlMoney, 100);
});
