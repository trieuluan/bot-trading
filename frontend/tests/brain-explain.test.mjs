import assert from 'node:assert/strict';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

test('pipeline follows each execution plan', async () => {
  const root = fileURLToPath(new URL('../', import.meta.url));
  const server = await createServer({
    root,
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false, ws: false },
    appType: 'custom',
  });
  try {
    const { buildPipelineStepsVi } = await server.ssrLoadModule('/src/lib/brain-explain.ts');
    const overview = {
      pair: { env: 'paper', envLabel: 'PAPER' },
      orderRiskPct: 0.5,
      riskCapPct: 4,
    };
    const evaluation = { timeframe: 'H4', state: 'ready', checklist: [], traces: [], size: null };
    const render = (strategyId, execution, executionPolicy) =>
      buildPipelineStepsVi(overview, { ...evaluation, strategyId, execution, executionPolicy }, '');
    const donchian = render(
      'donchian_ts_momentum',
      {
        position_status: 'open',
        partial_enabled: false,
        trail_enabled: true,
        trail_activate_r: 2,
        trail_swing_only: true,
        entry_timeframe: 900,
        max_wait_bars: 6,
      },
      { room_to_run_min_r: null },
    );
    assert.match(donchian[4].tooltip.description, /Không chốt từng phần.*\+2R.*Swing H4/);
    assert.doesNotMatch(donchian[4].tooltip.benchmark, /TP1|50%/);
    const ema = render(
      'ema_pullback',
      {
        position_status: 'open',
        partial_enabled: true,
        partial_fraction: 0.5,
        tp1: 85,
        signal_entry: 100,
        risk_dist: 10,
        trail_enabled: true,
        trail_activate_r: 1.5,
        trail_swing_only: true,
        be_activate_r: 1,
      },
      { room_to_run_min_r: 1.2, entry_timeframe: 900, max_wait_bars: 6 },
    );
    assert.match(ema[4].tooltip.benchmark, /\+1\.50R \(50%\)/);
    assert.match(ema[4].tooltip.description, /\+0\.05R từ \+1R/);
    const rsi = render(
      'rsi2_mean_reversion',
      {
        position_status: 'open',
        partial_enabled: false,
        trail_enabled: true,
        trail_activate_r: 1.2,
        trail_swing_only: false,
      },
      { room_to_run_min_r: 1, entry_timeframe: 3600, max_wait_bars: 4 },
    );
    assert.match(rsi[3].tooltip.description, /4 nến H1/);
    assert.match(rsi[4].tooltip.description, /\+1\.2R không theo swing/);
    assert.match(rsi[2].tooltip.benchmark, />= 1R/);
    const bb = render('bb_squeeze_breakout', null, {
      room_to_run_min_r: 1.2,
      entry_timeframe: 900,
      max_wait_bars: 4,
    });
    assert.match(bb[3].tooltip.description, /4 nến M15/);
    assert.match(bb[4].tooltip.description, /^Chưa có vị thế đang mở/);
  } finally {
    await server.close();
  }
});

