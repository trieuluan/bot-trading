import { useEffect, useState } from 'react';
import {
  ArrowDownRight,
  ArrowUpRight,
  CandlestickChart,
  CheckCircle2,
  Clock,
  Eye,
  Lock,
  X,
  XCircle,
} from 'lucide-react';
import { Drawer } from '../Drawer';
import { EnvironmentBadge } from '../shell/EnvironmentBadge';
import { fetchBrainTraceDetail, fetchUnifiedOrderCandles, formatAccountMoney } from '../../lib/c7-api';
import { extractSetupQuality } from '../../lib/setup-quality';
import {
  formatOrderTimestamp,
  formatPriceValue,
  formatUsdSigned,
  getDemoReplayCandles,
  isReadOnlyLiveOrder,
  normalizeOrderStatusGroup,
} from '../../lib/f4-data';
import { formatTimeOnly } from '../../lib/timezone';
import { useTimezone } from '../../lib/timezone-context';
import type { Baseline2ROutcome, BrainSensorSnapshot, UnifiedOrderRow } from '../../types/brain';
import type { Candle } from '../../types/trading';

interface OrderReplayDrawerProps {
  order: UnifiedOrderRow;
  demoMode: boolean;
  onOpenOnChart?: (order: UnifiedOrderRow) => void;
  onClose: () => void;
}

