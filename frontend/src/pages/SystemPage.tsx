import {
  Activity,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  Inbox,
  OctagonAlert,
  RefreshCw,
  Server,
} from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { ScrollReveal } from '../components/sen/ScrollReveal';
import { ShimmerText } from '../components/sen/ThinkingStatus';
import { DemoHealthCard } from '../components/shell/DemoHealthCard';
import {
  computeNextCandleClose,
  fetchDemoHealth,
  fetchRunnerStatus,
  fetchServerTimeOffset,
  type DemoHealthResponse,
} from '../lib/c7-api';
import type { ShellPageId } from '../lib/shell-config';
import { useTimezone } from '../lib/timezone-context';
import type { UnavailableField } from '../types/brain';

interface SystemPageProps {
  haltedAll: boolean;
  onNavigate: (page: ShellPageId) => void;
  onOpenData: (symbol: string, timeframe: number) => void;
}

interface MissingCandleDetail {
  symbol: string;
  timeframe: number;
  reason: string;
  candle_close: number;
  missing_candles: number[];
}

const WORKER_PROCESSES = [
  {
    name: 'strategy-engine-worker',
    role: 'Đánh giá H4/D1 UTC pure evaluate() + Risk Gate 4%',
  },
  {
    name: 'mexc-paper-adapter',
    role: 'Sync nến H4/D1 + funding as-of + Paper ledger',
  },
  {
    name: 'exness-feed',
    role: 'Sync Exness H4/D1 Bid/Ask + Shadow/Demo adapter',
  },
  {
    name: 'exness-live-guard',
    role: 'Cổng chặn Exness Real (#28000110257)',
  },
  {
    name: 'telegram-notifier',
    role: 'Cảnh báo evaluation_trace & watchdog hệ thống',
  },
];

function formatFieldValue(field: UnavailableField | undefined): {
  text: string;
  isUnavailable: boolean;
  reason: string;
} {
  if (
    !field ||
    field.status === 'unavailable' ||
    field.value === null ||
    field.value === undefined
  ) {
    return {
      text: 'unavailable',
      isUnavailable: true,
      reason: field?.reason ?? 'Chưa có telemetry từ Runner',
    };
  }
  return {
    text: String(field.value),
    isUnavailable: false,
    reason: field.reason ?? field.source,
  };
}

