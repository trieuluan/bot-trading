import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');
const topbar = read('../src/components/shell/GlobalTopbar.tsx');
for (const env of ['futures_paper', 'forex_demo', 'forex_live']) assert.ok(topbar.includes(`env: '${env}'`));
assert.match(topbar, /onOpenControlModal\(env, state === 'running' \? 'stop' : 'start'\)/);
assert.match(topbar, /overflow-x-auto[^"\n]*lg:hidden/);
assert.match(read('../src/components/shell/MobileBottomNav.tsx'), /env\(safe-area-inset-bottom\)/);
assert.match(read('../src/components/shell/AppShell.tsx'), /env\(safe-area-inset-bottom\)/);
assert.match(read('../index.html'), /viewport-fit=cover/);

const layersDialog = read('../src/components/chart/ChartLayerPanel.tsx');
assert.match(layersDialog, /dialog\.showModal\(\)/);
assert.match(layersDialog, /dialog\.focus\(\{ preventScroll: true \}\)/);
assert.match(layersDialog, /opener\.current = event\.currentTarget/);
assert.match(layersDialog, /opener\.current\.focus\(\{ preventScroll: true \}\)/);
assert.match(layersDialog, /onCancel=\{\(event\) => \{\s*event\.preventDefault\(\);\s*onClose\(\);/);

const coverage = read('../src/pages/DataCoveragePage.tsx');
assert.match(coverage, /Vuốt ngang để xem toàn bộ bảng[\s\S]*aria-label="Bảng độ phủ nến, cuộn ngang"[\s\S]*<table/);
assert.doesNotMatch(coverage, /Mobile & Tablet Cards/);
assert.match(coverage, /data\?\.swap\?\.status === 'observed'\s*\? 'Swap: Có'\s*: 'Swap lịch sử: Thiếu'[\s\S]*data\?\.funding\?\.status === 'observed'\s*\? 'Funding: Có'\s*: 'Funding lịch sử: Thiếu'/);
