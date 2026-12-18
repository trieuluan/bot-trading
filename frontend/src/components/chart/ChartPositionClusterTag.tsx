import { ChevronDown, ChevronUp, Lock, X } from 'lucide-react';
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { formatPairPrice } from '../../lib/brain-data';
import { formatAccountMoney, type LiveChartTick } from '../../lib/c7-api';
import type { UnifiedPair } from '../../lib/shell-config';
import type { UnifiedOrderRow } from '../../types/brain';
import { shortStrategyName } from './OrderQuickSwitcherBar';

export interface LiveOrderMetrics {
  order: UnifiedOrderRow;
  env: 'live' | 'demo' | 'paper' | 'shadow';
  isShadow: boolean;
  pnlMoney: number | null;
  pnlR: number | null;
  riskAmount: number | null;
  closePrice: number | null;
  currency: 'USDT' | 'USD';
}

export function computeLiveOrderMetrics(
  order: UnifiedOrderRow,
  pair: UnifiedPair,
  liveTick: LiveChartTick | null,
): LiveOrderMetrics {
  const rawEnv = (order.environment ?? 'paper').toLowerCase();
  const env: LiveOrderMetrics['env'] =
    rawEnv === 'live' || rawEnv === 'demo' || rawEnv === 'shadow' ? rawEnv : 'paper';
  const isShadow = env === 'shadow';
  const currency: 'USDT' | 'USD' = pair.market === 'futures' ? 'USDT' : 'USD';
  const side = order.side === 'long' ? 'long' : 'short';
  const dir = side === 'long' ? 1 : -1;

  let closePrice: number | null =
    typeof order.current_price === 'number' && Number.isFinite(order.current_price)
      ? order.current_price
      : null;

  if (liveTick && liveTick.symbol === pair.symbol) {
    if (side === 'short') {
      const ask =
        typeof liveTick.ask === 'number' && Number.isFinite(liveTick.ask)
          ? liveTick.ask
          : typeof liveTick.price === 'number' && typeof liveTick.spread === 'number'
            ? liveTick.price + liveTick.spread
            : liveTick.price;
      if (typeof ask === 'number' && Number.isFinite(ask)) closePrice = ask;
    } else {
      const bid =
        typeof liveTick.bid === 'number' && Number.isFinite(liveTick.bid)
          ? liveTick.bid
          : liveTick.price;
      if (typeof bid === 'number' && Number.isFinite(bid)) closePrice = bid;
    }
  }

  const riskAmount =
    !isShadow && typeof order.risk_amount === 'number' && Number.isFinite(order.risk_amount)
      ? order.risk_amount
      : null;

  let pnlMoney: number | null =
    !isShadow && typeof order.floating_pnl === 'number' && Number.isFinite(order.floating_pnl)
      ? order.floating_pnl
      : null;
  let pnlR: number | null =
    typeof order.floating_r === 'number' && Number.isFinite(order.floating_r)
      ? order.floating_r
      : null;

  if (closePrice !== null && typeof order.entry === 'number' && Number.isFinite(order.entry)) {
    if (!isShadow && typeof order.usd_per_price_unit === 'number' && order.usd_per_price_unit > 0) {
      const comm = typeof order.commission === 'number' ? order.commission : 0;
      const swap = typeof order.swap === 'number' ? order.swap : 0;
      pnlMoney = dir * (closePrice - order.entry) * order.usd_per_price_unit + comm + swap;
      if (riskAmount && riskAmount > 0) {
        pnlR = pnlMoney / riskAmount;
      }
    } else if (typeof order.stop === 'number' && Math.abs(order.entry - order.stop) > 0) {
      const grossR = (dir * (closePrice - order.entry)) / Math.abs(order.entry - order.stop);
      pnlR = isShadow ? grossR - (order.cost_to_risk_r ?? 0) : grossR;
      if (!isShadow && riskAmount && riskAmount > 0) {
        pnlMoney = pnlR * riskAmount;
      }
    }
  }

  return {
    order,
    env,
    isShadow,
    pnlMoney,
    pnlR,
    riskAmount,
    closePrice,
    currency,
  };
}

