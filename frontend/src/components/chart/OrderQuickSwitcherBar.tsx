import { ChevronDown, Eye, History, Pin, RotateCcw, X } from 'lucide-react';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { STRATEGIES, formatPairPrice } from '../../lib/brain-data';
import { formatOrderTimestamp, normalizeOrderStatusGroup } from '../../lib/f4-data';
import type { UnifiedPair } from '../../lib/shell-config';
import {
  formatDateTime,
  formatShortRelativeTime,
  formatTimeOnly,
  type TimezoneMode,
} from '../../lib/timezone';
import { useTimezone } from '../../lib/timezone-context';
import type { StrategyId, UnifiedOrderRow } from '../../types/brain';

export interface PinnedExternalChip {
  key: string;
  label: string;
  tone: 'ok' | 'warn' | 'err' | 'info' | 'idle';
  isShadow?: boolean;
}

interface OrderQuickSwitcherBarProps {
  pair: UnifiedPair;
  latestClosedUtcIso: string;
  orders: UnifiedOrderRow[];
  totalPairOrdersCount: number;
  activeSelectionKey: string | null;
  activeDisplayedTraceId?: string | null;
  pinnedExternalChip: PinnedExternalChip | null;
  showGhostLines: boolean;
  onToggleGhostLines: (next: boolean) => void;
  onSelectLatest: () => void;
  onSelectOrder: (order: UnifiedOrderRow) => void;
  onClearPinned: () => void;
  onOpenAllPairOrders?: () => void;
}

type PopoverMode = 'overflow' | 'closed' | null;
type ClosedWindow = '24h' | '7d' | '30d';
type ClosedTypeFilter = 'all' | 'real' | 'shadow';

const GAP_PX = 6;
const SAFETY_PX = 2;

export function shortStrategyName(strategyRaw: string | null | undefined): string {
  if (!strategyRaw) return 'Thủ công';
  const base = strategyRaw.split(' ')[0] as StrategyId;
  if (base in STRATEGIES) {
    return STRATEGIES[base].shortName;
  }
  return strategyRaw;
}

export function formatShortUtcTime(
  unixSec: number | null | undefined,
  mode: TimezoneMode = 'utc',
  timeZone?: string,
): string {
  return formatShortRelativeTime(unixSec, mode, { timeZone });
}

export function resolveOrderLiveR(order: UnifiedOrderRow): {
  value: number | null;
  isFloating: boolean;
} {
  if (typeof order.r_multiple === 'number' && Number.isFinite(order.r_multiple)) {
    return { value: order.r_multiple, isFloating: false };
  }
  if (typeof order.floating_r === 'number' && Number.isFinite(order.floating_r)) {
    return { value: order.floating_r, isFloating: true };
  }
  return { value: null, isFloating: false };
}

function isShadowRow(order: UnifiedOrderRow): boolean {
  return (order.environment ?? '').toLowerCase() === 'shadow' || Boolean(order.is_shadow_tracking);
}

function orderEnvShortLabel(order: UnifiedOrderRow): string {
  if (isShadowRow(order)) return 'Shadow';
  return (order.environment ?? 'ORDER').toUpperCase();
}

export function formatPillLabel(
  order: UnifiedOrderRow,
  _mode: TimezoneMode = 'utc',
  _timeZone?: string,
): string {
  const envLabel = orderEnvShortLabel(order);
  const strat = shortStrategyName(order.strategy);
  const sideTxt = order.side ? order.side.toUpperCase() : '';
  const { value } = resolveOrderLiveR(order);
  const rTxt = value !== null ? ` (${value > 0 ? '+' : ''}${value.toFixed(2)}R)` : '';
  if (isShadowRow(order)) {
    return `${envLabel} · ${strat}${sideTxt ? ` ${sideTxt}` : ''}${rTxt}`
      .replace(/\s+/g, ' ')
      .trim();
  }
  const ticketTxt = order.ticket ? `#${order.ticket}` : '';
  return `${envLabel} ${ticketTxt} · ${strat} ${sideTxt}${rTxt}`.replace(/\s+/g, ' ').trim();
}

