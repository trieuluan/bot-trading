import assert from 'node:assert/strict';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';

test('pipeline follows each execution plan', async () => {
  const root = fileURLToPath(new URL('../', import.meta.url));
  const server = await createServer({ root, optimizeDeps: { noDiscovery: true, include: [] }, server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
  try {
    const { buildPipelineStepsVi } = await server.ssrLoadModule('/src/lib/brain-explain.ts');
    const overview = { pair: { env: 'paper', envLabel: 'PAPER' }, orderRiskPct: 0.5, riskCapPct: 4 };
    const evaluation = { timeframe: 'H4', state: 'ready', checklist: [], traces: [], size: null };
    const render = (strategyId, execution, executionPolicy) => buildPipelineStepsVi(overview, { ...evaluation, strategyId, execution, executionPolicy }, '');
    const donchian = render('donchian_ts_momentum', { position_status: 'open', partial_enabled: false, trail_enabled: true, trail_activate_r: 2, trail_swing_only: true, entry_timeframe: 900, max_wait_bars: 6 }, { room_to_run_min_r: null });
    assert.match(donchian[4].tooltip.description, /Không chốt từng phần.*\+2R.*Swing H4/);
    assert.doesNotMatch(donchian[4].tooltip.benchmark, /TP1|50%/);
    const ema = render('ema_pullback', { position_status: 'open', partial_enabled: true, partial_fraction: 0.5, tp1: 85, signal_entry: 100, risk_dist: 10, trail_enabled: true, trail_activate_r: 1.5, trail_swing_only: true, be_activate_r: 1 }, { room_to_run_min_r: 1.2, entry_timeframe: 900, max_wait_bars: 6 });
    assert.match(ema[4].tooltip.benchmark, /\+1\.50R \(50%\)/);
    assert.match(ema[4].tooltip.description, /\+0\.05R từ \+1R/);
    const rsi = render('rsi2_mean_reversion', { position_status: 'open', partial_enabled: false, trail_enabled: true, trail_activate_r: 1.2, trail_swing_only: false }, { room_to_run_min_r: 1, entry_timeframe: 3600, max_wait_bars: 4 });
    assert.match(rsi[3].tooltip.description, /4 nến H1/);
    assert.match(rsi[4].tooltip.description, /\+1\.2R không theo swing/);
    assert.match(rsi[2].tooltip.benchmark, />= 1R/);
    const bb = render('bb_squeeze_breakout', null, { room_to_run_min_r: 1.2, entry_timeframe: 900, max_wait_bars: 4 });
    assert.match(bb[3].tooltip.description, /4 nến M15/);
    assert.match(bb[4].tooltip.description, /^Chưa có vị thế đang mở/);
  } finally {
    await server.close();
  }
});