test('pipeline reports actual take-profit fractions', async () => {
  const server = await createServer({ root: fileURLToPath(new URL('../', import.meta.url)), optimizeDeps: { noDiscovery: true, include: [] }, server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
  try {
    const { buildPipelineStepsVi } = await server.ssrLoadModule('/src/lib/brain-explain.ts');
    const overview = { pair: { env: 'paper', envLabel: 'PAPER' }, orderRiskPct: .5, riskCapPct: 4 };
    const base = { timeframe: 'H4', state: 'ready', checklist: [], traces: [], size: null, strategyId: 'ema_pullback' };
    const parts = [
      { name: 'tp1', label: 'TP1', fraction: .2, r: 1, done: true },
      { name: 'tp2', label: 'TP2', fraction: .3, r: 2, done: true },
      { name: 'main', label: 'TP3', fraction: .5, r: 3, done: false },
    ];
    for (const count of [0, 2, 3]) {
      const steps = buildPipelineStepsVi(overview, { ...base, execution: { position_status: 'open', take_profits: parts.slice(0, count) } }, '');
      assert.equal(steps[4].badge, count ? 'Đã chốt 50%' : 'SL gốc (2 ATR)');
      if (count === 3) assert.match(steps[4].tooltip.description, /TP3: \+3\.00R \(50%\)/);
    }
  } finally { await server.close(); }
});

test('close dialog orders labelled legs and warns about unresolved parts', async () => {
  const server = await createServer({ root: fileURLToPath(new URL('../', import.meta.url)), optimizeDeps: { noDiscovery: true, include: [] }, server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
  try {
    const { CloseOrderModal } = await server.ssrLoadModule('/src/components/orders/CloseOrderModal.tsx');
    const order = { symbol: 'EURUSD', status: 'closing', runner_position_id: 'id', split_parts: [
      { name: 'main', label: 'TP3', status: 'unknown' }, { name: 'tp2', label: 'TP2', status: 'open' },
      { name: 'tp1', label: 'TP1', status: 'open' },
    ], size: 9, manual_close: { recheck: { state: 'open', token: 'token', checked_at: Date.now() / 1000, open_lots: .5, unresolved: ['main'] } } };
    const render = (value, retry) => renderToStaticMarkup(React.createElement(CloseOrderModal, { order: value, current: value, retry, confirmedToken: 'token', onClose() {}, onSubmit() {} }));
    const html = render(order, true);
    assert.ok(html.indexOf('(TP1)') < html.indexOf('(TP2)'));
    assert.doesNotMatch(html, /\(TP3\)/);
    assert.match(html, /Chưa rõ kết quả phần TP3\. Lần gửi này không gồm phần đó\./);
    assert.match(html, /0\.5 lot/);
    assert.ok(html.indexOf('Chưa rõ kết quả phần TP3') < html.indexOf('(TP1)'));
    const one = render({ ...order, split_parts: order.split_parts.filter((part) => part.name !== 'tp2') }, true);
    assert.match(one, /Các phần sẽ gửi đóng lại:/);
    assert.match(one, /\(TP1\)/);
    assert.match(one, /Chưa rõ kết quả phần TP3/);
    const first = render({ ...order, status: 'open' }, false);
    assert.match(first, /Các phần sẽ đóng cùng lúc:/);
    assert.match(first, /\(TP3\)/);
    assert.doesNotMatch(first, /Các phần sẽ gửi đóng lại:/);
  } finally { await server.close(); }
});

test('position badges remain local to each strategy and exclude closed inspection', async () => {
  const server = await createServer({
    root: fileURLToPath(new URL('../', import.meta.url)),
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false, ws: false },
    appType: 'custom',
  });
  try {
    const { resolveBrainPositionBadge, formatBlockedReasonVi } = await server.ssrLoadModule(
      '/src/lib/brain-explain.ts',
    );
    const holding = {
      state: 'no_signal',
      execution: { position_status: 'open', order_ticket: '330' },
    };
    assert.equal(resolveBrainPositionBadge(holding).label, 'Đang giữ lệnh #330');
    assert.match(resolveBrainPositionBadge(holding).subtitle, /chưa có tín hiệu/);
    assert.match(resolveBrainPositionBadge(holding).caption, /#330/);
    assert.equal(holding.state, 'no_signal');
    assert.equal(resolveBrainPositionBadge(holding, true), null);
    assert.equal(resolveBrainPositionBadge({ state: 'ready', execution: null }), null);
    assert.equal(resolveBrainPositionBadge({ state: 'blocked', execution: null }), null);
    assert.equal(formatBlockedReasonVi('pair occupied'), 'Cặp này đang có lệnh mở');
    assert.equal(
      resolveBrainPositionBadge({ state: 'no_signal', execution: { position_status: 'open' } })
        .label,
      'Đang giữ lệnh',
    );
    assert.equal(
      resolveBrainPositionBadge({
        state: 'no_signal',
        execution: { position_status: 'staging', order_ticket: '331' },
      }).label,
      'Đang canh vào #331',
    );
    assert.equal(resolveBrainPositionBadge(holding, false, true), null);
  } finally {
    await server.close();
  }
});

test('compact state labels, 3-state trace order cells, and strategy verdicts handle Shadow rules', async () => {
  const server = await createServer({
    root: fileURLToPath(new URL('../', import.meta.url)),
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false, ws: false },
    appType: 'custom',
  });
  try {
    const {
      formatEvalStateCompactVi,
      formatTraceOrderCellVi,
      formatStrategyVerdictVi,
      resolveBrainPositionBadge,
    } = await server.ssrLoadModule('/src/lib/brain-explain.ts');

    // Compact labels for all 5 EvalState values
    assert.equal(formatEvalStateCompactVi('ready', 'long'), 'Sẵn sàng · LONG');
    assert.equal(formatEvalStateCompactVi('ready', 'short'), 'Sẵn sàng · SHORT');
    assert.equal(formatEvalStateCompactVi('ready', null), 'Sẵn sàng');
    assert.equal(formatEvalStateCompactVi('blocked'), 'Bị chặn');
    assert.equal(formatEvalStateCompactVi('no_signal'), 'Chưa có tín hiệu');
    assert.equal(formatEvalStateCompactVi('unavailable'), 'Chưa đủ dữ liệu');
    assert.equal(formatEvalStateCompactVi('invalid'), 'Không hợp lệ');

    // 3-state trace order column
    assert.deepEqual(formatTraceOrderCellVi(330), { kind: 'real', label: '#330' });
    assert.deepEqual(formatTraceOrderCellVi('330'), { kind: 'real', label: '#330' });
    assert.deepEqual(formatTraceOrderCellVi('pending:330'), { kind: 'real', label: '#330' });
    assert.deepEqual(formatTraceOrderCellVi(null, { rValue: 0.35 }), {
      kind: 'shadow',
      label: 'Đối chứng +0.35R',
      rValue: 0.35,
    });
    assert.deepEqual(formatTraceOrderCellVi(null, { rValue: -1.0 }), {
      kind: 'shadow',
      label: 'Đối chứng -1.00R',
      rValue: -1.0,
    });
    assert.deepEqual(formatTraceOrderCellVi(null, { rValue: null }), {
      kind: 'shadow',
      label: 'Đối chứng',
      rValue: null,
    });
    assert.deepEqual(formatTraceOrderCellVi(null), { kind: 'none', label: '—' });
    assert.deepEqual(formatTraceOrderCellVi(undefined), { kind: 'none', label: '—' });
    assert.deepEqual(formatTraceOrderCellVi(''), { kind: 'none', label: '—' });
    assert.deepEqual(formatTraceOrderCellVi('null'), { kind: 'none', label: '—' });

    // Verdicts: Shadow inspection
    const shadowVerdict = formatStrategyVerdictVi({
      evaluation: {
        strategyId: 'ema_pullback',
        timeframe: 'H4',
        state: 'blocked',
        side: 'short',
        entry: 2.448,
        stop: 2.57,
        target: 2.204,
        size: null,
        sizeUnit: 'NEAR',
        summary: 'blocked',
        blockedReason: 'portfolio risk limit',
        execution: { position_status: 'open', order_ticket: '330' },
      },
      pairDecimals: 3,
      strategyName: 'EMA 50/200 Pullback',
      isDraftSize: true,
      positionBadge: resolveBrainPositionBadge(
        { state: 'blocked', execution: { position_status: 'open', order_ticket: '330' } },
        false,
        true,
      ),
      inspectionNotice: {
        label: 'Đang xem kèo đối chứng',
        isShadow: true,
        shadowSummary: {
          orderId: 'shadow-1',
          traceId: 'trace-1',
          side: 'short',
          entry: 2.448,
          stop: 2.57,
          target: 2.204,
          rValue: 0.35,
          isFloating: true,
          isClosed: false,
          openedAt: 1700000000,
        },
      },
    });
    assert.equal(shadowVerdict.badgeTone, 'shadow');
    assert.match(shadowVerdict.badgeText, /Đối chứng Shadow · Chặn Bước 6/);
    assert.match(shadowVerdict.title, /Chạm trần tổng rủi ro ví \(4%\)/);
    assert.match(shadowVerdict.title, /không mở lệnh thật/);
    assert.match(shadowVerdict.detail, /SHORT @ 2\.448.*Tạm \+0\.35R.*SL 2\.570.*TP 2\.204/);

    // Verdicts: Real holding
    const holdingEval = {
      strategyId: 'donchian_ts_momentum',
      timeframe: 'H4',
      state: 'no_signal',
      side: 'short',
      entry: 2.55,
      stop: 2.46,
      target: null,
      size: 100,
      sizeUnit: 'NEAR',
      summary: 'Chưa có tín hiệu',
      blockedReason: null,
      execution: {
        position_status: 'open',
        order_ticket: '330',
        position_side: 'short',
        fill_entry: 2.55,
        current_stop: 2.46,
      },
    };
    const holdingVerdict = formatStrategyVerdictVi({
      evaluation: holdingEval,
      pairDecimals: 3,
      strategyName: 'Donchian TS Momentum',
      isDraftSize: false,
      positionBadge: resolveBrainPositionBadge(holdingEval, false, false),
    });
    assert.equal(holdingVerdict.badgeTone, 'info');
    assert.equal(holdingVerdict.badgeText, '▣ Đang giữ lệnh #330');

    // Verdicts: Ready
    const readyVerdict = formatStrategyVerdictVi({
      evaluation: {
        strategyId: 'bb_squeeze_breakout',
        timeframe: 'H4',
        state: 'ready',
        side: 'long',
        entry: 2.5,
        stop: 2.4,
        target: 2.7,
        size: 50,
        sizeUnit: 'NEAR',
        summary: 'ready',
        blockedReason: null,
      },
      pairDecimals: 3,
      strategyName: 'Bollinger Squeeze Breakout',
      isDraftSize: true,
      positionBadge: null,
    });
    assert.equal(readyVerdict.badgeTone, 'bull');
    assert.equal(readyVerdict.badgeText, 'Sẵn sàng · LONG');
    assert.match(readyVerdict.detail, /Entry 2\.500.*SL 2\.400.*TP 2\.700.*Nháp: 50 NEAR/);

    // Verdicts: Blocked
    const blockedVerdict = formatStrategyVerdictVi({
      evaluation: {
        strategyId: 'ema_pullback',
        timeframe: 'H4',
        state: 'blocked',
        side: 'short',
        entry: null,
        stop: null,
        target: null,
        size: null,
        sizeUnit: 'NEAR',
        summary: 'blocked',
        blockedReason: 'portfolio risk limit',
      },
      pairDecimals: 3,
      strategyName: 'EMA 50/200 Pullback',
      isDraftSize: true,
      positionBadge: null,
    });
    assert.equal(blockedVerdict.badgeTone, 'warn');
    assert.equal(blockedVerdict.badgeText, 'Bị chặn');
    assert.match(blockedVerdict.title, /Chạm trần tổng rủi ro ví \(4%\)/);

    // Verdicts: No signal & Unavailable
    const noSignalVerdict = formatStrategyVerdictVi({
      evaluation: {
        strategyId: 'rsi2_mean_reversion',
        timeframe: 'D1',
        state: 'no_signal',
        side: null,
        entry: null,
        stop: null,
        target: null,
        size: null,
        sizeUnit: 'NEAR',
        summary: 'Chưa chạm ngưỡng RSI(2) < 10',
        blockedReason: null,
      },
      pairDecimals: 3,
      strategyName: 'RSI-2 Mean Reversion',
      isDraftSize: true,
      positionBadge: null,
    });
    assert.equal(noSignalVerdict.badgeTone, 'idle');
    assert.equal(noSignalVerdict.detail, 'Chưa chạm ngưỡng RSI(2) < 10');

    const unavailVerdict = formatStrategyVerdictVi({
      evaluation: {
        strategyId: 'rsi2_mean_reversion',
        timeframe: 'D1',
        state: 'unavailable',
        side: null,
        entry: null,
        stop: null,
        target: null,
        size: null,
        sizeUnit: 'NEAR',
        summary: 'Chưa đủ 201 nến D1',
        blockedReason: null,
      },
      pairDecimals: 3,
      strategyName: 'RSI-2 Mean Reversion',
      isDraftSize: true,
      positionBadge: null,
    });
    assert.equal(unavailVerdict.badgeTone, 'err');
    assert.equal(unavailVerdict.badgeText, 'Chưa đủ dữ liệu');
  } finally {
    await server.close();
  }
});

test('Rule 2: active overlay order strictly matches real order of selected strategy at latest candle', async () => {
  const server = await createServer({
    root: fileURLToPath(new URL('../', import.meta.url)),
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false, ws: false },
    appType: 'custom',
  });
  try {
    const { isShadowOrderRow, resolveActiveOverlayOrder } = await server.ssrLoadModule(
      '/src/lib/brain-explain.ts',
    );
    const realDonchian = {
      id: 'paper-330',
      environment: 'paper',
      is_shadow_tracking: false,
      strategy: 'donchian_ts_momentum H4',
      ticket: '330',
    };
    const shadowEma = {
      id: 'shadow-ema-open-61c2c84f',
      environment: 'shadow',
      is_shadow_tracking: true,
      strategy: 'ema_pullback H4',
      ticket: null,
    };
    const pairActiveOrders = [realDonchian, shadowEma];

    assert.equal(isShadowOrderRow(realDonchian), false);
    assert.equal(isShadowOrderRow(shadowEma), true);
    assert.equal(isShadowOrderRow({ environment: 'paper', is_shadow_tracking: true }), true);

    // Latest candle: EMA only has shadow → MUST return null (no shadow overlay, no fallback to Donchian #330)
    assert.equal(
      resolveActiveOverlayOrder({
        inspectedOrder: null,
        hasInspectedFocus: false,
        pairActiveOrders,
        selectedStrategyId: 'ema_pullback',
      }),
      null,
    );
    // Latest candle: Donchian matches real #330
    assert.equal(
      resolveActiveOverlayOrder({
        inspectedOrder: null,
        hasInspectedFocus: false,
        pairActiveOrders,
        selectedStrategyId: 'donchian_ts_momentum',
      }),
      realDonchian,
    );
    // Latest candle: BB Squeeze has no order → MUST return null (no fallback to pairActiveOrders[0])
    assert.equal(
      resolveActiveOverlayOrder({
        inspectedOrder: null,
        hasInspectedFocus: false,
        pairActiveOrders,
        selectedStrategyId: 'bb_squeeze_breakout',
      }),
      null,
    );
    // Explicit Shadow inspection → returns the selected Shadow order
    assert.equal(
      resolveActiveOverlayOrder({
        inspectedOrder: shadowEma,
        hasInspectedFocus: true,
        pairActiveOrders,
        selectedStrategyId: 'ema_pullback',
      }),
      shadowEma,
    );
    // Historical trace inspection (no order) → returns null
    assert.equal(
      resolveActiveOverlayOrder({
        inspectedOrder: null,
        hasInspectedFocus: true,
        pairActiveOrders,
        selectedStrategyId: 'donchian_ts_momentum',
      }),
      null,
    );
  } finally {
    await server.close();
  }
});

test('Rule 2: Quick Switcher hides Shadow UUIDs, keeps Shadow eligible for ghost lines, and classifies orders', async () => {
  const server = await createServer({
    root: fileURLToPath(new URL('../', import.meta.url)),
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false, ws: false },
    appType: 'custom',
  });
  try {
    const { formatPillLabel, isOrderCurrentlyDisplayed, classifyPairOrders } =
      await server.ssrLoadModule('/src/components/chart/OrderQuickSwitcherBar.tsx');
    const realOpen = {
      id: 'paper-330',
      ticket: '330',
      environment: 'paper',
      is_shadow_tracking: false,
      status: 'open',
      strategy: 'donchian_ts_momentum H4',
      side: 'short',
      entry: 2.615,
      opened_at: 1797724800,
      closed_at: null,
      r_multiple: null,
      floating_r: 1.42,
    };
    const shadowOpen = {
      id: '61c2c84f-6ee4-4a91-b802-3d91f2a70c11',
      ticket: '61c2c84f-6ee4',
      environment: 'shadow',
      is_shadow_tracking: true,
      status: 'open',
      strategy: 'ema_pullback H4',
      side: 'short',
      entry: 2.448,
      opened_at: 1797739200,
      closed_at: null,
      r_multiple: null,
      floating_r: 0.35,
      trace_id: '61c2c84f-6ee4-4a91-b802-3d91f2a70c11',
    };
    const shadowClosed = {
      id: 'shadow-closed-1',
      ticket: '7a2d50f1',
      environment: 'shadow',
      is_shadow_tracking: true,
      status: 'closed',
      strategy: 'ema_pullback H4',
      side: 'short',
      entry: 2.49,
      opened_at: 1797696000,
      closed_at: 1797710400,
      r_multiple: -1.0,
      floating_r: null,
      trace_id: '7a2d50f1-8bc0-49f1-8f20-90b77c21d8ee',
    };

    const shadowLabel = formatPillLabel(shadowOpen);
    assert.equal(shadowLabel, 'Shadow · EMA Pullback SHORT (+0.35R)');
    assert.doesNotMatch(shadowLabel, /#|61c2c84f/i);

    const realLabel = formatPillLabel(realOpen);
    assert.equal(realLabel, 'PAPER #330 · Donchian SHORT (+1.42R)');

    // Latest candle: Shadow is never treated as the primary displayed position (keeps it in ghostLines)
    assert.equal(isOrderCurrentlyDisplayed(shadowOpen, null, shadowOpen.trace_id), false);
    assert.equal(isOrderCurrentlyDisplayed(shadowOpen, shadowOpen.id, shadowOpen.trace_id), true);
    assert.equal(
      isOrderCurrentlyDisplayed({ ...realOpen, trace_id: 'dc-330' }, null, 'dc-330'),
      true,
    );

    const classified = classifyPairOrders([realOpen, shadowOpen, shadowClosed]);
    assert.equal(classified.activeOrders.length, 2);
    assert.equal(classified.closedOrders.length, 1);
    assert.equal(classified.closedOrders[0].id, 'shadow-closed-1');
  } finally {
    await server.close();
  }
});

test('Rules 1 & 4: Shadow inspection strips leaked real position state from badge and pipeline steps 4-5', async () => {
  const server = await createServer({
    root: fileURLToPath(new URL('../', import.meta.url)),
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false, ws: false },
    appType: 'custom',
  });
  try {
    const { buildPipelineStepsVi, resolveBrainPositionBadge, sanitizeEvaluationForShadowPipeline } =
      await server.ssrLoadModule('/src/lib/brain-explain.ts');
    const overview = {
      pair: { env: 'paper', envLabel: 'PAPER' },
      orderRiskPct: 0.5,
      riskCapPct: 4,
    };
    const leakedEval = {
      strategyId: 'ema_pullback',
      timeframe: 'H4',
      state: 'blocked',
      side: 'short',
      entry: 2.448,
      stop: 2.57,
      target: 2.204,
      size: null,
      sizeUnit: 'NEAR',
      checklist: [],
      traces: [],
      summary: 'Chạm trần rủi ro ví 4%',
      blockedReason: 'portfolio risk limit',
      execution: {
        position_status: 'open',
        order_ticket: '330',
        position_id: '330',
        position_side: 'short',
        fill_entry: 2.615,
        current_stop: 2.512,
        entry_timeframe: 900,
        max_wait_bars: 6,
        partial_enabled: true,
        partial_fraction: 0.5,
        trail_enabled: true,
        trail_activate_r: 1.5,
        trail_swing_only: true,
      },
      executionPolicy: {
        enabled: true,
        entry_timeframe: 900,
        max_wait_bars: 6,
        room_to_run_min_r: 1.2,
      },
    };

    assert.equal(resolveBrainPositionBadge(leakedEval, false, true), null);

    const sanitized = sanitizeEvaluationForShadowPipeline(leakedEval, true);
    assert.equal(sanitized.execution.position_status, 'shadow_tracking');
    assert.equal(sanitized.execution.order_ticket, null);
    assert.equal(sanitized.execution.position_id, null);
    // Original object must stay untouched
    assert.equal(leakedEval.execution.position_status, 'open');
    assert.equal(leakedEval.execution.order_ticket, '330');

    const steps = buildPipelineStepsVi(overview, sanitized, '');
    const step4Text = `${steps[3].title} ${steps[3].badge} ${steps[3].sub} ${steps[3].tooltip.description}`;
    const step5Text = `${steps[4].title} ${steps[4].badge} ${steps[4].sub} ${steps[4].tooltip.description}`;
    assert.doesNotMatch(step4Text, /Đang giữ|#330/);
    assert.doesNotMatch(step5Text, /Đang giữ|#330/);
    assert.match(steps[5].badge, /Bị chặn/);
  } finally {
    await server.close();
  }
});

test('take profit metrics share position risk and entry', async () => {
  const server = await createServer({ root: fileURLToPath(new URL('../', import.meta.url)), optimizeDeps: { noDiscovery: true, include: [] }, server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
  try {
    const { takeProfitMetrics } = await server.ssrLoadModule('/src/lib/take-profits.ts');
    const parts = (prices, fractions) => prices.map((price, index) => ({ name: `tp${index + 1}`, price, fraction: fractions[index], r: 999, not_opened: false }));
    assert.deepEqual(takeProfitMetrics(parts([115, 120], [.5, .5]), 100, 10, 1, 100), [{ r: 1.5, money: 75 }, { r: 2, money: 100 }]);
    assert.deepEqual(takeProfitMetrics(parts([90, 80, 70], [.2, .3, .5]), 100, 10, -1, 100).map(x => x.money), [20, 60, 150]);
    const three = parts([110, 120, 130], [.2, .3, .5]);
    three[0].not_opened = true;
    const adjusted = takeProfitMetrics(three, 100, 10, 1, 80).map(x => x.money);
    assert.equal(adjusted[0], null);
    assert.ok(Math.abs(adjusted[1] - 60) < 1e-9);
    assert.equal(adjusted[2], 150);
    assert.equal(takeProfitMetrics(parts([120], [1]), 100, 10, 1, 100)[0].money, 200);
    assert.equal(takeProfitMetrics(parts([120], [1]), 100, 10, 1, null)[0].money, null);
    assert.equal(takeProfitMetrics(parts([120], [1]), 110, 10, 1, 100)[0].r, 1);
  } finally { await server.close(); }
});

test('take-profit labels cover old targets, single legs and dynamic policies', async () => {
  const server = await createServer({ root: fileURLToPath(new URL('../', import.meta.url)), optimizeDeps: { noDiscovery: true, include: [] }, server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
  try {
    const { takeProfitText, policyTakeProfitText } = await server.ssrLoadModule('/src/lib/take-profits.ts');
    const format = (value) => value.toFixed(3);
    const parts = [1, 2, 3].map((n) => ({ name: `tp${n}`, label: `TP${n}`, price: 3 + n / 100, fraction: n === 3 ? .5 : n === 2 ? .3 : .2, done: n === 1, not_opened: false }));
    assert.equal(takeProfitText([], null, false, format), 'Chưa có dữ liệu');
    assert.equal(takeProfitText([], 3.08, false, format), 'TP @ 3.080');
    assert.equal(takeProfitText([parts[2]], 3.08, true, format), '1 chân (min lot) · TP @ 3.030');
    assert.equal(takeProfitText([], 3.08, true, format), '1 chân (min lot) · TP @ 3.080');
    assert.match(takeProfitText(parts.slice(0, 2), null, false, format), /TP1 20% @ 3.010 · Đã chốt · TP2 30%/);
    assert.match(takeProfitText(parts, null, false, format), /TP3 50% @ 3.030/);
    for (const count of [0, 2, 3]) assert.deepEqual(parts.slice(0, count).map((p, index) => policyTakeProfitText({ fraction: p.fraction, r: index === count - 1 ? null : 1.5 })), count === 0 ? [] : count === 2 ? ['20% @1.5R', '30% @ mục tiêu'] : ['20% @1.5R', '30% @1.5R', '50% @ mục tiêu']);
  } finally { await server.close(); }
});