function orderChipTone(order: UnifiedOrderRow): 'ok' | 'warn' | 'err' | 'info' | 'idle' {
  if (!isShadowRow(order)) {
    const { value } = resolveOrderLiveR(order);
    if (value !== null && value < 0) return 'warn';
    return 'ok';
  }
  const group = normalizeOrderStatusGroup(order.status, order);
  if (group === 'closed') return 'idle';
  return 'info';
}

function shadowPillClasses(active: boolean): string {
  if (active) {
    return 'border-dashed border-[var(--env-shadow-fg)] bg-[var(--env-shadow-bg)] text-[var(--env-shadow-fg)] font-semibold';
  }
  return 'border-dashed border-[var(--env-shadow-border)] bg-[var(--env-shadow-bg)]/50 text-[var(--env-shadow-fg)] hover:border-[var(--env-shadow-fg)] hover:bg-[var(--env-shadow-bg)]';
}

function toneClasses(tone: 'ok' | 'warn' | 'err' | 'info' | 'idle', active: boolean): string {
  if (!active) {
    return 'border-border-base bg-surface-1 text-text-secondary hover:border-border-active hover:bg-surface-2 hover:text-text-primary';
  }
  switch (tone) {
    case 'ok':
      return 'border-bull-border bg-bull-bg text-bull font-semibold';
    case 'warn':
      return 'border-warn-border bg-warn-bg text-[var(--warn-text)] font-semibold';
    case 'err':
      return 'border-bear-border bg-bear-bg text-[var(--bear-text)] font-semibold';
    case 'info':
      return 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)] font-semibold';
    default:
      return 'border-border-active bg-surface-3 text-text-primary font-semibold';
  }
}

export function isOrderCurrentlyDisplayed(
  order: UnifiedOrderRow,
  activeSelectionKey: string | null,
  activeDisplayedTraceId?: string | null,
): boolean {
  if (activeSelectionKey !== null) {
    return order.id === activeSelectionKey;
  }
  // At latest candle (activeSelectionKey === null), Shadow orders are never the primary displayed position,
  // so keep them eligible for subtle dashed ghost lines and otherActiveCount.
  if (isShadowRow(order)) {
    return false;
  }
  if (!activeDisplayedTraceId || !order.trace_id) {
    return false;
  }
  return (
    order.trace_id === activeDisplayedTraceId ||
    order.trace_id.startsWith(activeDisplayedTraceId) ||
    activeDisplayedTraceId.startsWith(order.trace_id)
  );
}

export function classifyPairOrders(orders: UnifiedOrderRow[]): {
  activeOrders: UnifiedOrderRow[];
  closedOrders: UnifiedOrderRow[];
} {
  const realActive: UnifiedOrderRow[] = [];
  const shadowActive: UnifiedOrderRow[] = [];
  const seenShadowKey = new Set<string>();
  const closedList: UnifiedOrderRow[] = [];
  const seenClosedKey = new Set<string>();

  const sorted = [...orders].sort(
    (a, b) => (b.opened_at ?? 0) - (a.opened_at ?? 0) || a.id.localeCompare(b.id),
  );

  for (const o of sorted) {
    const group = normalizeOrderStatusGroup(o.status, o);
    if (o.environment === 'shadow') {
      const isClosed = o.closed_at !== null || group === 'closed';
      if (isClosed) {
        const key = `${o.strategy ?? ''}:${o.opened_at ?? ''}:${o.side ?? ''}:${o.entry ?? ''}:${o.closed_at ?? ''}`;
        if (!seenClosedKey.has(key)) {
          seenClosedKey.add(key);
          closedList.push(o);
        }
      } else {
        // Deduplicate account-switchover duplicates at the same strategy/bar/entry
        const key = `${o.strategy ?? ''}:${o.opened_at ?? ''}:${o.side ?? ''}:${o.entry ?? ''}`;
        if (!seenShadowKey.has(key)) {
          seenShadowKey.add(key);
          shadowActive.push(o);
        }
      }
      continue;
    }

    if (group === 'open' || group === 'pending') {
      realActive.push(o);
    } else if (group === 'closed') {
      const key = `${o.environment ?? ''}:${o.ticket ?? o.id}`;
      if (!seenClosedKey.has(key)) {
        seenClosedKey.add(key);
        closedList.push(o);
      }
    }
  }

  closedList.sort(
    (a, b) =>
      (b.closed_at ?? b.opened_at ?? 0) - (a.closed_at ?? a.opened_at ?? 0) ||
      a.id.localeCompare(b.id),
  );

  return {
    activeOrders: [...realActive, ...shadowActive],
    closedOrders: closedList,
  };
}