export function fmtR(r: number | null): string {
  if (r === null || !Number.isFinite(r)) return '';
  return `${r > 0 ? '+' : r < 0 ? '-' : ''}${Math.abs(r).toFixed(2)}R`;
}

function envPillStyle(env: LiveOrderMetrics['env']): string {
  if (env === 'live') return 'border-bear-border bg-bear-bg text-[var(--bear-text)]';
  if (env === 'demo')
    return 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)]';
  if (env === 'shadow') return 'border-dashed border-border-base bg-surface-2 text-text-secondary';
  return 'border-warn-border bg-warn-bg text-[var(--warn-text)]';
}

interface ChartPositionClusterTagProps {
  pair: UnifiedPair;
  members: LiveOrderMetrics[];
  displayY: number;
  column: number;
  selectedOrderId: string | null;
  onSelectOrder?: (order: UnifiedOrderRow) => void;
}

interface FloatingPopoverPos {
  left: number;
  top?: number;
  bottom?: number;
  maxBodyHeight: number;
}

export function ChartPositionClusterTag({
  pair,
  members,
  displayY,
  column,
  selectedOrderId,
  onSelectOrder,
}: ChartPositionClusterTagProps) {
  const [open, setOpen] = useState(false);
  const [popoverPos, setPopoverPos] = useState<FloatingPopoverPos | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);

  const updatePopoverPos = useCallback(() => {
    const btn = triggerRef.current;
    if (!btn) return;
    const rect = btn.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const popWidth = Math.min(330, Math.max(240, vw - 24));
    const left = Math.max(12, Math.min(rect.left, vw - popWidth - 12));
    const spaceBelow = vh - rect.bottom - 12;
    const spaceAbove = rect.top - 12;
    const flipUp = spaceBelow < 260 && spaceAbove > spaceBelow;

    if (flipUp) {
      const avail = Math.max(140, Math.min(320, spaceAbove - 6));
      setPopoverPos({
        left,
        bottom: Math.max(12, vh - rect.top + 6),
        maxBodyHeight: Math.max(96, avail - 44),
      });
    } else {
      const avail = Math.max(140, Math.min(320, spaceBelow - 6));
      setPopoverPos({
        left,
        top: Math.max(12, rect.bottom + 6),
        maxBodyHeight: Math.max(96, avail - 44),
      });
    }
  }, []);

  useLayoutEffect(() => {
    if (!open) {
      setPopoverPos(null);
      return;
    }
    updatePopoverPos();
  }, [open, displayY, column, members.length, updatePopoverPos]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (
        rootRef.current &&
        !rootRef.current.contains(target) &&
        (!popoverRef.current || !popoverRef.current.contains(target))
      ) {
        setOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    window.addEventListener('mousedown', onDown);
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('scroll', updatePopoverPos, true);
    window.addEventListener('resize', updatePopoverPos);
    return () => {
      window.removeEventListener('mousedown', onDown);
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('scroll', updatePopoverPos, true);
      window.removeEventListener('resize', updatePopoverPos);
    };
  }, [open, updatePopoverPos]);

  if (members.length === 0) return null;

  const primary = members[0];
  const isCluster = members.length > 1;
  const hasSelected = members.some((m) => m.order.id === selectedOrderId);

  const realMembers = members.filter((m) => !m.isShadow);
  const realMoneySum =
    realMembers.length > 0 && realMembers.every((m) => m.pnlMoney !== null)
      ? realMembers.reduce((acc, m) => acc + (m.pnlMoney ?? 0), 0)
      : null;
  const rMembers = members.filter((m) => m.pnlR !== null);
  const sumR = rMembers.length > 0 ? rMembers.reduce((acc, m) => acc + (m.pnlR ?? 0), 0) : null;

  const isPositive = realMoneySum !== null ? realMoneySum >= 0 : sumR !== null ? sumR >= 0 : true;
  const currency = pair.market === 'futures' ? 'USDT' : 'USD';

  const longCnt = members.filter((m) => m.order.side === 'long').length;
  const shortCnt = members.filter((m) => m.order.side === 'short').length;
  const clusterSideLabel =
    longCnt > 0 && shortCnt > 0
      ? `LONG ${longCnt} / SHORT ${shortCnt}`
      : longCnt > 0
        ? `LONG ${longCnt}`
        : `SHORT ${shortCnt}`;

  const singleSizeLabel =
    !primary.isShadow && typeof primary.order.size === 'number'
      ? pair.market === 'futures'
        ? `${Number(primary.order.size.toFixed(3))} ${pair.symbol.split('_')[0]}`
        : `${primary.order.size.toFixed(2)} lot`
      : shortStrategyName(primary.order.strategy);

  const pnlLine = isCluster
    ? [
        realMoneySum !== null ? formatAccountMoney(realMoneySum, currency, { signed: true }) : null,
        sumR !== null ? `(${fmtR(sumR)})` : null,
      ]
        .filter(Boolean)
        .join(' ')
    : [
        !primary.isShadow && primary.pnlMoney !== null
          ? formatAccountMoney(primary.pnlMoney, currency, { signed: true })
          : null,
        primary.pnlR !== null
          ? primary.isShadow
            ? fmtR(primary.pnlR)
            : `(${fmtR(primary.pnlR)})`
          : null,
      ]
        .filter(Boolean)
        .join(' ');

  return (
    <div
      ref={rootRef}
      style={{
        top: Math.max(8, displayY - 19),
        left: 10 + column * 235,
      }}
      className="pointer-events-auto absolute z-20"
    >
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className={`flex h-[38px] max-w-[260px] max-[520px]:max-w-[95px] max-[520px]:gap-1 max-[520px]:px-1.5 items-center gap-2 rounded-lg border bg-surface-1/92 px-2.5 py-1 text-left shadow-md backdrop-blur-xs transition-colors hover:bg-surface-2 ${
          hasSelected
            ? 'border-[var(--env-demo-fg)] ring-1 ring-[var(--env-demo-fg)]/35'
            : primary.isShadow && !isCluster
              ? 'border-dashed border-border-active'
              : isPositive
                ? 'border-bull-border'
                : 'border-bear-border'
        }`}
      >
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5 text-xs leading-tight whitespace-nowrap">
            {isCluster ? (
              <span className="font-semibold text-text-primary">
                {members.length} vị thế · {clusterSideLabel}
              </span>
            ) : (
              <>
                <span
                  className={`inline-flex items-center gap-1 rounded border px-1 py-0.5 font-mono text-xs font-semibold leading-none ${envPillStyle(primary.env)}`}
                >
                  {primary.env === 'live' && <Lock size={10} aria-hidden="true" />}
                  {primary.env.toUpperCase()}
                </span>
                <span className="font-mono font-semibold text-text-primary uppercase">
                  {primary.order.side}
                </span>
                <span className="truncate font-mono text-text-muted">{singleSizeLabel}</span>
              </>
            )}
          </div>

          <div
            className={`mt-0.5 truncate font-mono text-xs font-bold leading-tight tabular-nums ${
              pnlLine ? (isPositive ? 'text-bull' : 'text-[var(--bear-text)]') : 'text-text-muted'
            }`}
          >
            {pnlLine || 'Chờ giá live'}
          </div>
        </div>

        <span className="shrink-0 text-text-muted max-[520px]:hidden" aria-hidden="true">
          {open ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
        </span>
      </button>

      {open &&
        popoverPos &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            ref={popoverRef}
            role="dialog"
            aria-label="Chi tiết vị thế trên biểu đồ"
            style={{
              position: 'fixed',
              left: popoverPos.left,
              top: popoverPos.top,
              bottom: popoverPos.bottom,
              zIndex: 45,
            }}
            className="pointer-events-auto w-[330px] max-w-[calc(100vw-24px)] rounded-xl border border-border-active bg-surface-1 p-2.5 text-xs shadow-2xl"
          >
            <div className="mb-2 flex items-center justify-between border-b border-border-subtle pb-1.5">
              <span className="font-semibold text-text-primary">
                {isCluster ? `${members.length} VỊ THẾ GẦN NHAU` : 'CHI TIẾT VỊ THẾ'}
              </span>
              <button
                type="button"
                onClick={() => setOpen(false)}
                aria-label="Đóng chi tiết"
                className="rounded p-0.5 text-text-muted hover:bg-surface-2 hover:text-text-primary"
              >
                <X size={13} />
              </button>
            </div>

            <div
              style={{ maxHeight: popoverPos.maxBodyHeight }}
              className="flex flex-col gap-2 overflow-y-auto"
            >
              {members.map((m) => {
                const o = m.order;
                const isSelected = o.id === selectedOrderId;
                const tpDist =
                  typeof o.entry === 'number' &&
                  typeof o.stop === 'number' &&
                  typeof o.target === 'number' &&
                  Math.abs(o.entry - o.stop) > 0
                    ? Math.abs(o.target - o.entry) / Math.abs(o.entry - o.stop)
                    : null;
                const pos =
                  m.pnlMoney !== null ? m.pnlMoney >= 0 : m.pnlR !== null ? m.pnlR >= 0 : true;
                return (
                  <div
                    key={o.id}
                    className={`rounded-lg border p-2 ${
                      isSelected
                        ? 'border-[var(--env-demo-border)] bg-surface-2/80'
                        : 'border-border-subtle bg-surface-2/40'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span
                          className={`rounded border px-1.5 py-0.5 font-mono text-xs font-semibold ${envPillStyle(m.env)}`}
                        >
                          {m.env.toUpperCase()}
                        </span>
                        <span className="font-semibold text-text-primary">
                          {shortStrategyName(o.strategy)}
                        </span>
                        <span className="font-mono text-text-muted uppercase">{o.side}</span>
                      </div>
                      <span
                        className={`font-mono font-bold tabular-nums ${
                          pos ? 'text-bull' : 'text-[var(--bear-text)]'
                        }`}
                      >
                        {!m.isShadow && m.pnlMoney !== null
                          ? `${formatAccountMoney(m.pnlMoney, m.currency, { signed: true })} `
                          : ''}
                        {m.pnlR !== null ? `(${fmtR(m.pnlR)})` : ''}
                      </span>
                    </div>

                    <div className="mt-1.5 grid grid-cols-2 gap-x-2 gap-y-0.5 font-mono text-xs text-text-muted tabular-nums">
                      <span>Entry: {formatPairPrice(o.entry, pair.decimals)}</span>
                      <span>
                        SL: {formatPairPrice(o.stop, pair.decimals)}
                        {!m.isShadow && m.riskAmount
                          ? ` (-${formatAccountMoney(m.riskAmount, m.currency)})`
                          : ''}
                      </span>
                      <span>
                        TP:{' '}
                        {o.target !== null
                          ? `${formatPairPrice(o.target, pair.decimals)}${tpDist ? ` (1:${tpDist.toFixed(2)})` : ''}`
                          : 'Kênh 10 nến'}
                      </span>
                      {!m.isShadow ? (
                        <span>
                          Phí:{' '}
                          {typeof o.commission === 'number'
                            ? formatAccountMoney(o.commission, m.currency, { signed: true })
                            : '—'}
                          {typeof o.swap === 'number' && Math.abs(o.swap) > 0
                            ? ` · Swap ${formatAccountMoney(o.swap, m.currency, { signed: true })}`
                            : ''}
                        </span>
                      ) : (
                        <span>Mô phỏng (không tính tiền)</span>
                      )}
                    </div>

                    {onSelectOrder && !isSelected && (
                      <button
                        type="button"
                        onClick={() => {
                          onSelectOrder(o);
                          setOpen(false);
                        }}
                        className="mt-1.5 rounded border border-border-base bg-surface-1 px-2 py-0.5 text-xs font-semibold text-[var(--env-demo-fg)] hover:border-border-active"
                      >
                        Xem trên chart &amp; Bot Brain
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          </div>,
          document.body,
        )}
    </div>
  );
}
