export type SlTone = 'loss' | 'breakeven' | 'profit';
export type PriceTone = SlTone | 'entry' | 'obstacle' | 'tp1' | 'tp' | 'original' | 'ghost' | 'shadow';

export function resolveSlSemanticTone(slR: number | null): SlTone {
  return slR == null || !Number.isFinite(slR) || slR < -0.1 ? 'loss' : slR <= 0.1 ? 'breakeven' : 'profit';
}

export const priceLabelColors: Record<PriceTone, { dark: [string, string, string, string]; light: [string, string, string, string] }> = {
  loss: { dark: ['#fb7185', '#260f16', '#7f1d32', '#fff1f2'], light: ['#e11d48', '#fff1f2', '#fda4af', '#881337'] },
  breakeven: { dark: ['#94a3b8', '#161e2b', '#475569', '#f1f5f9'], light: ['#475569', '#f1f5f9', '#94a3b8', '#0f172a'] },
  profit: { dark: ['#34d399', '#092219', '#17523b', '#ecfdf5'], light: ['#059669', '#ecfdf5', '#6ee7b7', '#064e3b'] },
  entry: { dark: ['#fbbf24', '#291d06', '#805a0b', '#fef3c7'], light: ['#d97706', '#fffbeb', '#fbbf24', '#78350f'] },
  obstacle: { dark: ['#a78bfa', '#21143c', '#6043a1', '#ede9fe'], light: ['#7c3aed', '#f5f3ff', '#a78bfa', '#4c1d95'] },
  tp1: { dark: ['#2dd4bf', '#092724', '#16665b', '#ccfbf1'], light: ['#0d9488', '#f0fdfa', '#5eead4', '#134e4a'] },
  tp: { dark: ['#10b981', '#092219', '#17523b', '#ecfdf5'], light: ['#059669', '#ecfdf5', '#6ee7b7', '#064e3b'] },
  original: { dark: ['#64748b', '#0f1520', '#2b384f', '#cbd5e1'], light: ['#64748b', '#f1f5f9', '#94a3b8', '#334155'] },
  ghost: { dark: ['#38bdf8', '#0c2234', '#075985', '#bae6fd'], light: ['#0284c7', '#e0f2fe', '#7dd3fc', '#075985'] },
  shadow: { dark: ['#a78bfa', '#21143c', '#6043a1', '#ede9fe'], light: ['#7c3aed', '#f5f3ff', '#a78bfa', '#4c1d95'] },
};

export interface PriceLevelTag { id: string; trueY: number; height: number; priority: number; title: string; metric?: string; tone: PriceTone; }
export type PositionedPriceLevelTag = PriceLevelTag & { displayY: number };

export function placeChartChip(anchor: { x: number; y: number }, bounds: { width: number; height: number }, obstacles: { x: number; y: number; width: number; height: number }[]) {
  const width = 74, height = 18, gap = 4;
  const maxX = Math.max(0, bounds.width - width), maxY = Math.max(0, bounds.height - height);
  const clamp = (value: number, maximum: number) => Math.max(0, Math.min(maximum, value));
  const xs = [anchor.x, 0, maxX, ...obstacles.flatMap((item) => [item.x - width - gap, item.x + item.width + gap])].map((value) => clamp(value, maxX));
  const ys = [anchor.y, 0, maxY, ...obstacles.flatMap((item) => [item.y - height - gap, item.y + item.height + gap])].map((value) => clamp(value, maxY));
  const candidates = xs.flatMap((x) => ys.map((y) => ({ x, y })));
  return candidates.filter(({ x, y }) => obstacles.every((item) => x + width + gap <= item.x || x >= item.x + item.width + gap || y + height + gap <= item.y || y >= item.y + item.height + gap))
    .sort((left, right) => Math.abs(left.x - anchor.x) + Math.abs(left.y - anchor.y) - Math.abs(right.x - anchor.x) - Math.abs(right.y - anchor.y))[0] ?? null;
}

export function layoutPriceLevelTags(items: PriceLevelTag[], topBound: number, bottomBound: number, minGap = 4): PositionedPriceLevelTag[] {
  const sorted = items.filter((item) => Number.isFinite(item.trueY) && item.trueY >= topBound && item.trueY <= bottomBound).sort((a, b) => a.trueY - b.trueY || b.priority - a.priority);
  while (sorted.length && sorted.reduce((total, item) => total + item.height, 0) + (sorted.length - 1) * minGap > bottomBound - topBound) {
    const lowest = sorted.reduce((best, item, index) => item.priority < sorted[best].priority ? index : best, 0);
    sorted.splice(lowest, 1);
  }
  const placed: PositionedPriceLevelTag[] = [];
  for (const item of [...sorted].sort((a, b) => b.priority - a.priority)) {
    const index = sorted.indexOf(item);
    const distance = (from: number, to: number) => sorted.slice(from, to).reduce((sum, current, offset) => sum + current.height / 2 + sorted[from + offset + 1].height / 2 + minGap, 0);
    const min = Math.max(topBound + sorted[0].height / 2 + distance(0, index), ...placed.filter((other) => sorted.findIndex((candidate) => candidate.id === other.id) < index).map((other) => other.displayY + distance(sorted.findIndex((candidate) => candidate.id === other.id), index)));
    const max = Math.min(bottomBound - sorted[sorted.length - 1].height / 2 - distance(index, sorted.length - 1), ...placed.filter((other) => sorted.findIndex((candidate) => candidate.id === other.id) > index).map((other) => other.displayY - distance(index, sorted.findIndex((candidate) => candidate.id === other.id))));
    if (min <= max) placed.push({ ...item, displayY: Math.min(max, Math.max(min, item.trueY)) });
  }
  return placed.sort((a, b) => a.trueY - b.trueY);
}