function ReplayCandlestickSvg({
  candles,
  order,
  currentPrice,
}: {
  candles: Candle[];
  order: UnifiedOrderRow;
  currentPrice: number | null;
}) {
  const { mode: tzMode, activeTimeZone } = useTimezone();
  if (candles.length === 0) {
    return (
      <div
        className="flex h-[200px] items-center justify-center rounded-lg border border-border-subtle bg-surface-2 px-4 text-center text-xs text-text-muted"
        role="status"
      >
        Chưa có dữ liệu nến replay (24 nến trước / 12 nến sau) cho lệnh này.
      </div>
    );
  }

  const width = 520;
  const height = 210;
  const padLeft = 12;
  const padRight = 64;
  const padTop = 18;
  const padBottom = 24;

  const prices: number[] = [];
  for (const c of candles) {
    prices.push(c.high, c.low);
  }
  if (typeof order.entry === 'number') prices.push(order.entry);
  if (typeof order.stop === 'number') prices.push(order.stop);
  if (typeof order.target === 'number') prices.push(order.target);
  if (typeof order.exit === 'number') prices.push(order.exit);
  if (order.closed_at === null && typeof currentPrice === 'number') prices.push(currentPrice);

  const rawMin = Math.min(...prices);
  const rawMax = Math.max(...prices);
  const margin = Math.max((rawMax - rawMin) * 0.12, rawMax * 0.0005, 1e-6);
  const minP = rawMin - margin;
  const maxP = rawMax + margin;

  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;
  const stepX = plotW / Math.max(1, candles.length);
  const bodyW = Math.max(3, Math.min(11, stepX * 0.62));

  const xAt = (i: number) => padLeft + i * stepX + stepX / 2;
  const yAt = (p: number) => padTop + ((maxP - p) / (maxP - minP)) * plotH;

  const gridLevels = 4;
  const gridPrices = Array.from({ length: gridLevels }, (_, idx) => {
    const ratio = idx / (gridLevels - 1);
    return maxP - ratio * (maxP - minP);
  });

  const levelLines: {
    key: string;
    price: number;
    label: string;
    color: string;
    align: 'left' | 'right';
  }[] = [];

  if (typeof order.stop === 'number') {
    levelLines.push({
      key: 'sl',
      price: order.stop,
      label: `SL ${formatPriceValue(order.stop)}`,
      color: 'var(--bear)',
      align: 'left',
    });
  }
  if (typeof order.entry === 'number') {
    levelLines.push({
      key: 'entry',
      price: order.entry,
      label: `ENTRY ${formatPriceValue(order.entry)}`,
      color: 'var(--info)',
      align: 'left',
    });
  }
  if (typeof order.target === 'number') {
    levelLines.push({
      key: 'tp',
      price: order.target,
      label: `TP ${formatPriceValue(order.target)}`,
      color: 'var(--bull)',
      align: 'right',
    });
  }
  if (typeof order.exit === 'number') {
    levelLines.push({
      key: 'exit',
      price: order.exit,
      label: `EXIT ${formatPriceValue(order.exit)}`,
      color: (order.net_pnl ?? 0) >= 0 ? 'var(--bull)' : 'var(--bear)',
      align: 'right',
    });
  }
  if (order.closed_at === null && typeof currentPrice === 'number') {
    levelLines.push({
      key: 'now',
      price: currentPrice,
      label: `NOW ${formatPriceValue(currentPrice)}`,
      color: 'var(--warn)',
      align: 'right',
    });
  }

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className="h-auto w-full select-none"
      role="img"
      aria-label={`Biểu đồ replay ${candles.length} nến cho lệnh ${order.ticket ?? order.id} cặp ${order.symbol ?? ''}, Entry ${formatPriceValue(order.entry)}, SL ${formatPriceValue(order.stop)}, Exit ${formatPriceValue(order.exit)}`}
    >
      <title>
        Replay {order.symbol} ({order.side?.toUpperCase()})
      </title>
      {gridPrices.map((gp, i) => {
        const y = yAt(gp);
        return (
          <g key={i}>
            <line
              x1={padLeft}
              y1={y}
              x2={width - padRight}
              y2={y}
              stroke="var(--border-subtle)"
              strokeDasharray="2 3"
              strokeWidth={1}
            />
            <text
              x={width - padRight + 6}
              y={y + 3}
              fill="var(--text-muted)"
              fontSize={9.5}
              fontFamily="var(--font-mono)"
            >
              {formatPriceValue(gp)}
            </text>
          </g>
        );
      })}

      {levelLines.map((lvl) => {
        const y = yAt(lvl.price);
        const textX = lvl.align === 'left' ? padLeft + 6 : width - padRight - 6;
        const anchor = lvl.align === 'left' ? 'start' : 'end';
        const pillW = lvl.label.length * 6.1 + 10;
        const pillX = lvl.align === 'left' ? padLeft + 2 : width - padRight - pillW - 2;
        const textY = Math.max(padTop + 10, y - 5);
        return (
          <g key={lvl.key}>
            <line
              x1={padLeft}
              y1={y}
              x2={width - padRight}
              y2={y}
              stroke={lvl.color}
              strokeDasharray="4 3"
              strokeWidth={1.25}
              opacity={0.9}
            />
            <rect
              x={pillX}
              y={textY - 10}
              width={pillW}
              height={13}
              rx={3}
              fill="var(--bg-surface-1)"
              opacity={0.88}
            />
            <text
              x={textX}
              y={textY}
              textAnchor={anchor}
              fill={lvl.color}
              fontSize={9.5}
              fontWeight={700}
              fontFamily="var(--font-mono)"
            >
              {lvl.label}
            </text>
          </g>
        );
      })}

      {candles.map((c, i) => {
        const x = xAt(i);
        const isBull = c.close >= c.open;
        const color = isBull ? 'var(--bull)' : 'var(--bear)';
        const yHigh = yAt(c.high);
        const yLow = yAt(c.low);
        const yTop = yAt(Math.max(c.open, c.close));
        const yBot = yAt(Math.min(c.open, c.close));
        const rectH = Math.max(2, yBot - yTop);
        return (
          <g key={c.time}>
            <line x1={x} y1={yHigh} x2={x} y2={yLow} stroke={color} strokeWidth={1.2} />
            <rect
              x={x - bodyW / 2}
              y={yTop}
              width={bodyW}
              height={rectH}
              fill={color}
              rx={1}
            />
          </g>
        );
      })}

      {candles.length > 0 &&
        [0, Math.floor(candles.length / 2), candles.length - 1].map((idx) => {
          const c = candles[idx];
          if (!c) return null;
          const label = formatTimeOnly(c.time, tzMode, {
            timeZone: activeTimeZone,
            compactTz: true,
            includeDate: idx === Math.floor(candles.length / 2),
          });
          return (
            <text
              key={`t-${idx}`}
              x={xAt(idx)}
              y={height - 6}
              textAnchor="middle"
              fill="var(--text-secondary)"
              fontSize={9.5}
              fontFamily="var(--font-mono)"
            >
              {label}
            </text>
          );
        })}
    </svg>
  );
}

