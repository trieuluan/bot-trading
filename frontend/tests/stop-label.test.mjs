import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { stopLabelSuffix } from '../src/lib/stop-label.ts';

const label = (stop, initial, trail, entry, dist, sign, risk, size = null, show = true) =>
  stopLabelSuffix(stop, initial, trail, entry, dist, sign, risk, size, 'USDT', show);

test('moved SHORT and LONG use position size for gross money', () => {
  assert.equal(label(2.415, 2.919, true, 2.716, 0.203, -1, 27.55, 119), ' +1.48R · +35.82 USDT');
  assert.equal(label(3.017, 2.513, false, 2.716, 0.203, 1, 27.55, 119), ' +1.48R · +35.82 USDT');
  assert.equal(label(2.8, 2.919, true, 2.716, 0.203, -1, 27.55, 119), ' -0.41R · -10.00 USDT');
});

test('unmoved stop keeps original risk amount', () => {
  assert.equal(label(2.919, 2.919, false, 2.716, 0.203, -1, 27.55, 119), ' -1R · -27.55 USDT');
});

test('missing size falls back to risk amount; invalid inputs omit amounts', () => {
  assert.equal(label(2.415, 2.919, true, 2.716, 0.203, -1, 27.55), ' +1.48R · +40.85 USDT');
  assert.equal(label(2.415, 2.919, true, 2.716, 0, -1, 27.55, 119), '');
  assert.equal(label(2.415, 2.919, true, 2.716, 0.203, -1, null), ' +1.48R');
  assert.equal(label(2.415, 2.919, true, 2.716, 0.203, -1, null, 119), ' +1.48R · +35.82 USDT');
  assert.equal(label(2.415, 2.919, true, 2.716, 0.203, -1, 27.55, 119, false), ' +1.48R');
});

test('chart SL price line uses the helper output', async () => {
  const source = await readFile(new URL('../src/components/chart/WorkspaceChartCanvas.tsx', import.meta.url), 'utf8');
  const slBlock = source.slice(source.indexOf('if (overlays.slTp && evaluation.stop !== null)'), source.indexOf('if (overlays.slTp && evaluation.execution?.tp1'));
  assert.match(slBlock, /\? stopLabelSuffix\(/);
  assert.match(slBlock, /title: `\$\{slBaseLabel\}\$\{slSuffix\}`/);
  assert.doesNotMatch(slBlock, /-1R/);
});
