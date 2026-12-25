import test from 'node:test';
import assert from 'node:assert/strict';
import { fetchWorkspaceCandles, subscribeLiveChartStream } from '../src/lib/c7-api.ts';
import { coverageKey, coverageSource } from '../src/lib/coverage-source.ts';
import { updateForexMode } from '../src/lib/forex-mode.ts';

const pair = { market: 'forex', symbol: 'EURUSD', display: 'EURUSD' };
const bar = (close) => ({ time: 900, open: close, high: close, low: close, close });

test('mode polling retains the source on failure and ignores cancelled symbols', () => {
  const unknown = { mode: null, failed: false };
  assert.deepEqual(updateForexMode(unknown, null, false), { mode: null, failed: true });
  let source = updateForexMode(unknown, 'demo', false);
  source = updateForexMode(source, null, false);
  assert.deepEqual(source, { mode: 'demo', failed: true });
  source = updateForexMode(source, 'real', false);
  assert.deepEqual(source, { mode: 'real', failed: false });
  assert.equal(updateForexMode(source, 'demo', true), source);
  source = updateForexMode(source, 'demo', false);
  assert.deepEqual(source, { mode: 'demo', failed: false });
  assert.equal(updateForexMode(source, 'real', true), source);
});

test('Forex candle requests reject late responses in both directions, including history', async () => {
  const original = globalThis.fetch;
  try {
    for (const [oldMode, newMode] of [['demo', 'real'], ['real', 'demo']]) {
      for (const before of [undefined, 1800]) {
        let resolve;
        globalThis.fetch = () => new Promise((done) => { resolve = done; });
        const old = fetchWorkspaceCandles(pair, 'M15', 360, before, newMode);
        resolve({ ok: true, json: async () => ({ account_mode: oldMode, candles: [bar(1)] }) });
        await assert.rejects(old, /nguồn|Nguồn/);
        globalThis.fetch = async () => ({ ok: true, json: async () => ({ account_mode: newMode, candles: [bar(2)] }) });
        assert.deepEqual((await fetchWorkspaceCandles(pair, 'M15', 360, before, newMode)).candles, [bar(2)]);
      }
    }
  } finally { globalThis.fetch = original; }
});

test('Forex SSE ignores forming bars from the other account mode', () => {
  const original = globalThis.EventSource;
  let stream;
  globalThis.EventSource = class { constructor() { stream = this; } close() {} };
  try {
    for (const [oldMode, newMode] of [['demo', 'real'], ['real', 'demo']]) {
      const ticks = [];
      const close = subscribeLiveChartStream(pair, 'M15', (tick) => ticks.push(tick), newMode);
      const event = (mode, value) => ({ data: JSON.stringify({ account_mode: mode, status: 'live',
        candles: { '15m': [{ time: 900, bid: bar(value) }] } }) });
      stream.onmessage(event(oldMode, 1));
      assert.equal(ticks.length, 1);
      stream.onmessage(event(newMode, 2));
      assert.equal(ticks.at(-1).formingCandles.M15.close, 2);
      close();
    }
  } finally { globalThis.EventSource = original; }
});

test('gap keys and labels distinguish Forex workspaces', () => {
  const demo = coverageKey('exness_forex', 'EURUSD');
  const live = coverageKey('exness_forex_live', 'EURUSD');
  const gaps = new Map([[demo, 3], [live, 8]]);
  assert.notEqual(demo, live);
  assert.equal(gaps.get(demo), 3);
  assert.equal(gaps.get(live), 8);
  assert.equal(coverageSource('exness_forex', 'exness'), 'Exness Demo');
  assert.equal(coverageSource('exness_forex_live', 'exness'), 'Exness Live');
});