export function OrderReplayDrawer({
  order,
  demoMode,
  onOpenOnChart,
  onClose,
}: OrderReplayDrawerProps) {
  const { mode: tzMode, activeTimeZone } = useTimezone();
  const [candles, setCandles] = useState<Candle[]>([]);
  const [apiCurrentPrice, setApiCurrentPrice] = useState<number | null>(null);
  const [sourceLabel, setSourceLabel] = useState<string>('');
  const [loading, setLoading] = useState<boolean>(!demoMode);
  const [error, setError] = useState<string | null>(null);
  const [traceFeatures, setTraceFeatures] = useState<BrainSensorSnapshot | null>(null);
  const [baseline2r, setBaseline2r] = useState<Baseline2ROutcome | null>(null);
  const [traceLoading, setTraceLoading] = useState<boolean>(false);

  useEffect(() => {
    if (demoMode) {
      const demoBars = getDemoReplayCandles(order);
      setCandles(demoBars);
      setApiCurrentPrice(demoBars.length > 0 ? demoBars[demoBars.length - 1].close : null);
      setSourceLabel(
        order.market === 'futures' ? 'Dữ liệu minh họa · 15m' : 'Dữ liệu minh họa · bid 15m',
      );
      setLoading(false);
      setError(null);
      setTraceFeatures(null);
      setBaseline2r(null);
      setTraceLoading(false);
      return;
    }

    let cancelled = false;
    setLoading(true);
    setError(null);
    setTraceLoading(true);
    fetchBrainTraceDetail({
      traceId: order.trace_id,
      orderId: order.id,
      symbol: order.symbol ?? undefined,
      strategy: order.strategy,
      asOf: order.opened_at,
    })
      .then((res) => {
        if (!cancelled) {
          setTraceFeatures(
            (res.found && res.evaluation?.features
              ? res.evaluation.features
              : null) as BrainSensorSnapshot | null,
          );
          setBaseline2r(
            res.found && res.evaluation?.baseline_2r_outcome
              ? res.evaluation.baseline_2r_outcome
              : null,
          );
          setTraceLoading(false);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setTraceFeatures(null);
          setBaseline2r(null);
          setTraceLoading(false);
        }
      });
    fetchUnifiedOrderCandles(order.id)
      .then((res) => {
        if (!cancelled) {
          const bars = Array.isArray(res.candles) ? res.candles : [];
          setCandles(bars);
          setApiCurrentPrice(
            typeof res.current_price === 'number'
              ? res.current_price
              : bars.length > 0
                ? bars[bars.length - 1].close
                : null,
          );
          setSourceLabel(`${res.source} · ${res.timeframe}`);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Không tải được nến replay');
          setCandles([]);
          setApiCurrentPrice(null);
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [order, demoMode]);

  const isShadow = order.environment === 'shadow';
  const rowCurrency = order.market === 'futures' ? 'USDT' : 'USD';
  const liveMark =
    typeof order.current_price === 'number'
      ? order.current_price
      : apiCurrentPrice;
  const computedLiveFloatingR = (() => {
    if (!isShadow || order.closed_at !== null) return null;
    if (typeof order.floating_r === 'number') return order.floating_r;
    if (
      typeof liveMark !== 'number' ||
      typeof order.entry !== 'number' ||
      typeof order.stop !== 'number' ||
      !order.side
    ) {
      return null;
    }
    const riskDist = Math.abs(order.entry - order.stop);
    if (riskDist <= 0) return null;
    const sign = order.side === 'long' ? 1 : -1;
    const costR = typeof order.cost_to_risk_r === 'number' ? order.cost_to_risk_r : 0;
    return Number(((sign * (liveMark - order.entry)) / riskDist - costR).toFixed(2));
  })();

  const readOnlyLive = isReadOnlyLiveOrder(order);
  const statusGroup = normalizeOrderStatusGroup(order.status, order);
  const envBadgeType =
    order.environment === 'paper' ||
    order.environment === 'demo' ||
    order.environment === 'shadow'
      ? order.environment
      : 'stopped';
  const envBadgeLabel =
    order.environment === 'live'
      ? 'LIVE · CHỈ ĐỌC'
      : (order.environment ?? 'UNKNOWN').toUpperCase();

  const pnlPositive = typeof order.net_pnl === 'number' && order.net_pnl > 0;
  const pnlNegative = typeof order.net_pnl === 'number' && order.net_pnl < 0;
  const qSummary = extractSetupQuality(traceFeatures);

  return (
    <Drawer
      label={`Chi tiết lệnh và replay ${order.ticket ?? order.id}`}
      onClose={onClose}
    >
      <div className="flex flex-col gap-4">
        {/* Header */}
        <div className="flex items-start justify-between gap-3 border-b border-border-base pb-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <strong className="font-mono text-base font-bold text-text-primary">
                {order.ticket ?? order.id} · {order.symbol ?? '—'}
              </strong>
              <EnvironmentBadge env={envBadgeType} label={envBadgeLabel} />
              {order.side && (
                <span
                  className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[11px] font-bold uppercase ${
                    order.side === 'long'
                      ? 'border-bull-border bg-bull-bg text-[var(--bull-text)]'
                      : 'border-bear-border bg-bear-bg text-[var(--bear-text)]'
                  }`}
                >
                  {order.side === 'long' ? (
                    <ArrowUpRight size={11} aria-hidden="true" />
                  ) : (
                    <ArrowDownRight size={11} aria-hidden="true" />
                  )}
                  <span>{order.side}</span>
                </span>
              )}
            </div>
            <p className="mt-1 font-mono text-xs text-text-muted">
              {formatOrderTimestamp(order.opened_at, tzMode, activeTimeZone)} →{' '}
              {order.closed_at ? formatOrderTimestamp(order.closed_at, tzMode, activeTimeZone) : 'Chưa đóng'}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Đóng chi tiết lệnh"
            className="inline-flex size-9 shrink-0 items-center justify-center rounded-md border border-border-base bg-surface-2 text-text-secondary hover:bg-surface-3 hover:text-text-primary"
          >
            <X size={16} aria-hidden="true" />
          </button>
        </div>

        {readOnlyLive && (
          <div className="flex items-center gap-2 rounded-lg border border-bear-border bg-bear-bg px-3 py-2 text-xs text-[var(--bear-text)]">
            <Lock size={14} className="shrink-0" aria-hidden="true" />
            <span>
              <strong>Lịch sử Exness Live (Chỉ đọc):</strong> Chỉ hiển thị để đối soát; mọi thao tác mở/đóng/sửa lệnh Live đều bị khóa.
            </span>
          </div>
        )}

        {isShadow && (
          <div className="flex items-start gap-2 rounded-lg border border-[var(--env-shadow-border)] bg-[var(--env-shadow-bg)] px-3 py-2 text-xs text-[var(--env-shadow-fg)]">
            <Eye size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
            <span>
              {order.closed_at ? (
                <>
                  <strong>Lệnh Shadow đã chốt đối chứng:</strong> Không đặt vốn thật; kết quả{' '}
                  <strong>R</strong> đã trừ chi phí mô phỏng.
                </>
              ) : (
                <>
                  <strong>Lệnh Shadow đang chạy ngầm:</strong> Tín hiệu thật từng bị chặn ({order.reason ?? 'cổng bảo vệ'}), bot vẫn theo dõi nến đóng cho tới khi chạm SL, TP hoặc đủ 30 nến.
                </>
              )}
            </span>
          </div>
        )}

        {/* 4 KPI Strip */}
        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
          <div className="rounded-lg border border-border-base bg-surface-2 p-3">
            <div className="text-[11px] text-text-muted">Net PnL</div>
            <div
              className={`mt-1 font-mono text-base font-bold tabular-nums ${
                pnlPositive
                  ? 'text-[var(--bull-text)]'
                  : pnlNegative
                    ? 'text-[var(--bear-text)]'
                    : 'text-text-primary'
              }`}
            >
              {isShadow ? (
                <span className="font-sans text-xs font-medium text-text-muted">
                  Không đặt vốn
                </span>
              ) : (
                formatAccountMoney(order.net_pnl, rowCurrency, { signed: true })
              )}
            </div>
          </div>

          <div className="rounded-lg border border-border-base bg-surface-2 p-3">
            <div className="text-[11px] text-text-muted">
              {isShadow && order.closed_at === null ? 'Tạm tính R (Live)' : 'R-Multiple'}
            </div>
            <div className="mt-1 font-mono text-base font-bold text-text-primary tabular-nums">
              {typeof order.r_multiple === 'number'
                ? `${order.r_multiple > 0 ? '+' : ''}${order.r_multiple.toFixed(2)}R`
                : computedLiveFloatingR !== null
                  ? `${computedLiveFloatingR > 0 ? '+' : ''}${computedLiveFloatingR.toFixed(2)}R`
                  : isShadow && order.closed_at === null
                    ? 'Đang theo dõi'
                    : statusGroup === 'pending'
                      ? 'Chờ khớp'
                      : '—'}
            </div>
          </div>

          <div className="rounded-lg border border-border-base bg-surface-2 p-3">
            <div className="flex flex-wrap items-center justify-between gap-1 text-[11px] text-text-muted">
              <span className="whitespace-nowrap">Chất lượng Q</span>
              <span className="shrink-0 whitespace-nowrap rounded bg-surface-3 px-1.5 py-0.5 text-[10px] font-semibold text-text-secondary">
                Quan sát
              </span>
            </div>
            <div
              className={`mt-1 font-mono text-base font-bold tabular-nums ${
                traceLoading ? 'text-text-muted' : qSummary.style.textClass
              }`}
            >
              {traceLoading
                ? '…'
                : qSummary.q !== null
                  ? qSummary.q.toFixed(2)
                  : '—'}
            </div>
            <div className="mt-0.5 text-[11px] text-text-muted">
              {traceLoading
                ? 'Đang tải…'
                : qSummary.q !== null
                  ? `${qSummary.style.gradeLabel}${
                      qSummary.penalty
                        ? qSummary.penalty.isHalved
                          ? ' (÷2 Phí/1R)'
                          : ' (Giảm Phí/1R)'
                        : ''
                    }`
                  : 'Lệnh cũ (chưa có Q)'}
            </div>
          </div>

          <div className="rounded-lg border border-border-base bg-surface-2 p-3">
            <div className="text-[11px] text-text-muted">Trạng thái</div>
            <div className="mt-1.5 inline-flex items-center gap-1 rounded border border-border-base bg-surface-1 px-2 py-0.5 text-[11px] font-semibold text-text-primary">
              {isShadow && order.closed_at === null ? (
                <>
                  <Eye size={12} className="text-[var(--env-shadow-fg)]" aria-hidden="true" />
                  <span>Đang chạy ngầm</span>
                </>
              ) : statusGroup === 'closed' ? (
                <>
                  <CheckCircle2 size={12} className="text-bull" aria-hidden="true" />
                  <span>{isShadow ? 'Đã chốt Shadow' : (order.status ?? 'closed')}</span>
                </>
              ) : statusGroup === 'pending' ? (
                <>
                  <Clock size={12} className="text-[var(--warn-text)]" aria-hidden="true" />
                  <span>{order.status ?? 'pending'}</span>
                </>
              ) : statusGroup === 'open' ? (
                <>
                  <ArrowUpRight size={12} className="text-[var(--info-text)]" aria-hidden="true" />
                  <span>{order.status ?? 'open'}</span>
                </>
              ) : (
                <>
                  <XCircle size={12} className="text-text-muted" aria-hidden="true" />
                  <span>{order.status ?? 'unknown'}</span>
                </>
              )}
            </div>
          </div>
        </div>

        {/* Baseline 2R & 4-pillar summary */}
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border-base bg-surface-2 px-3 py-2 text-xs">
          <div className="flex items-center gap-1.5">
            <span className="text-text-muted">Đối chứng Baseline 2R:</span>
            {baseline2r ? (
              <span
                className={`font-mono font-bold tabular-nums ${
                  baseline2r.r_multiple > 0
                    ? 'text-[var(--bull-text)]'
                    : baseline2r.r_multiple < 0
                      ? 'text-[var(--bear-text)]'
                      : 'text-text-primary'
                }`}
              >
                {baseline2r.r_multiple > 0 ? '+' : ''}
                {baseline2r.r_multiple.toFixed(2)}R
              </span>
            ) : (
              <span className="font-mono text-text-muted">—</span>
            )}
          </div>
          <div className="font-mono text-[11px] text-text-secondary tabular-nums">
            {qSummary.q !== null ? (
              qSummary.penalty ? (
                <span className="text-[var(--warn-text)]">
                  4 trụ cột: Gốc{' '}
                  {qSummary.penalty.prePenaltyQ !== null
                    ? qSummary.penalty.prePenaltyQ.toFixed(2)
                    : '—'}{' '}
                  → {qSummary.penalty.isHalved ? '÷2' : `×${qSummary.penalty.factor.toFixed(2)}`}{' '}
                  do Phí/1R {qSummary.penalty.costToRiskPct.toFixed(1)}% &gt; 8%
                </span>
              ) : (
                <span>
                  4 trụ cột: Pha{' '}
                  {qSummary.pillars[0].score !== null
                    ? qSummary.pillars[0].score.toFixed(2)
                    : '—'}{' '}
                  · Cấu trúc{' '}
                  {qSummary.pillars[1].score !== null
                    ? qSummary.pillars[1].score.toFixed(2)
                    : '—'}{' '}
                  · Nến{' '}
                  {qSummary.pillars[2].score !== null
                    ? qSummary.pillars[2].score.toFixed(2)
                    : '—'}{' '}
                  · Hợp lưu{' '}
                  {qSummary.pillars[3].score !== null
                    ? qSummary.pillars[3].score.toFixed(2)
                    : '—'}
                </span>
              )
            ) : (
              <span className="text-text-muted">
                Chưa có dữ liệu 4 trụ cột cho lệnh cũ
              </span>
            )}
          </div>
        </div>

        {/* Replay Chart */}
        <section className="rounded-xl border border-border-base bg-surface-2 p-3">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-xs font-semibold text-text-primary">
              Replay Điểm Vào / SL / TP / Thoát trên Chart
            </h3>
            <div className="flex flex-wrap items-center gap-1.5">
              {sourceLabel && (
                <span className="rounded border border-border-subtle bg-surface-1 px-2 py-0.5 font-mono text-[10px] text-text-muted">
                  {sourceLabel}
                </span>
              )}
              {onOpenOnChart && (
                <button
                  type="button"
                  onClick={() => onOpenOnChart(order)}
                  className="inline-flex items-center gap-1 rounded border border-bull-border bg-bull-bg px-2 py-0.5 text-[11px] font-semibold text-bull hover:opacity-90"
                >
                  <CandlestickChart size={11} aria-hidden="true" />
                  <span>Mở trên Chart lớn →</span>
                </button>
              )}
            </div>
          </div>

          {loading ? (
            <div
              className="h-[200px] w-full animate-pulse rounded-lg bg-surface-3"
              role="status"
              aria-label="Đang tải nến replay"
            />
          ) : error ? (
            <div className="rounded-lg border border-bear-border bg-bear-bg p-3 text-xs text-[var(--bear-text)]">
              {error}
            </div>
          ) : (
            <div className="overflow-hidden rounded-lg border border-border-subtle bg-surface-1 p-2">
              <ReplayCandlestickSvg candles={candles} order={order} currentPrice={liveMark} />
            </div>
          )}
        </section>

        {/* Cost Accounting */}
        <section className="rounded-xl border border-border-base bg-surface-2 p-3.5">
          <h3 className="mb-2.5 text-xs font-semibold text-text-primary">
            Kế toán Chi phí &amp; Thông số
          </h3>
          <dl className="divide-y divide-border-subtle text-xs">
            <div className="flex items-center justify-between py-1.5">
              <dt className="text-text-muted">Giá Entry / Exit</dt>
              <dd className="font-mono text-text-primary tabular-nums">
                {formatPriceValue(order.entry)} →{' '}
                {order.exit !== null
                  ? formatPriceValue(order.exit)
                  : typeof liveMark === 'number'
                    ? `Now ${formatPriceValue(liveMark)}`
                    : 'Đang theo dõi'}
              </dd>
            </div>
            <div className="flex items-center justify-between py-1.5">
              <dt className="text-text-muted">Mức SL / TP</dt>
              <dd className="font-mono text-text-primary tabular-nums">
                {formatPriceValue(order.stop)} / {formatPriceValue(order.target)}
              </dd>
            </div>
            <div className="flex items-center justify-between py-1.5">
              <dt className="text-text-muted">Khối lượng</dt>
              <dd className="font-mono text-text-primary tabular-nums">
                {order.size !== null
                  ? order.size
                  : isShadow
                    ? 'Không đặt vốn (chấm 1R)'
                    : 'unavailable'}
              </dd>
            </div>
            <div className="flex items-center justify-between py-1.5">
              <dt className="text-text-muted">Phí giao dịch</dt>
              <dd className="font-mono text-text-primary tabular-nums">
                {order.fee !== null
                  ? formatAccountMoney(order.fee, rowCurrency)
                  : isShadow
                    ? typeof order.cost_to_risk_r === 'number'
                      ? `~${order.cost_to_risk_r.toFixed(2)}R (trừ thẳng vào R)`
                      : 'Trừ trực tiếp vào R'
                    : 'unavailable'}
              </dd>
            </div>
            <div className="flex items-center justify-between py-1.5">
              <dt className="text-text-muted">Funding / Swap</dt>
              <dd className="font-mono text-text-primary tabular-nums">
                {order.funding !== null
                  ? formatAccountMoney(order.funding, rowCurrency, { signed: true })
                  : isShadow
                    ? 'Không phát sinh (ảo)'
                    : 'unavailable'}
              </dd>
            </div>
            <div className="flex items-center justify-between py-1.5">
              <dt className="text-text-muted">Trượt giá (Slippage)</dt>
              <dd className="font-mono text-text-primary tabular-nums">
                {order.slippage !== null ? `${order.slippage} bps` : 'unavailable'}
              </dd>
            </div>
          </dl>
        </section>

        {/* Strategy & Reason */}
        <section className="rounded-xl border border-border-base bg-surface-2 p-3.5">
          <h3 className="mb-1.5 text-xs font-semibold text-text-primary">
            Lý do Chiến lược &amp; Thoát lệnh
          </h3>
          <div className="mb-1.5 font-mono text-xs text-[var(--info-text)]">
            {order.strategy ?? 'unavailable (legacy / unattributed)'}
          </div>
          <p className="text-xs leading-relaxed text-text-secondary">
            {order.reason ?? 'Không có ghi chú thoát lệnh từ nguồn dữ liệu.'}
          </p>
          <div className="mt-2 font-mono text-[10px] text-text-muted">
            Nguồn: {order.source} · ID: {order.id}
          </div>
        </section>
      </div>
    </Drawer>
  );
}
