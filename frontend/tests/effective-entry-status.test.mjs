import assert from 'node:assert/strict';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

test('entry authorization distinguishes missing API data from boolean results', async () => {
  const root = fileURLToPath(new URL('../', import.meta.url));
  const server = await createServer({ root, server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
  try {
    const { entryAuthorizationLabel, EffectiveEntryStatus } = await server.ssrLoadModule('/src/components/shell/EffectiveEntryStatus.tsx');
    assert.equal(entryAuthorizationLabel(null), 'Chưa xác định');
    assert.equal(entryAuthorizationLabel({}), 'Chưa xác định');
    assert.equal(entryAuthorizationLabel({ entry_authorized: false }), 'API: Bị chặn (fail-closed)');
    assert.equal(entryAuthorizationLabel({ entry_authorized: true }), 'API: Được phép');
    for (const environment of ['futures_paper', 'forex_live']) {
      const html = renderToStaticMarkup(React.createElement(EffectiveEntryStatus, { environment, haltedAll: false, health: { entry_authorized: true } }));
      assert.match(html, /Chưa xác định/);
      assert.doesNotMatch(html, /ĐƯỢC PHÉP MỞ MỚI/);
    }
    const html = renderToStaticMarkup(React.createElement(EffectiveEntryStatus, { environment: 'forex_demo', haltedAll: false, health: { entry_authorized: true, entry_authorization_reason: 'synthetic', as_of: 1735689600 } }));
    assert.match(html, /ĐƯỢC PHÉP MỞ MỚI/);
    assert.match(html, /synthetic/);
    assert.match(html, /2025-01-01T00:00:00.000Z/);
    const halted = renderToStaticMarkup(React.createElement(EffectiveEntryStatus, { environment: 'forex_demo', haltedAll: true, health: { entry_authorized: false } }));
    assert.match(halted, /HALT đang chặn/);
    assert.match(halted, /bg-bear-bg/);
    assert.match(halted, /BỊ CHẶN \(FAIL-CLOSED\)/);
  } finally {
    await server.close();
  }
});
