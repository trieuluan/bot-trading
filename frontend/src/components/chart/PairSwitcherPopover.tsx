import { ChevronDown, ChevronRight, Search, X } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { EnvironmentBadge } from '../shell/EnvironmentBadge';
import { EvalStateBadge } from './EvalStateBadge';
import { formatPairPrice } from '../../lib/brain-data';
import { formatAccountMoney } from '../../lib/c7-api';
import type { PairBrainOverview, UnifiedOrderRow } from '../../types/brain';
import type { UnifiedPair } from '../../lib/shell-config';

type SwitcherTab = 'all' | 'open' | 'ready' | 'futures' | 'forex';
type EnvKey = 'live' | 'demo' | 'paper' | 'shadow';

const ENV_PRIORITY: EnvKey[] = ['live', 'demo', 'paper', 'shadow'];

const ENV_META: Record<EnvKey, { label: string; dot: string; chipCls: string }> = {
  live: {
    label: 'LIVE',
    dot: '●',
    chipCls: 'border-bear-border bg-bear-bg text-[var(--bear-text)]',
  },
  demo: {
    label: 'DEMO',
    dot: '●',
    chipCls: 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)]',
  },
  paper: {
    label: 'PAPER',
    dot: '●',
    chipCls: 'border-warn-border bg-warn-bg text-[var(--warn-text)]',
  },
  shadow: {
    label: 'SHADOW',
    dot: '◌',
    chipCls: 'border-dashed border-border-base bg-surface-2 text-text-secondary',
  },
};

function shortStratName(raw: string | null | undefined): string {
  if (!raw) return 'Thủ công';
  if (raw.startsWith('donchian')) return 'Donchian';
  if (raw.startsWith('ema_pullback')) return 'EMA Pullback';
  if (raw.startsWith('bb_squeeze')) return 'BB Squeeze';
  if (raw.startsWith('rsi2')) return 'RSI-2';
  return raw;
}

function fmtSignedR(r: number): string {
  const sign = r > 0 ? '+' : r < 0 ? '-' : '';
  return `${sign}${Math.abs(r).toFixed(2)}R`;
}

interface EnvGroupSummary {
  env: EnvKey;
  count: number;
  totalR: number | null;
  totalMoney: number | null;
  currency: string;
  positive: boolean;
  pnlText: string | null;
  orders: UnifiedOrderRow[];
}

function groupOrdersByEnv(
  orders: UnifiedOrderRow[],
  market: 'futures' | 'forex',
): EnvGroupSummary[] {
  const currency = market === 'futures' ? 'USDT' : 'USD';
  const groups: EnvGroupSummary[] = [];
  for (const env of ENV_PRIORITY) {
    const bucket = orders.filter((o) => (o.environment ?? '').toLowerCase() === env);
    if (bucket.length === 0) continue;
    const rVals = bucket
      .map((o) => o.floating_r)
      .filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    const totalR = rVals.length > 0 ? rVals.reduce((a, b) => a + b, 0) : null;

    const moneyVals =
      env === 'shadow'
        ? []
        : bucket
            .map((o) => o.floating_pnl)
            .filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    const totalMoney =
      env !== 'shadow' && moneyVals.length > 0 ? moneyVals.reduce((a, b) => a + b, 0) : null;

    const positive = totalMoney !== null ? totalMoney >= 0 : totalR !== null ? totalR >= 0 : true;
    let pnlText: string | null = null;
    if (env === 'shadow') {
      pnlText = totalR !== null ? fmtSignedR(totalR) : null;
    } else if (totalMoney !== null && totalR !== null) {
      pnlText = `${formatAccountMoney(totalMoney, currency, { signed: true })} · ${fmtSignedR(totalR)}`;
    } else if (totalMoney !== null) {
      pnlText = formatAccountMoney(totalMoney, currency, { signed: true });
    } else if (totalR !== null) {
      pnlText = fmtSignedR(totalR);
    }

    groups.push({
      env,
      count: bucket.length,
      totalR,
      totalMoney,
      currency,
      positive,
      pnlText,
      orders: bucket,
    });
  }
  return groups;
}

