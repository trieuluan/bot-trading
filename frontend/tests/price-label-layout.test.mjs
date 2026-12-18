import test from 'node:test';
import assert from 'node:assert/strict';
import { layoutPriceLevelTags, placeChartChip, resolveSlSemanticTone } from '../src/lib/price-label-layout.ts';

test('RTR chip avoids position tags, panel and price labels', () => {
  const obstacles = [{ x: 0, y: 50, width: 95, height: 38 }, { x: 110, y: 0, width: 120, height: 40 }, { x: 145, y: 80, width: 130, height: 22 }];
  const point = placeChartChip({ x: 20, y: 60 }, { width: 280, height: 250 }, obstacles);
  assert.ok(point);
  assert.ok(obstacles.every((item) => point.x + 74 + 4 <= item.x || point.x >= item.x + item.width + 4 || point.y + 18 + 4 <= item.y || point.y >= item.y + item.height + 4));
});

test('stop tone handles thresholds and invalid values', () => {
  assert.deepEqual([-1, -0.1, 0.1, 0.11, NaN, null].map(resolveSlSemanticTone), ['loss', 'breakeven', 'breakeven', 'profit', 'loss', 'loss']);
});

test('reserves room for lower-priority labels between anchors', () => {
  const item = (id, trueY, priority) => ({ id, trueY, priority, height: 36, title: id, tone: 'entry' });
  const tags = layoutPriceLevelTags([item('sl', 80, 100), item('tp1', 81, 70), item('tp', 110, 80)], 0, 160, 4);
  assert.deepEqual(tags.map((tag) => tag.id), ['sl', 'tp1', 'tp']);
  assert.ok(tags[1].displayY - tags[0].displayY >= 40);
  assert.ok(tags[2].displayY - tags[1].displayY >= 40);
});

test('layout preserves order and prioritizes stop in crowded space', () => {
  const item = (id, trueY, priority) => ({ id, trueY, priority, height: 20, title: id, tone: 'entry' });
  const result = layoutPriceLevelTags([item('low', 50, 20), item('sl', 51, 100), item('entry', 52, 90)], 0, 100, 4);
  assert.deepEqual(result.map((tag) => tag.id), ['low', 'sl', 'entry']);
  assert.equal(result[1].displayY, 51);
  assert.ok(result[1].displayY - result[0].displayY >= 24);
  assert.ok(result[2].displayY - result[1].displayY >= 24);
  assert.deepEqual(layoutPriceLevelTags([item('low', 50, 20), item('sl', 51, 100)], 40, 65).map((tag) => tag.id), ['sl']);
});
