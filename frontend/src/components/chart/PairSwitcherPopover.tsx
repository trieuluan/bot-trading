import { Search, X } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { EnvironmentBadge } from '../shell/EnvironmentBadge';
import { EvalStateBadge } from './EvalStateBadge';
import { formatPairPrice } from '../../lib/brain-data';
import type { PairBrainOverview } from '../../types/brain';
import type { UnifiedPair } from '../../lib/shell-config';

type SwitcherTab = 'all' | 'ready' | 'futures' | 'forex';

interface PairSwitcherPopoverProps {
  open: boolean;
  pairs: PairBrainOverview[];
  selectedSymbol: string;
  onClose: () => void;
  onSelectPair: (pair: UnifiedPair) => void;
}

export function PairSwitcherPopover({
  open,
  pairs,
  selectedSymbol,
  onClose,
  onSelectPair,
}: PairSwitcherPopoverProps) {
  const [query, setQuery] = useState('');
  const [tab, setTab] = useState<SwitcherTab>('all');
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    setQuery('');
    const id = requestAnimationFrame(() => inputRef.current?.focus());
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => {
      cancelAnimationFrame(id);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [open, onClose]);

  const counts = useMemo(() => {
    const ready = pairs.filter((p) => p.evalState === 'ready').length;
    const futures = pairs.filter((p) => p.pair.market === 'futures').length;
    const forex = pairs.filter((p) => p.pair.market === 'forex').length;
    return { all: pairs.length, ready, futures, forex };
  }, [pairs]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return pairs.filter((item) => {
      if (tab === 'ready' && item.evalState !== 'ready') return false;
      if (tab === 'futures' && item.pair.market !== 'futures') return false;
      if (tab === 'forex' && item.pair.market !== 'forex') return false;
      if (!q) return true;
      return (
        item.pair.symbol.toLowerCase().includes(q) ||
        item.pair.display.toLowerCase().includes(q) ||
        item.pair.envLabel.toLowerCase().includes(q) ||
        item.evalState.toLowerCase().includes(q) ||
        item.signalLabel.toLowerCase().includes(q)
      );
    });
  }, [pairs, query, tab]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-start bg-[var(--bg-backdrop)] p-3 pt-28 sm:pl-[84px] lg:pl-[260px]"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Chuyển cặp trong 21 cặp hợp nhất"
        className="flex max-h-[75dvh] w-full max-w-[540px] flex-col overflow-hidden rounded-xl border border-border-active bg-surface-1 shadow-2xl"
      >
        <div className="flex items-center gap-2 border-b border-border-base px-3 py-2.5">
          <Search size={15} className="shrink-0 text-text-muted" aria-hidden="true" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Tìm 21 cặp hoặc trạng thái eval..."
            aria-label="Tìm 21 cặp hoặc trạng thái eval"
            className="w-full border-none bg-transparent p-0 text-xs text-text-primary placeholder:text-text-muted focus-visible:shadow-none"
          />
          <button
            type="button"
            onClick={onClose}
            aria-label="Đóng danh sách cặp"
            className="inline-flex size-7 shrink-0 items-center justify-center rounded border border-border-base bg-surface-2 text-text-secondary hover:bg-surface-3"
          >
            <X size={14} aria-hidden="true" />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-1 border-b border-border-subtle bg-surface-2 px-2.5 py-2">
          {(
            [
              { id: 'all', label: `Tất cả (${counts.all})` },
              { id: 'ready', label: `Sắp vào lệnh (${counts.ready})` },
              { id: 'futures', label: `Futures (${counts.futures})` },
              { id: 'forex', label: `Forex (${counts.forex})` },
            ] as { id: SwitcherTab; label: string }[]
          ).map((item) => {
            const active = tab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setTab(item.id)}
                className={`rounded-md border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                  active
                    ? 'border-bull-border bg-bull-bg text-bull'
                    : 'border-transparent text-text-secondary hover:bg-surface-3 hover:text-text-primary'
                }`}
              >
                {item.label}
              </button>
            );
          })}
        </div>

        <div className="flex flex-col gap-1 overflow-y-auto p-2" role="listbox" aria-label="Danh sách 21 cặp">
          {filtered.length === 0 ? (
            <div className="px-3 py-8 text-center text-xs text-text-muted">
              Không có cặp phù hợp bộ lọc hiện tại.
            </div>
          ) : (
            filtered.map((item) => {
              const isSelected = item.pair.symbol === selectedSymbol;
              return (
                <button
                  key={item.pair.symbol}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  onClick={() => {
                    onSelectPair(item.pair);
                    onClose();
                  }}
                  className={`flex items-start justify-between gap-3 rounded-lg border px-3 py-2 text-left transition-colors ${
                    isSelected
                      ? 'border-bull-border bg-bull-bg/60'
                      : 'border-border-subtle bg-surface-2/60 hover:border-border-base hover:bg-surface-3'
                  }`}
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-mono text-xs font-bold text-text-primary">
                        {item.pair.display}
                      </span>
                      <EnvironmentBadge env={item.pair.env} label={item.pair.envLabel} />
                      <EvalStateBadge state={item.evalState} label={item.signalLabel} />
                    </div>
                    <p className="mt-1 truncate text-[11px] text-text-muted">
                      {item.summaryText}
                    </p>
                  </div>
                  <div className="shrink-0 text-right font-mono text-xs font-semibold text-text-primary tabular-nums">
                    {formatPairPrice(item.price, item.pair.decimals)}
                  </div>
                </button>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}