interface PairSwitcherPopoverProps {
  open: boolean;
  pairs: PairBrainOverview[];
  openOrders?: UnifiedOrderRow[];
  selectedSymbol: string;
  onClose: () => void;
  onSelectPair: (pair: UnifiedPair) => void;
  onSelectOrder?: (pair: UnifiedPair, order: UnifiedOrderRow) => void;
}

export function PairSwitcherPopover({
  open,
  pairs,
  openOrders = [],
  selectedSymbol,
  onClose,
  onSelectPair,
  onSelectOrder,
}: PairSwitcherPopoverProps) {
  const [query, setQuery] = useState('');
  const [tab, setTab] = useState<SwitcherTab>('all');
  const [expandedSymbols, setExpandedSymbols] = useState<Record<string, boolean>>({});
  const [openPlusSymbol, setOpenPlusSymbol] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    setQuery('');
    setOpenPlusSymbol(null);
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

  const ordersBySymbol = useMemo(() => {
    const map = new Map<string, UnifiedOrderRow[]>();
    for (const o of openOrders) {
      if (!o.symbol) continue;
      const arr = map.get(o.symbol);
      if (arr) arr.push(o);
      else map.set(o.symbol, [o]);
    }
    return map;
  }, [openOrders]);

  const counts = useMemo(() => {
    const withOrders = pairs.filter(
      (p) => (ordersBySymbol.get(p.pair.symbol)?.length ?? 0) > 0,
    ).length;
    const ready = pairs.filter((p) => p.evalState === 'ready').length;
    const futures = pairs.filter((p) => p.pair.market === 'futures').length;
    const forex = pairs.filter((p) => p.pair.market === 'forex').length;
    return { all: pairs.length, open: withOrders, ready, futures, forex };
  }, [ordersBySymbol, pairs]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = pairs.filter((item) => {
      const hasOpen = (ordersBySymbol.get(item.pair.symbol)?.length ?? 0) > 0;
      if (tab === 'open' && !hasOpen) return false;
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
    if (tab === 'open') {
      const rank = (sym: string) => {
        const listForSym = ordersBySymbol.get(sym) ?? [];
        let best = 99;
        for (const o of listForSym) {
          const idx = ENV_PRIORITY.indexOf((o.environment ?? '') as EnvKey);
          if (idx >= 0 && idx < best) best = idx;
        }
        return best * 100 - listForSym.length;
      };
      return [...list].sort((a, b) => rank(a.pair.symbol) - rank(b.pair.symbol));
    }
    return list;
  }, [ordersBySymbol, pairs, query, tab]);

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
        className="flex max-h-[78dvh] w-full max-w-[600px] flex-col overflow-hidden rounded-xl border border-border-active bg-surface-1 shadow-2xl"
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
              { id: 'open', label: `Đang có lệnh (${counts.open})` },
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
                className={`rounded-md border px-2.5 py-1 text-xs font-semibold transition-colors ${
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

        <div
          className="flex flex-col gap-1.5 overflow-y-auto p-2"
          role="listbox"
          aria-label="Danh sách 21 cặp"
        >
          {filtered.length === 0 ? (
            <div className="px-3 py-8 text-center text-xs text-text-muted">
              Không có cặp phù hợp bộ lọc hiện tại.
            </div>
          ) : (
            filtered.map((item) => {
              const isSelected = item.pair.symbol === selectedSymbol;
              const symOrders = ordersBySymbol.get(item.pair.symbol) ?? [];
              const groups = groupOrdersByEnv(symOrders, item.pair.market);
              const hasOrders = groups.length > 0;
              const isExpanded = Boolean(expandedSymbols[item.pair.symbol]) && hasOrders;
              const plusOpen = openPlusSymbol === item.pair.symbol;

              const renderGroupChip = (g: EnvGroupSummary) => {
                const meta = ENV_META[g.env];
                return (
                  <span
                    key={g.env}
                    className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap"
                  >
                    <span
                      className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-xs font-semibold ${meta.chipCls}`}
                    >
                      <span>{meta.dot}</span>
                      <span>
                        {meta.label} {g.count}
                      </span>
                    </span>
                    {g.pnlText && (
                      <span
                        className={`font-mono text-xs font-semibold tabular-nums ${
                          g.positive ? 'text-bull' : 'text-[var(--bear-text)]'
                        }`}
                      >
                        {g.pnlText}
                      </span>
                    )}
                  </span>
                );
              };

              const togglePlus = () => {
                setOpenPlusSymbol((cur) => (cur === item.pair.symbol ? null : item.pair.symbol));
              };

              const renderPlusChip = (hiddenCount: number) => (
                <span
                  role="button"
                  tabIndex={0}
                  onClick={(e) => {
                    e.stopPropagation();
                    togglePlus();
                  }}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      e.stopPropagation();
                      togglePlus();
                    }
                  }}
                  className="shrink-0 rounded border border-border-base bg-surface-1 px-1.5 py-0.5 font-mono text-xs font-semibold text-text-primary hover:border-border-active whitespace-nowrap"
                >
                  {plusOpen ? 'Thu gọn' : `+${hiddenCount}`}
                </span>
              );

              return (
                <div
                  key={item.pair.symbol}
                  className={`rounded-lg border transition-colors ${
                    isSelected
                      ? 'border-bull-border bg-bull-bg/45'
                      : 'border-border-subtle bg-surface-2/60 hover:border-border-base'
                  }`}
                >
                  {/* Tier 1: Pair Row */}
                  <div className="flex items-start gap-1.5 px-2.5 py-2">
                    {hasOrders ? (
                      <button
                        type="button"
                        aria-label={
                          isExpanded
                            ? `Thu gọn lệnh ${item.pair.display}`
                            : `Xem từng lệnh ${item.pair.display}`
                        }
                        aria-expanded={isExpanded}
                        onClick={(e) => {
                          e.stopPropagation();
                          setExpandedSymbols((prev) => ({
                            ...prev,
                            [item.pair.symbol]: !prev[item.pair.symbol],
                          }));
                        }}
                        className="mt-0.5 inline-flex size-5 shrink-0 items-center justify-center rounded text-text-muted hover:bg-surface-3 hover:text-text-primary"
                      >
                        {isExpanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                      </button>
                    ) : (
                      <span className="w-5 shrink-0" />
                    )}

                    <button
                      type="button"
                      role="option"
                      aria-selected={isSelected}
                      onClick={() => {
                        onSelectPair(item.pair);
                        onClose();
                      }}
                      className="min-w-0 flex-1 text-left"
                    >
                      {/* Row 1: Fixed single line (Pair + Signal badge + Price) */}
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex min-w-0 flex-1 items-center gap-1.5 overflow-hidden">
                          <span className="shrink-0 font-mono text-xs font-bold text-text-primary whitespace-nowrap">
                            {item.pair.display}
                          </span>
                          {!hasOrders && (
                            <EnvironmentBadge env={item.pair.env} label={item.pair.envLabel} />
                          )}
                          <EvalStateBadge state={item.evalState} label={item.signalLabel} />
                        </div>
                        <span className="shrink-0 font-mono text-xs font-semibold text-text-primary tabular-nums whitespace-nowrap">
                          {formatPairPrice(item.price, item.pair.decimals)}
                        </span>
                      </div>

                      {/* Row 2: Active order env groups (only when pair has active orders) */}
                      {hasOrders && (
                        <>
                          {/* Wide screens (>= sm): up to 2 env chips + (+N) overflow toggle */}
                          <div className="mt-1 hidden flex-wrap items-center gap-x-2.5 gap-y-1 sm:flex">
                            {groups.slice(0, 2).map((g) => renderGroupChip(g))}
                            {groups.length > 2 && renderPlusChip(groups.length - 2)}
                          </div>
                          {plusOpen && groups.length > 2 && (
                            <div className="mt-1 hidden flex-wrap items-center gap-x-2.5 gap-y-1 rounded border border-border-base bg-surface-1 px-2 py-1 sm:flex">
                              {groups.slice(2).map((g) => renderGroupChip(g))}
                            </div>
                          )}

                          {/* Narrow screens (< sm): primary env + (+N) overflow toggle */}
                          <div className="mt-1 flex flex-wrap items-center gap-1.5 sm:hidden">
                            {renderGroupChip(groups[0])}
                            {groups.length > 1 && renderPlusChip(groups.length - 1)}
                          </div>
                          {plusOpen && groups.length > 1 && (
                            <div className="mt-1 flex flex-col gap-1 rounded border border-border-base bg-surface-1 p-2 sm:hidden">
                              {groups.slice(1).map((g) => renderGroupChip(g))}
                            </div>
                          )}
                        </>
                      )}

                      {/* Row 3: Candle/evaluation summary */}
                      <p className="mt-1 truncate text-xs text-text-muted">{item.summaryText}</p>
                    </button>
                  </div>

                  {/* Tier 2: Expandable Per-Position Breakdown */}
                  {isExpanded && (
                    <div className="flex flex-col gap-1 border-t border-border-subtle bg-surface-1/80 px-3 py-2">
                      {symOrders.map((ord) => {
                        const env = (ord.environment ?? 'paper').toLowerCase() as EnvKey;
                        const meta = ENV_META[env] ?? ENV_META.paper;
                        const isShadow = env === 'shadow';
                        const rVal =
                          typeof ord.floating_r === 'number' && Number.isFinite(ord.floating_r)
                            ? ord.floating_r
                            : null;
                        const pnlVal =
                          !isShadow &&
                          typeof ord.floating_pnl === 'number' &&
                          Number.isFinite(ord.floating_pnl)
                            ? ord.floating_pnl
                            : null;
                        const posTone =
                          pnlVal !== null ? pnlVal >= 0 : rVal !== null ? rVal >= 0 : true;
                        const ccy = item.pair.market === 'futures' ? 'USDT' : 'USD';
                        const curPx =
                          typeof ord.current_price === 'number' &&
                          Number.isFinite(ord.current_price)
                            ? ord.current_price
                            : item.price;

                        return (
                          <button
                            key={ord.id}
                            type="button"
                            onClick={() => {
                              if (onSelectOrder) onSelectOrder(item.pair, ord);
                              else onSelectPair(item.pair);
                              onClose();
                            }}
                            className="flex flex-wrap items-center justify-between gap-2 rounded border border-border-subtle bg-surface-2/60 px-2.5 py-1.5 text-left transition-colors hover:border-border-active hover:bg-surface-3"
                          >
                            <div className="flex flex-wrap items-center gap-1.5 text-xs">
                              <span
                                className={`rounded border px-1.5 py-0.5 font-mono text-xs font-semibold ${meta.chipCls}`}
                              >
                                {meta.label}
                              </span>
                              <span className="font-semibold text-text-primary">
                                {shortStratName(ord.strategy)}
                              </span>
                              <span className="font-mono text-text-secondary uppercase">
                                {ord.side ?? ''}
                              </span>
                              {ord.entry !== null && (
                                <span className="font-mono text-text-muted tabular-nums">
                                  {formatPairPrice(ord.entry, item.pair.decimals)} →{' '}
                                  {formatPairPrice(curPx, item.pair.decimals)}
                                </span>
                              )}
                            </div>

                            <div
                              className={`flex items-center gap-2 font-mono text-xs font-semibold tabular-nums ${
                                posTone ? 'text-bull' : 'text-[var(--bear-text)]'
                              }`}
                            >
                              {rVal !== null && <span>{fmtSignedR(rVal)}</span>}
                              {pnlVal !== null && (
                                <span>{formatAccountMoney(pnlVal, ccy, { signed: true })}</span>
                              )}
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>

        <div className="border-t border-border-subtle bg-surface-2 px-3 py-1.5 text-xs text-text-muted">
          Tối đa 4 lệnh / cặp / tài khoản (1 lệnh mỗi chiến thuật) · Shadow chỉ tính R, không cộng
          vào tiền thật
        </div>
      </div>
    </div>
  );
}
