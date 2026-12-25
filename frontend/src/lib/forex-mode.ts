type ForexMode = 'demo' | 'real';
type ForexSource = { mode: ForexMode | null; failed: boolean };

export function updateForexMode(current: ForexSource, result: ForexMode | null, cancelled: boolean): ForexSource {
  if (cancelled) return current;
  return result === null ? { ...current, failed: true } : { mode: result, failed: false };
}
