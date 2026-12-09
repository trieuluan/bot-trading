import assert from 'node:assert/strict';
import test from 'node:test';
import {
  DEFAULT_CAPS,
  aboveDefault,
  belowOpenExposure,
  diff,
  fromForm,
  parseNum,
  toForm,
  validateCaps,
} from '../src/lib/risk-caps.ts';

test('default round-trips through the form (percent strings)', () => {
  const f = toForm(DEFAULT_CAPS);
  assert.equal(f.risk_per_trade, '0.5');
  assert.equal(f.risk_total, '4');
  assert.deepEqual(fromForm(f), DEFAULT_CAPS);
});

test('parseNum accepts comma, rejects junk and empty', () => {
  assert.equal(parseNum('0,5'), 0.5);
  assert.equal(parseNum(''), null);
  assert.equal(parseNum('abc'), null);
  assert.equal(parseNum('Infinity'), null);
});

test('defaults valid, no above_default', () => {
  assert.deepEqual(validateCaps(DEFAULT_CAPS), {});
  assert.deepEqual(aboveDefault(DEFAULT_CAPS), []);
});

test('absurd values flagged', () => {
  const bad = (o) => Object.keys(validateCaps({ ...DEFAULT_CAPS, ...o }));
  assert.ok(bad({ risk_per_trade: 0 }).includes('risk_per_trade'));
  assert.ok(bad({ risk_total: 1.5 }).includes('risk_total'));
  assert.ok(bad({ risk_per_trade: 0.05 }).includes('risk_per_trade')); // > total 4%
  assert.ok(bad({ risk_per_pair: 0.001 }).includes('risk_per_pair')); // < per trade
  assert.ok(bad({ risk_per_pair: 0.05 }).includes('risk_per_pair')); // > total
  assert.ok(bad({ beta_max: 0 }).includes('beta_max'));
  assert.ok(bad({ beta_max: 1.5 }).includes('beta_max'));
  assert.ok(bad({ gross_max: 0 }).includes('gross_max'));
  assert.ok(bad({ gross_max: NaN }).includes('gross_max'));
  assert.ok(bad({ daily_loss: 1.01 }).includes('daily_loss'));
  assert.ok(validateCaps(null).risk_per_trade);
});

test('above default is allowed but flagged; daily_loss lower is not flagged', () => {
  const up = { ...DEFAULT_CAPS, risk_total: 0.06, gross_max: 3, beta_max: 5, daily_loss: 0.1 };
  assert.deepEqual(validateCaps(up), {});
  assert.deepEqual(aboveDefault(up), ['risk_total', 'beta_max', 'gross_max', 'daily_loss']);
  assert.deepEqual(aboveDefault({ ...DEFAULT_CAPS, daily_loss: 0.02, risk_per_trade: 0.001 }), []);
});

test('diff lists only changed fields with units', () => {
  const next = { ...DEFAULT_CAPS, risk_total: 0.06, daily_loss_mode: 'halt' };
  assert.deepEqual(diff(DEFAULT_CAPS, next), [
    { key: 'risk_total', from: '4%', to: '6%' },
    { key: 'daily_loss_mode', from: 'would_halt', to: 'halt' },
  ]);
});

test('belowOpenExposure', () => {
  assert.equal(belowOpenExposure({ ...DEFAULT_CAPS, risk_total: 0.01 }, 0.02), true);
  assert.equal(belowOpenExposure(DEFAULT_CAPS, 0.02), false);
  assert.equal(belowOpenExposure(DEFAULT_CAPS, null), false);
});
