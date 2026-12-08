import { Search } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { UNIFIED_PAIRS, type UnifiedPair } from '../../lib/shell-config';
import { EnvironmentBadge } from './EnvironmentBadge';

interface CommandPaletteModalProps {
  open: boolean;
  onClose: () => void;
  onSelectPair: (pair: UnifiedPair) => void;
}

export function CommandPaletteModal({
  open,
  onClose,
  onSelectPair,
}: CommandPaletteModalProps) {
  const [query, setQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);

  const matches = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return UNIFIED_PAIRS;
    return UNIFIED_PAIRS.filter(
      (p) =>
        p.symbol.toLowerCase().includes(q) ||
        p.display.toLowerCase().includes(q) ||
        p.venue.toLowerCase().includes(q) ||
        p.envLabel.toLowerCase().includes(q),
    );
  }, [query]);

  useEffect(() => {
    if (!open) return;
    setQuery('');
    setActiveIndex(0);
    const id = requestAnimationFrame(() => inputRef.current?.focus());
    return () => cancelAnimationFrame(id);
  }, [open]);

  useEffect(() => {
    if (activeIndex >= matches.length) {
      setActiveIndex(Math.max(0, matches.length - 1));
    }
  }, [matches.length, activeIndex]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-[70] flex items-start justify-center bg-[var(--bg-backdrop)] px-3 pt-16 sm:pt-24"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Tìm nhanh cặp Futures và Forex"
        className="flex max-h-[78dvh] w-full max-w-[620px] flex-col overflow-hidden rounded-xl border border-border-active bg-surface-1 shadow-2xl"
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            e.stopPropagation();
            onClose();
          } else if (e.key === 'ArrowDown') {
            e.preventDefault();
            setActiveIndex((prev) =>
              matches.length === 0 ? 0 : (prev + 1) % matches.length,
            );
          } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            setActiveIndex((prev) =>
              matches.length === 0
                ? 0
                : (prev - 1 + matches.length) % matches.length,
            );
          } else if (e.key === 'Enter' && matches[activeIndex]) {
            e.preventDefault();
            onSelectPair(matches[activeIndex]);
          }
        }}
      >
        <div className="flex items-center gap-2.5 border-b border-border-base px-3.5 py-3">
          <Search size={16} className="shrink-0 text-text-muted" aria-hidden="true" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActiveIndex(0);
            }}
            placeholder="Tìm 21 cặp Futures & Forex (vd: NEAR, EURUSD, XAU)…"
            aria-label="Tìm nhanh cặp Futures & Forex"
            className="w-full border-none bg-transparent p-0 text-sm text-text-primary placeholder:text-text-muted focus-visible:shadow-none"
          />
          <button
            type="button"
            onClick={onClose}
            className="shrink-0 rounded border border-border-base bg-surface-2 px-2 py-1 font-mono text-[11px] font-semibold text-text-secondary hover:bg-surface-3"
          >
            Esc
          </button>
        </div>

        <div className="flex flex-col gap-1 overflow-y-auto p-2 pb-3" role="listbox" aria-label="Danh sách 21 cặp">
          {matches.length === 0 ? (
            <div className="px-3 py-6 text-center text-xs text-text-muted">
              Không tìm thấy cặp phù hợp với "{query}".
            </div>
          ) : (
            matches.map((pair, index) => {
              const selected = index === activeIndex;
              return (
                <button
                  key={pair.symbol}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  onMouseEnter={() => setActiveIndex(index)}
                  onClick={() => onSelectPair(pair)}
                  className={`flex w-full items-center justify-between gap-2 rounded-md border px-3 py-2.5 text-left transition-colors ${
                    selected
                      ? 'border-border-base bg-surface-2'
                      : 'border-transparent bg-transparent hover:bg-surface-2'
                  }`}
                >
                  <div className="flex min-w-0 items-center gap-2.5">
                    <strong className="font-mono text-sm font-semibold text-text-primary">
                      {pair.display}
                    </strong>
                    <EnvironmentBadge env={pair.env} label={pair.envLabel} />
                    <span className="text-xs text-text-muted">{pair.venue}</span>
                  </div>
                  <span className="font-mono text-xs text-text-muted">
                    {pair.market === 'futures' ? 'Futures' : 'Forex'}
                  </span>
                </button>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}