export function OrderQuickSwitcherBar({
  pair,
  latestClosedUtcIso,
  orders,
  totalPairOrdersCount,
  activeSelectionKey,
  activeDisplayedTraceId = null,
  pinnedExternalChip,
  showGhostLines,
  onToggleGhostLines,
  onSelectLatest,
  onSelectOrder,
  onClearPinned,
  onOpenAllPairOrders,
}: OrderQuickSwitcherBarProps) {
  const { mode: tzMode, activeTimeZone } = useTimezone();
  const rootRef = useRef<HTMLDivElement>(null);
  const pillsTrackRef = useRef<HTMLDivElement>(null);
  const latestMeasureRef = useRef<HTMLSpanElement>(null);
  const activeMeasureRefs = useRef<(HTMLSpanElement | null)[]>([]);
  const pinnedMeasureRef = useRef<HTMLSpanElement>(null);
  const overflowMeasureRefs = useRef<(HTMLSpanElement | null)[]>([]);

  const [popoverMode, setPopoverMode] = useState<PopoverMode>(null);
  const [closedWindow, setClosedWindow] = useState<ClosedWindow>('7d');
  const [closedType, setClosedType] = useState<ClosedTypeFilter>('all');

  const { activeOrders, closedOrders } = useMemo(() => classifyPairOrders(orders), [orders]);

  const [visibleCount, setVisibleCount] = useState<number>(activeOrders.length);

  const latestClosedDisplay = useMemo(
    () =>
      formatDateTime(latestClosedUtcIso, tzMode, {
        timeZone: activeTimeZone,
        fallback: latestClosedUtcIso,
      }),
    [activeTimeZone, latestClosedUtcIso, tzMode],
  );

  // Extract HH:MM short tag from latestClosedUtcIso in active timezone
  const latestTimeShort = useMemo(() => {
    const formatted = formatTimeOnly(latestClosedUtcIso, tzMode, {
      timeZone: activeTimeZone,
      fallback: '',
    });
    if (formatted) return formatted;
    const m = latestClosedUtcIso.match(/(\d{2}:\d{2})\s*UTC/);
    return m ? m[1] : null;
  }, [activeTimeZone, latestClosedUtcIso, tzMode]);

  const selectedActiveIdx = useMemo(() => {
    if (!activeSelectionKey) return -1;
    return activeOrders.findIndex((o) => o.id === activeSelectionKey);
  }, [activeOrders, activeSelectionKey]);

  const overflowDisplacedActive = useMemo(() => {
    if (selectedActiveIdx >= visibleCount) {
      return activeOrders[selectedActiveIdx] ?? null;
    }
    return null;
  }, [activeOrders, selectedActiveIdx, visibleCount]);

  const activePinnedChip = useMemo<PinnedExternalChip | null>(() => {
    if (pinnedExternalChip) return pinnedExternalChip;
    if (overflowDisplacedActive) {
      return {
        key: overflowDisplacedActive.id,
        label: formatPillLabel(overflowDisplacedActive, tzMode, activeTimeZone),
        tone: orderChipTone(overflowDisplacedActive),
        isShadow: isShadowRow(overflowDisplacedActive),
      };
    }
    return null;
  }, [activeTimeZone, overflowDisplacedActive, pinnedExternalChip, tzMode]);

  const recomputeFit = useCallback(() => {
    const track = pillsTrackRef.current;
    if (!track) return;
    const trackWidth = track.clientWidth;
    if (trackWidth <= 0) return;

    const latestW = latestMeasureRef.current?.offsetWidth ?? 110;
    const pinnedW = pinnedMeasureRef.current?.offsetWidth ?? 160;
    const n = activeOrders.length;
    if (n === 0) {
      setVisibleCount(0);
      return;
    }

    let chosen = 0;
    for (let k = n; k >= 0; k -= 1) {
      let used = latestW;
      for (let i = 0; i < k; i += 1) {
        const w = activeMeasureRefs.current[i]?.offsetWidth ?? 150;
        used += GAP_PX + w;
      }
      const needsOverflow = k < n;
      const needsPinned =
        pinnedExternalChip !== null || (selectedActiveIdx >= 0 && selectedActiveIdx >= k);
      if (needsPinned) {
        used += GAP_PX + pinnedW;
      }
      if (needsOverflow) {
        const overflowW = overflowMeasureRefs.current[n - k]?.offsetWidth ?? 110;
        used += GAP_PX + overflowW;
      }
      if (used <= trackWidth - SAFETY_PX) {
        chosen = k;
        break;
      }
    }
    setVisibleCount((prev) => (prev === chosen ? prev : chosen));
  }, [activeOrders.length, pinnedExternalChip, selectedActiveIdx]);

  useLayoutEffect(() => {
    recomputeFit();
  }, [recomputeFit, orders, activePinnedChip]);

  useEffect(() => {
    const track = pillsTrackRef.current;
    if (!track || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => {
      recomputeFit();
    });
    ro.observe(track);
    return () => ro.disconnect();
  }, [recomputeFit]);

  // Close popovers on outside click or Escape key
  useEffect(() => {
    if (!popoverMode) return;
    const onPointerDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setPopoverMode(null);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setPopoverMode(null);
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [popoverMode]);

  // Close overflow popover automatically if viewport grows enough to fit all pills
  useEffect(() => {
    if (popoverMode === 'overflow' && visibleCount >= activeOrders.length) {
      setPopoverMode(null);
    }
  }, [popoverMode, visibleCount, activeOrders.length]);

  const referenceNowSec = useMemo(() => {
    const now = Math.floor(Date.now() / 1000);
    const newestOrderTs = closedOrders.reduce(
      (maxTs, o) => Math.max(maxTs, o.closed_at ?? o.opened_at ?? 0),
      0,
    );
    // Use real wall clock, unless test/demo orders are stamped slightly ahead
    return Math.max(now, newestOrderTs);
  }, [closedOrders]);

  const filterClosedByWindow = useCallback(
    (win: ClosedWindow) => {
      const span = win === '24h' ? 86400 : win === '7d' ? 7 * 86400 : 30 * 86400;
      const cutoff = referenceNowSec - span;
      return closedOrders.filter((o) => (o.closed_at ?? o.opened_at ?? 0) >= cutoff);
    },
    [closedOrders, referenceNowSec],
  );

  const closed7dCount = useMemo(() => filterClosedByWindow('7d').length, [filterClosedByWindow]);

  const visibleClosedRows = useMemo(() => {
    return filterClosedByWindow(closedWindow)
      .filter((o) => {
        if (closedType === 'real') return o.environment !== 'shadow';
        if (closedType === 'shadow') return o.environment === 'shadow';
        return true;
      })
      .slice(0, 10);
  }, [filterClosedByWindow, closedWindow, closedType]);

  const otherActiveCount = useMemo(() => {
    const others = activeOrders.filter(
      (o) =>
        !isOrderCurrentlyDisplayed(o, activeSelectionKey, activeDisplayedTraceId) &&
        typeof o.entry === 'number',
    );
    return Math.min(4, others.length);
  }, [activeDisplayedTraceId, activeOrders, activeSelectionKey]);

  const overflowOrders = useMemo(
    () => activeOrders.slice(visibleCount),
    [activeOrders, visibleCount],
  );

  if (
    activeOrders.length === 0 &&
    closedOrders.length === 0 &&
    !activeSelectionKey &&
    !pinnedExternalChip
  ) {
    return null;
  }

  const isLatestActive = activeSelectionKey === null;

  return (
    <div
      ref={rootRef}
      aria-label={`Thanh chuyển nhanh lệnh đang chạy và lịch sử ${pair.display}`}
      className="relative scroll-mt-44 scroll-mb-24 rounded-lg border border-border-base bg-surface-2/55 p-2 text-xs md:scroll-mt-20 md:scroll-mb-4 [&_button]:scroll-mt-44 [&_button]:scroll-mb-24 md:[&_button]:scroll-mt-20 md:[&_button]:scroll-mb-4"
    >
      {/* Hidden offscreen measurer matching real responsive pill dimensions without expanding page width */}
      <div
        aria-hidden="true"
        className="pointer-events-none invisible fixed left-0 top-0 flex h-px w-px items-center gap-1.5 overflow-hidden whitespace-nowrap text-xs"
      >
        <span
          ref={latestMeasureRef}
          className="inline-flex min-h-[30px] shrink-0 items-center gap-1 rounded-full border px-2.5 py-1 font-semibold"
        >
          <span>● Mới nhất</span>
          {latestTimeShort && (
            <span className="hidden font-mono sm:inline">· {latestTimeShort}</span>
          )}
        </span>
        {activeOrders.map((o, idx) => (
          <span
            key={`m-${o.id}`}
            ref={(el) => {
              activeMeasureRefs.current[idx] = el;
            }}
            className="inline-flex min-h-[30px] shrink-0 items-center rounded-full border px-2.5 py-1 font-mono text-[11px] font-semibold"
          >
            {formatPillLabel(o, tzMode, activeTimeZone)}
          </span>
        ))}
        <span
          ref={pinnedMeasureRef}
          className="inline-flex min-h-[30px] min-w-[76px] max-w-[165px] shrink items-center gap-1 rounded-full border px-2.5 py-1 text-[11px] font-semibold sm:max-w-[230px]"
        >
          <Pin size={11} />
          <span className="truncate">{activePinnedChip?.label ?? '📌 Đang xem bản ghi cũ'}</span>
          <X size={11} />
        </span>
        {activeOrders.map((_, idx) => {
          const rem = idx + 1;
          return (
            <span
              key={`mo-${rem}`}
              ref={(el) => {
                overflowMeasureRefs.current[rem] = el;
              }}
              className="inline-flex min-h-[30px] shrink-0 items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-semibold"
            >
              <span>
                +{rem}
                <span className="hidden sm:inline"> đang chạy</span>
              </span>
              <ChevronDown size={12} />
            </span>
          );
        })}
      </div>

      {/* Main Responsive 2-Row (< xl) / 1-Row (>= xl) Bar */}
      <div className="flex flex-col gap-2 xl:flex-row xl:items-center xl:justify-between">
        {/* Row 1 (< xl) / Left Track (>= xl): Dynamically fitted active pills */}
        <div
          ref={pillsTrackRef}
          className="flex min-w-0 flex-1 items-center gap-1.5 overflow-hidden"
        >
          <button
            type="button"
            onClick={() => {
              setPopoverMode(null);
              onSelectLatest();
            }}
            aria-pressed={isLatestActive}
            title={`Quay về nến đóng gần nhất (${latestClosedDisplay})`}
            className={`inline-flex min-h-[30px] shrink-0 items-center gap-1 rounded-full border px-2.5 py-1 text-xs transition-colors ${
              isLatestActive
                ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] font-semibold text-[var(--env-demo-fg)]'
                : 'border-border-base bg-surface-1 text-text-secondary hover:border-border-active hover:text-text-primary'
            }`}
          >
            <span>● Mới nhất</span>
            {latestTimeShort && (
              <span className="hidden font-mono sm:inline">· {latestTimeShort}</span>
            )}
          </button>

          {activeOrders.slice(0, visibleCount).map((order) => {
            const isSelected = order.id === activeSelectionKey;
            const isShadow = isShadowRow(order);
            const tone = orderChipTone(order);
            return (
              <button
                key={order.id}
                type="button"
                onClick={() => {
                  setPopoverMode(null);
                  onSelectOrder(order);
                }}
                aria-pressed={isSelected}
                className={`inline-flex min-h-[30px] shrink-0 items-center rounded-full border px-2.5 py-1 font-mono text-[11px] tabular-nums transition-colors ${
                  isShadow ? shadowPillClasses(isSelected) : toneClasses(tone, isSelected)
                }`}
              >
                {formatPillLabel(order, tzMode, activeTimeZone)}
              </button>
            );
          })}

          {activePinnedChip && (
            <span
              className={`inline-flex min-h-[30px] min-w-[76px] max-w-[165px] shrink items-center gap-1 rounded-full border px-2.5 py-1 text-[11px] sm:max-w-[230px] ${
                activePinnedChip.isShadow
                  ? shadowPillClasses(true)
                  : toneClasses(activePinnedChip.tone, true)
              }`}
              title={activePinnedChip.label}
            >
              <Pin size={11} className="shrink-0" aria-hidden="true" />
              <span className="truncate font-mono">{activePinnedChip.label}</span>
              <button
                type="button"
                aria-label="Bỏ ghim bản ghi đang xem"
                onClick={() => {
                  setPopoverMode(null);
                  onClearPinned();
                }}
                className="ml-0.5 inline-flex size-4 shrink-0 items-center justify-center rounded-full hover:bg-surface-1/60"
              >
                <X size={11} aria-hidden="true" />
              </button>
            </span>
          )}

          {overflowOrders.length > 0 && (
            <button
              type="button"
              onClick={() => setPopoverMode((prev) => (prev === 'overflow' ? null : 'overflow'))}
              aria-expanded={popoverMode === 'overflow'}
              className={`inline-flex min-h-[30px] shrink-0 items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-semibold transition-colors ${
                popoverMode === 'overflow'
                  ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)]'
                  : 'border-border-base bg-surface-1 text-text-primary hover:border-border-active hover:bg-surface-3'
              }`}
            >
              <span>
                +{overflowOrders.length}
                <span className="hidden sm:inline"> đang chạy</span>
              </span>
              <ChevronDown size={12} aria-hidden="true" />
            </button>
          )}
        </div>

        {/* Row 2 (< xl) / Right Controls (>= xl): Ghost Entry Toggle + Closed Popover */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-1.5 xl:shrink-0 xl:justify-end xl:border-t-0 xl:pt-0">
          {otherActiveCount > 0 ? (
            <label
              title="Chỉ vẽ 1 đường ENTRY chấm mờ của tối đa 4 lệnh đang chạy khác (không vẽ lệnh đã đóng, không đè trục giá phải)"
              className="inline-flex min-h-[30px] cursor-pointer select-none items-center gap-1.5 rounded-md px-1.5 text-xs text-text-secondary hover:text-text-primary"
            >
              <input
                type="checkbox"
                checked={showGhostLines}
                onChange={(e) => onToggleGhostLines(e.target.checked)}
                className="size-3.5 cursor-pointer accent-[var(--accent-info)]"
              />
              <Eye size={12} className="text-text-muted" aria-hidden="true" />
              <span>Vạch mờ đang chạy ({otherActiveCount})</span>
            </label>
          ) : (
            <span className="text-[11px] text-text-muted xl:hidden">{pair.display}</span>
          )}

          <div className="flex items-center gap-1.5">
            {!isLatestActive && (
              <button
                type="button"
                onClick={() => {
                  setPopoverMode(null);
                  onSelectLatest();
                }}
                className="inline-flex min-h-[30px] items-center gap-1 rounded-md border border-border-base bg-surface-1 px-2 text-[11px] font-semibold text-text-primary hover:border-border-active hover:bg-surface-3 sm:hidden"
              >
                <RotateCcw size={11} aria-hidden="true" />
                <span>Mới nhất</span>
              </button>
            )}
            <button
              type="button"
              onClick={() => setPopoverMode((prev) => (prev === 'closed' ? null : 'closed'))}
              aria-expanded={popoverMode === 'closed'}
              className={`inline-flex min-h-[30px] items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-semibold transition-colors ${
                popoverMode === 'closed'
                  ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)]'
                  : 'border-border-base bg-surface-1 text-text-secondary hover:border-border-active hover:bg-surface-2 hover:text-text-primary'
              }`}
            >
              <History size={12} aria-hidden="true" />
              <span className="hidden sm:inline">Đã đóng gần đây ({closed7dCount})</span>
              <span className="sm:hidden">Đã đóng ({closed7dCount})</span>
              <ChevronDown size={12} aria-hidden="true" />
            </button>
          </div>
        </div>
      </div>

      {/* Responsive Popover (Full-width flow below bar on <640px, anchored floating menu on >=640px) */}
      {popoverMode === 'overflow' && overflowOrders.length > 0 && (
        <div
          role="dialog"
          aria-label="Danh sách lệnh đang chạy khác"
          className="mt-2 w-full rounded-xl border border-border-base bg-surface-1 p-3 shadow-xl sm:absolute sm:right-0 sm:top-full sm:z-30 sm:mt-1.5 sm:w-[490px] sm:max-w-full"
        >
          <div className="mb-2 flex items-center justify-between gap-2 border-b border-border-subtle pb-2">
            <span className="font-semibold text-text-primary">
              Lệnh đang chạy khác trên {pair.display} ({overflowOrders.length})
            </span>
            <button
              type="button"
              aria-label="Đóng danh sách đang chạy"
              onClick={() => setPopoverMode(null)}
              className="rounded p-1 text-text-muted hover:bg-surface-2 hover:text-text-primary"
            >
              <X size={13} aria-hidden="true" />
            </button>
          </div>
          <div className="flex max-h-[260px] flex-col gap-1.5 overflow-y-auto">
            {overflowOrders.map((order) => {
              const isSelected = order.id === activeSelectionKey;
              const { value: rVal, isFloating } = resolveOrderLiveR(order);
              return (
                <button
                  key={order.id}
                  type="button"
                  onClick={() => {
                    setPopoverMode(null);
                    onSelectOrder(order);
                  }}
                  className={`flex w-full flex-wrap items-center justify-between gap-2 rounded-lg border px-2.5 py-2 text-left transition-colors ${
                    isSelected
                      ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)]'
                      : 'border-border-subtle bg-surface-2/60 hover:border-border-active hover:bg-surface-2'
                  }`}
                >
                  <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                    <span
                      className={`rounded border px-1.5 py-0.5 font-mono text-[11px] font-semibold ${
                        isShadowRow(order)
                          ? 'border-dashed border-[var(--env-shadow-border)] bg-[var(--env-shadow-bg)] text-[var(--env-shadow-fg)]'
                          : 'border-border-base bg-surface-1 text-text-primary'
                      }`}
                    >
                      {orderEnvShortLabel(order)}
                    </span>
                    {!isShadowRow(order) && (
                      <span className="font-mono font-semibold text-text-primary">
                        #{order.ticket ?? order.id.slice(0, 8)}
                      </span>
                    )}
                    <span className="font-mono text-text-muted">
                      {formatShortUtcTime(order.opened_at, tzMode, activeTimeZone)}
                    </span>
                    <span className="text-text-secondary">
                      {shortStrategyName(order.strategy)} · {(order.side ?? '—').toUpperCase()} @{' '}
                      {formatPairPrice(order.entry, pair.decimals)}
                    </span>
                  </div>
                  {rVal !== null && (
                    <span
                      className={`font-mono font-semibold tabular-nums ${
                        rVal >= 0 ? 'text-bull' : 'text-[var(--bear-text)]'
                      }`}
                    >
                      {isFloating ? 'Tạm ' : ''}
                      {rVal > 0 ? '+' : ''}
                      {rVal.toFixed(2)}R
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        </div>
      )}

      {popoverMode === 'closed' && (
        <div
          role="dialog"
          aria-label="Danh sách lệnh đã đóng gần đây"
          className="mt-2 w-full rounded-xl border border-border-base bg-surface-1 p-3 shadow-xl sm:absolute sm:right-0 sm:top-full sm:z-30 sm:mt-1.5 sm:w-[540px] sm:max-w-full"
        >
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-2">
            <div className="flex flex-wrap items-center gap-1.5">
              {(
                [
                  { k: '24h', label: '24h' },
                  { k: '7d', label: '7 ngày' },
                  { k: '30d', label: '30 ngày' },
                ] as { k: ClosedWindow; label: string }[]
              ).map((w) => (
                <button
                  key={w.k}
                  type="button"
                  onClick={() => setClosedWindow(w.k)}
                  className={`rounded border px-2 py-0.5 text-[11px] font-semibold transition-colors ${
                    closedWindow === w.k
                      ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)]'
                      : 'border-border-base bg-surface-2 text-text-secondary hover:text-text-primary'
                  }`}
                >
                  {w.label}
                </button>
              ))}
              <span className="text-text-muted">|</span>
              {(
                [
                  { k: 'all', label: 'Tất cả' },
                  { k: 'real', label: 'Lệnh Thật' },
                  { k: 'shadow', label: 'Shadow' },
                ] as { k: ClosedTypeFilter; label: string }[]
              ).map((tp) => (
                <button
                  key={tp.k}
                  type="button"
                  onClick={() => setClosedType(tp.k)}
                  className={`rounded border px-2 py-0.5 text-[11px] font-semibold transition-colors ${
                    closedType === tp.k
                      ? 'border-bull-border bg-bull-bg text-bull'
                      : 'border-border-base bg-surface-2 text-text-secondary hover:text-text-primary'
                  }`}
                >
                  {tp.label}
                </button>
              ))}
            </div>
            <button
              type="button"
              aria-label="Đóng danh sách đã đóng"
              onClick={() => setPopoverMode(null)}
              className="rounded p-1 text-text-muted hover:bg-surface-2 hover:text-text-primary"
            >
              <X size={13} aria-hidden="true" />
            </button>
          </div>

          <div className="flex max-h-[260px] flex-col gap-1.5 overflow-y-auto">
            {visibleClosedRows.length === 0 ? (
              <div className="rounded-lg border border-border-subtle bg-surface-2/40 px-3 py-4 text-center text-xs text-text-muted">
                Không có lệnh đã đóng nào khớp bộ lọc trong cửa sổ {closedWindow}.
              </div>
            ) : (
              visibleClosedRows.map((order) => {
                const isSelected = order.id === activeSelectionKey;
                const { value: rVal } = resolveOrderLiveR(order);
                return (
                  <button
                    key={order.id}
                    type="button"
                    onClick={() => {
                      setPopoverMode(null);
                      onSelectOrder(order);
                    }}
                    className={`flex w-full flex-wrap items-center justify-between gap-2 rounded-lg border px-2.5 py-2 text-left transition-colors ${
                      isSelected
                        ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)]'
                        : 'border-border-subtle bg-surface-2/60 hover:border-border-active hover:bg-surface-2'
                    }`}
                  >
                    <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                      <span
                        className={`rounded border px-1.5 py-0.5 font-mono text-[11px] font-semibold ${
                          isShadowRow(order)
                            ? 'border-dashed border-[var(--env-shadow-border)] bg-[var(--env-shadow-bg)] text-[var(--env-shadow-fg)]'
                            : 'border-bull-border bg-bull-bg text-bull'
                        }`}
                      >
                        {orderEnvShortLabel(order)}
                      </span>
                      {!isShadowRow(order) && (
                        <span className="font-mono font-semibold text-text-primary">
                          #{order.ticket ?? order.id.slice(0, 8)}
                        </span>
                      )}
                      <span className="font-mono text-text-muted">
                        {formatOrderTimestamp(
                          order.closed_at ?? order.opened_at,
                          tzMode,
                          activeTimeZone,
                        )}
                      </span>
                      <span className="text-text-secondary">
                        {shortStrategyName(order.strategy)} · {(order.side ?? '—').toUpperCase()} @{' '}
                        {formatPairPrice(order.entry, pair.decimals)}
                      </span>
                    </div>
                    <span
                      className={`font-mono font-semibold tabular-nums ${
                        rVal === null
                          ? 'text-text-muted'
                          : rVal >= 0
                            ? 'text-bull'
                            : 'text-[var(--bear-text)]'
                      }`}
                    >
                      {rVal !== null ? `${rVal > 0 ? '+' : ''}${rVal.toFixed(2)}R` : 'Đã đóng'}
                    </span>
                  </button>
                );
              })
            )}
          </div>

          <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-2 text-[11px]">
            <span className="text-text-muted">
              Hiển thị tối đa 10 lệnh gần nhất ({closedOrders.length}/
              {Math.max(totalPairOrdersCount, orders.length)} bản ghi đã tải)
            </span>
            {onOpenAllPairOrders && (
              <button
                type="button"
                onClick={() => {
                  setPopoverMode(null);
                  onOpenAllPairOrders();
                }}
                className="font-semibold text-[var(--accent-info)] hover:underline"
              >
                Xem toàn bộ tại Sổ lệnh &amp; Lịch sử →
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