export function SystemPage({ haltedAll, onNavigate, onOpenData }: SystemPageProps) {
  const { activeOffsetLabel, formatDateTime: fmtDateTime } = useTimezone();
  const [runner, setRunner] = useState<Record<string, UnavailableField> | null>(null);
  const [demoHealth, setDemoHealth] = useState<DemoHealthResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [runnerError, setRunnerError] = useState<string | null>(null);
  const [demoError, setDemoError] = useState<string | null>(null);
  const [serverOffsetMs, setServerOffsetMs] = useState(0);
  const [countdown, setCountdown] = useState(() => computeNextCandleClose('H4', 0));
  const [missingExpanded, setMissingExpanded] = useState(true);

  const loadSystemData = useCallback(async () => {
    setLoading(true);
    setRunnerError(null);
    setDemoError(null);

    const [runnerRes, demoRes, offsetRes] = await Promise.allSettled([
      fetchRunnerStatus(),
      fetchDemoHealth(),
      fetchServerTimeOffset(),
    ]);

    if (runnerRes.status === 'fulfilled') {
      setRunner(runnerRes.value);
    } else {
      setRunner(null);
      setRunnerError(
        runnerRes.reason instanceof Error
          ? runnerRes.reason.message
          : 'Không tải được /api/system/runner',
      );
    }

    if (demoRes.status === 'fulfilled') {
      setDemoHealth(demoRes.value);
    } else {
      setDemoHealth(null);
      setDemoError(
        demoRes.reason instanceof Error
          ? demoRes.reason.message
          : 'Không tải được /api/system/demo-health',
      );
    }

    if (offsetRes.status === 'fulfilled') {
      setServerOffsetMs(offsetRes.value.offsetMs);
      setCountdown(computeNextCandleClose('H4', offsetRes.value.offsetMs));
    }

    setLoading(false);
  }, []);

  useEffect(() => {
    void loadSystemData();
  }, [loadSystemData]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setCountdown(computeNextCandleClose('H4', serverOffsetMs));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [serverOffsetMs]);

  const rawHeartbeat = formatFieldValue(runner?.heartbeat);
  const heartbeatFormatted =
    !rawHeartbeat.isUnavailable && runner?.heartbeat?.value != null
      ? fmtDateTime(runner.heartbeat.value as number | string, { fallback: rawHeartbeat.text })
      : rawHeartbeat.text;
  const heartbeat = {
    ...rawHeartbeat,
    text: heartbeatFormatted,
    rawTitle:
      !rawHeartbeat.isUnavailable && runner?.heartbeat?.value != null
        ? `Raw epoch: ${String(runner.heartbeat.value)}`
        : undefined,
  };
  const queue = formatFieldValue(runner?.queue);
  const staleQuote = formatFieldValue(runner?.stale_quote);
  const missingCandle = formatFieldValue(runner?.missing_candle);
  const details =
    runner?.missing_candle_details?.status === 'observed' &&
    Array.isArray(runner.missing_candle_details.value)
      ? (runner.missing_candle_details.value as MissingCandleDetail[])
      : null;
  const candleLag = formatFieldValue(runner?.candle_lag);
  const workerStatus = formatFieldValue(runner?.worker_status);

  return (
    <div className="flex flex-col gap-4">
      {/* Page Header */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="font-display text-xl font-bold leading-tight text-text-primary">
            Runner H4/D1 &amp; Giám sát Hệ thống
          </h1>
          <p className="mt-1 text-xs text-text-muted">
            Heartbeat, độ trễ xử lý nến đóng, stale quote, missing candle, hàng chờ idempotency và
            đồng hồ nến H4 kế
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div
            className="inline-flex min-h-[36px] items-center gap-2 rounded-md border border-border-base bg-surface-1 px-3 font-mono text-xs text-text-secondary tabular-nums"
            title={`Nến H4 kế đóng lúc ${fmtDateTime(countdown.nextCloseSec, { fallback: countdown.nextCloseUtcIso })}`}
          >
            <Clock size={14} className="text-bull" aria-hidden="true" />
            <span>
              Đóng nến H4 kế:{' '}
              <strong className="font-bold text-text-primary">{countdown.remainingText}</strong>
            </span>
          </div>

          <button
            type="button"
            onClick={() => void loadSystemData()}
            className="inline-flex min-h-[44px] items-center gap-1.5 rounded-md border border-border-base bg-surface-2 px-3 text-xs font-semibold text-text-primary hover:bg-surface-3"
          >
            <RefreshCw size={13} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
            <span>Làm mới</span>
          </button>
        </div>
      </div>

      {haltedAll && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-bear-border bg-bear-bg px-4 py-3 text-xs text-[var(--bear-text)]">
          <div className="flex items-center gap-2">
            <OctagonAlert size={16} className="shrink-0" aria-hidden="true" />
            <strong>HALT LATCH ĐANG KÍCH HOẠT:</strong>
            <span>Runner chặn mở lệnh mới trên mọi adapter; vẫn duy trì quản lý SL/TP.</span>
          </div>
          <button
            type="button"
            onClick={() => onNavigate('risk')}
            className="rounded border border-bear-border bg-surface-1 px-2.5 py-1 font-semibold text-text-primary hover:bg-surface-2"
          >
            Quản lý Rủi ro
          </button>
        </div>
      )}

      {runnerError && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-xl border border-bear-border bg-bear-bg px-4 py-3 text-xs text-[var(--bear-text)]"
        >
          <AlertTriangle size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
          <div>
            <strong className="block">Không tải được trạng thái Runner (fail-closed)</strong>
            <span className="mt-0.5 block opacity-90">{runnerError}</span>
          </div>
        </div>
      )}

      {/* 4 Telemetry Stat Cards */}
      <section
        aria-label="Chỉ số Runner H4/D1"
        className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4"
      >
        {[
          {
            label: 'Heartbeat & Nến đóng gần nhất',
            field: heartbeat,
            fallbackSub: `Cập nhật (${activeOffsetLabel}) · Độ trễ TB xử lý nến`,
            compactText: true,
          },
          {
            label: 'Hàng chờ Idempotency',
            field: queue,
            fallbackSub: 'Unique key chống mở trùng',
          },
          {
            label: 'Stale Quote / Capability',
            field: staleQuote,
            fallbackSub: 'Cảnh báo quote hoặc funding cũ',
          },
          {
            label: 'Missing Candle',
            field: missingCandle,
            fallbackSub: 'Tổng lịch sử · Chi tiết 24h bên dưới',
          },
        ].map((card) => (
          <article
            key={card.label}
            className="flex flex-col gap-1 rounded-xl border border-border-base bg-surface-1 p-4"
          >
            <span className="text-[11px] font-semibold text-text-muted">{card.label}</span>
            <div
              title={'rawTitle' in card.field ? card.field.rawTitle : undefined}
              className={`font-mono font-bold tabular-nums ${
                'compactText' in card && card.compactText ? 'text-base sm:text-lg' : 'text-xl'
              } ${card.field.isUnavailable ? 'text-[var(--warn-text)]' : 'text-text-primary'}`}
            >
              {loading ? '—' : card.field.text}
            </div>
            <span className="text-[11px] text-text-muted">
              {loading ? (
                <ShimmerText active>Đang kiểm tra...</ShimmerText>
              ) : card.field.isUnavailable ? (
                card.field.reason
              ) : (
                card.fallbackSub
              )}
            </span>
          </article>
        ))}
      </section>

      {/* Missing Candle 24h Panel & Details (Screen 2) */}
      {(() => {
        const mcCountText = loading ? '—' : missingCandle.isUnavailable ? 'unavailable' : missingCandle.text;
        const mcTone =
          !missingCandle.isUnavailable && Number(missingCandle.text) === 0 && (!details || details.length === 0)
            ? 'bull'
            : 'warn';
        const mcBadgeText = missingCandle.isUnavailable
          ? 'Chưa có telemetry'
          : `${details ? details.length : missingCandle.text} sự kiện · 24h gần nhất`;
        const mcSummary = missingCandle.isUnavailable
          ? missingCandle.reason || 'Runner heartbeat quá hạn >120s hoặc API /api/system/runner chưa kết nối.'
          : details && details.length > 0
            ? `${details.length} sự kiện thiếu nến bị chặn fail-closed theo candle_close (24h UTC).`
            : 'Các cặp theo dõi có đủ nến đóng H4/D1 UTC · không có đánh giá invalid.';

        return (
          <section aria-label="Missing Candle 24h" className="flex flex-col gap-3">
            <div
              className={`rounded-xl border bg-surface-1 p-3.5 ${
                mcTone === 'bull' ? 'border-bull-border' : 'border-warn-border'
              }`}
            >
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <span className="text-[11px] font-semibold text-text-muted">
                    Missing Candle (Cửa sổ 24h)
                  </span>
                  <div className="mt-1 flex flex-wrap items-baseline gap-2">
                    <span
                      className={`font-mono text-[22px] font-bold tabular-nums ${
                        mcTone === 'bull' ? 'text-bull' : 'text-[var(--warn-text)]'
                      }`}
                    >
                      {mcCountText}
                    </span>
                    <span
                      className={`inline-flex items-center rounded border px-[7px] py-0.5 font-mono text-[11px] font-semibold ${
                        mcTone === 'bull'
                          ? 'border-bull-border bg-bull-bg text-bull'
                          : 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
                      }`}
                    >
                      {mcBadgeText}
                    </span>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => onNavigate('data')}
                  className="inline-flex min-h-[36px] items-center gap-1.5 rounded-md border border-border-base bg-surface-2 px-3 text-xs font-semibold text-text-primary hover:bg-surface-3"
                >
                  <span>Dữ liệu &amp; Độ phủ</span>
                  <ArrowRight size={13} aria-hidden="true" />
                </button>
              </div>
              <p className="mt-2 text-xs text-text-secondary">{mcSummary}</p>
            </div>

            {details && details.length > 0 ? (
              <div className="rounded-xl border border-border-base bg-surface-1 p-3.5">
                <div className="mb-2.5 flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <h2 className="font-display text-sm font-bold text-text-primary">
                      Chi tiết sự kiện Missing Candle (Cửa sổ 24h UTC)
                    </h2>
                    <p className="mt-0.5 text-[11px] text-text-muted">
                      Nguồn:{' '}
                      <code className="rounded bg-surface-2 px-1 py-0.5 font-mono text-[11px]">
                        runner_evaluations.outcome
                      </code>{' '}
                      · Chế độ fail-closed chặn mở mới khi thiếu nến (chỉ lưu{' '}
                      <code className="rounded bg-surface-2 px-1 py-0.5 font-mono text-[11px]">
                        candle_close
                      </code>
                      , không lưu thời điểm phát hiện)
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => setMissingExpanded((prev) => !prev)}
                    className="inline-flex min-h-[36px] items-center gap-1.5 rounded-md border border-border-base bg-surface-2 px-3 text-xs font-semibold text-text-primary hover:bg-surface-3"
                  >
                    {missingExpanded ? 'Thu gọn chi tiết' : `Mở chi tiết (${details.length})`}
                  </button>
                </div>

                {missingExpanded && (
                  <div className="overflow-x-auto rounded-[10px] border border-border-base bg-surface-1">
                    <table className="w-full border-collapse text-left text-xs">
                      <thead>
                        <tr className="border-b border-border-base bg-surface-2 text-[11px] font-semibold uppercase tracking-[0.03em] text-text-muted">
                          <th className="whitespace-nowrap px-2.5 py-2">Cặp / Khung</th>
                          <th className="whitespace-nowrap px-2.5 py-2">
                            Nguyên nhân &amp; Khoảng thiếu nến (UTC)
                          </th>
                          <th className="whitespace-nowrap px-2.5 py-2">Tác động</th>
                          <th className="whitespace-nowrap px-2.5 py-2 text-right">Kiểm tra</th>
                        </tr>
                      </thead>
                      <tbody>
                        {details.map((item, index) => {
                          const tfLabel =
                            item.timeframe === 900
                              ? 'M15'
                              : item.timeframe === 14400
                                ? 'H4'
                                : item.timeframe === 86400
                                  ? 'D1'
                                  : `${item.timeframe}s`;
                          return (
                            <tr
                              key={`${item.symbol}-${item.timeframe}-${item.candle_close}-${index}`}
                              className="border-b border-border-subtle last:border-b-0"
                            >
                              <td className="whitespace-nowrap px-2.5 py-2 align-top">
                                <div className="flex items-center gap-1.5">
                                  <span className="font-mono font-bold text-text-primary">
                                    {item.symbol}
                                  </span>
                                  <span className="rounded border border-border-base bg-surface-3 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-text-secondary">
                                    {tfLabel}
                                  </span>
                                </div>
                              </td>
                              <td className="px-2.5 py-2 align-top">
                                <code className="font-mono text-[11px] text-[var(--warn-text)]">
                                  {item.reason}
                                </code>
                                <div className="mt-1 font-mono text-[11px] text-text-secondary">
                                  Nến đóng: {fmtDateTime(item.candle_close, { fallback: new Date(item.candle_close * 1000).toISOString() })}
                                  {item.missing_candles.length > 0 && (
                                    <span>
                                      {' '}
                                      · Thiếu:{' '}
                                      {item.missing_candles
                                        .map((time) => fmtDateTime(time, { fallback: new Date(time * 1000).toISOString() }))
                                        .join(', ')}
                                    </span>
                                  )}
                                </div>
                              </td>
                              <td className="px-2.5 py-2 align-top text-[11px] text-text-secondary">
                                Chặn evaluate() (fail-closed)
                              </td>
                              <td className="whitespace-nowrap px-2.5 py-2 text-right align-top">
                                <button
                                  type="button"
                                  onClick={() => onOpenData(item.symbol, item.timeframe)}
                                  className="inline-flex min-h-[30px] items-center gap-1 rounded-md border border-border-base bg-surface-2 px-2 py-1 text-[11px] font-semibold text-text-primary hover:bg-surface-3"
                                >
                                  <span>Dữ liệu</span>
                                  <ArrowRight size={12} aria-hidden="true" />
                                </button>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            ) : (
              <div
                className={`flex items-start gap-2 rounded-lg border px-3 py-2.5 text-xs ${
                  mcTone === 'bull'
                    ? 'border-bull-border bg-bull-bg text-bull'
                    : 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
                }`}
              >
                {mcTone === 'bull' ? (
                  <CheckCircle2 size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
                ) : (
                  <Clock size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
                )}
                <div>{mcSummary}</div>
              </div>
            )}
          </section>
        );
      })()}

      {/* Pipeline Latency & Idempotency */}
      <ScrollReveal>
        <section className="rounded-xl border border-border-base bg-surface-1 p-4">
          <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 className="font-display text-sm font-bold text-text-primary">
                Độ Trễ Pipeline (H4/D1 Close → evaluation_trace → Dispatch)
              </h2>
              <p className="mt-0.5 text-[11px] text-text-muted">
                Unique constraint:{' '}
                <code className="rounded bg-surface-2 px-1.5 py-0.5 font-mono text-[11px] text-text-secondary">
                  (venue, account, symbol, strategy_version, timeframe, candle_close)
                </code>
              </p>
            </div>
            <span
              className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[11px] font-semibold ${
                candleLag.isUnavailable
                  ? 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
                  : 'border-bull-border bg-bull-bg text-bull'
              }`}
            >
              <Activity size={11} aria-hidden="true" />
              <span>
                {candleLag.isUnavailable ? 'Độ trễ: unavailable' : `Tổng trễ TB: ${candleLag.text}`}
              </span>
            </span>
          </div>

          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
            {[
              {
                step: '1. Sync Nến H4/D1',
                desc: 'Khóa nến đóng UTC & capability timestamps.',
              },
              {
                step: '2. Pure evaluate()',
                desc: 'Chạy 3 plugin chiến thuật & xuất checklist khối.',
              },
              {
                step: '3. Risk Gate ≤ 4%',
                desc: 'Tính size từ SL (0.5%/lệnh) & kiểm trần danh mục.',
              },
              {
                step: '4. Trace & Adapter',
                desc: 'Lưu evaluation_trace & gửi Paper/Demo/Shadow.',
              },
            ].map((stage) => (
              <div
                key={stage.step}
                className="flex flex-col gap-1 rounded-lg border border-border-subtle bg-surface-2 p-3"
              >
                <div className="flex items-center justify-between gap-2 text-xs font-semibold text-text-primary">
                  <span>{stage.step}</span>
                  <span className="font-mono text-[11px] text-text-muted">
                    {candleLag.isUnavailable ? '—' : 'OK'}
                  </span>
                </div>
                <p className="text-[11px] leading-relaxed text-text-muted">{stage.desc}</p>
              </div>
            ))}
          </div>
        </section>
      </ScrollReveal>

      {/* Bottom Grid: Worker Heartbeat + Exness Demo Health & Trace Log */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* Left: Worker & Feed Heartbeat */}
        <section className="overflow-hidden rounded-xl border border-border-base bg-surface-1 lg:col-span-7">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-base px-4 py-3">
            <div className="flex items-center gap-2">
              <Server size={15} className="text-text-muted" aria-hidden="true" />
              <h2 className="font-display text-sm font-bold text-text-primary">
                Worker &amp; Feed Heartbeat
              </h2>
            </div>
            <span className="text-[11px] text-text-muted">
              {WORKER_PROCESSES.length} tiến trình nền ·{' '}
              {workerStatus.isUnavailable ? 'Chưa nối telemetry R' : workerStatus.text}
            </span>
          </div>

          <div
            className="border-b border-border-base px-4 py-1 text-right text-[11px] text-text-muted sm:hidden"
            aria-hidden="true"
          >
            Vuốt ngang để xem bảng
          </div>
          <div
            className="overflow-x-auto"
            role="region"
            aria-label="Bảng Worker và Feed Heartbeat"
            tabIndex={0}
          >
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-border-base bg-surface-2 text-[11px] font-semibold text-text-muted">
                  <th className="px-4 py-2.5">Tiến trình</th>
                  <th className="px-4 py-2.5">Trạng thái</th>
                  <th className="px-4 py-2.5 text-right">Độ trễ</th>
                  <th className="px-4 py-2.5">Ghi chú</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border-subtle">
                {WORKER_PROCESSES.map((proc) => (
                  <tr key={proc.name} className="hover:bg-surface-2/60">
                    <td className="px-4 py-2.5">
                      <div className="font-mono font-bold text-text-primary">{proc.name}</div>
                      <div className="text-[11px] text-text-muted">{proc.role}</div>
                    </td>
                    <td className="px-4 py-2.5">
                      {workerStatus.isUnavailable ? (
                        <span className="inline-flex items-center gap-1 rounded border border-warn-border bg-warn-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-[var(--warn-text)] whitespace-nowrap">
                          <Clock size={11} aria-hidden="true" />
                          <span>unavailable</span>
                        </span>
                      ) : (
                        <span className="inline-flex items-center gap-1 rounded border border-bull-border bg-bull-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-bull whitespace-nowrap">
                          <CheckCircle2 size={11} aria-hidden="true" />
                          <span>Online</span>
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-2.5 text-right font-mono text-text-muted tabular-nums">
                      {workerStatus.isUnavailable ? '—' : candleLag.text}
                    </td>
                    <td className="px-4 py-2.5 text-[11px] text-text-muted">
                      {workerStatus.isUnavailable ? workerStatus.reason : 'Telemetry đồng bộ'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        {/* Right: Exness Demo Health + Evaluation Trace Log */}
        <div className="flex flex-col gap-4 lg:col-span-5">
          <DemoHealthCard demoHealth={demoHealth} loading={loading} error={demoError} />

          <section className="flex flex-col gap-3 rounded-xl border border-border-base bg-surface-1 p-4">
            <div className="flex items-center justify-between gap-2">
              <h2 className="font-display text-sm font-bold text-text-primary">
                Nhật ký evaluation_trace &amp; Hệ thống
              </h2>
              <span className="rounded border border-border-base bg-surface-2 px-2 py-0.5 font-mono text-[10px] font-semibold text-text-secondary">
                {activeOffsetLabel}
              </span>
            </div>

            <div className="flex items-start gap-2.5 rounded-lg border border-border-subtle bg-surface-2 p-3 text-xs text-text-secondary">
              <Inbox size={16} className="mt-0.5 shrink-0 text-text-muted" aria-hidden="true" />
              <div>
                <strong className="block text-text-primary">Chưa có sự kiện runner mới</strong>
                <span className="mt-0.5 block text-[11px] text-text-muted">
                  Khi worker H4/D1 chạy, mọi evaluation_trace (ready / no_signal / unavailable /
                  invalid) và kiểm tra Risk Gate sẽ hiển thị tại đây.
                </span>
              </div>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
