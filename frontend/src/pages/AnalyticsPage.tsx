import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  Inbox,
  Lock,
  RefreshCw,
  ShieldAlert,
  XCircle,
} from 'lucide-react';
import { StretchyTabs } from '../components/sen/StretchyTabs';
import { ShimmerText } from '../components/sen/ThinkingStatus';
import { EnvironmentBadge } from '../components/shell/EnvironmentBadge';
import {
  fetchAnalyticsSummary,
  formatAccountMoney,
  getRuntimeControlDisplay,
  type RuntimeControlItem,
} from '../lib/c7-api';
import {
  DEMO_ANALYTICS_SUMMARY,
  ILLUSTRATIVE_VALIDATION_REPORT,
  formatExpectancyR,
  formatFeeDrag,
  formatUsdSigned,
  isLowSampleAccount,
  sampleWarning,
} from '../lib/f4-data';
import type { EnvFilter, ShellPageId } from '../lib/shell-config';
import { useTimezone } from '../lib/timezone-context';
import type {
  AnalyticsSummaryResponse,
  PortfolioAccountSummary,
  PortfolioEquityPoint,
  ValidationEquityPoint,
  ValidationGateStatus,
} from '../types/brain';

interface AnalyticsPageProps {
  envFilter: EnvFilter;
  controls?: RuntimeControlItem[];
  haltedAll?: boolean;
  onNavigate: (page: ShellPageId) => void;
}

type AnalyticsTab = 'performance' | 'validation';

function GateStatusPill({ status, label }: { status: ValidationGateStatus; label: string }) {
  if (status === 'pass') {
    return (
      <span className="inline-flex min-h-[44px] items-center gap-1 rounded border border-bull-border bg-bull-bg px-2 py-0.5 text-[11px] font-semibold text-[var(--bull-text)] whitespace-nowrap">
        <CheckCircle2 size={11} aria-hidden="true" />
        <span>{label}</span>
      </span>
    );
  }
  if (status === 'fail') {
    return (
      <span className="inline-flex min-h-[44px] items-center gap-1 rounded border border-bear-border bg-bear-bg px-2 py-0.5 text-[11px] font-semibold text-[var(--bear-text)] whitespace-nowrap">
        <XCircle size={11} aria-hidden="true" />
        <span>{label}</span>
      </span>
    );
  }
  return (
    <span className="inline-flex min-h-[44px] items-center gap-1 rounded border border-warn-border bg-warn-bg px-2 py-0.5 text-[11px] font-semibold text-[var(--warn-text)] whitespace-nowrap">
      <Clock size={11} aria-hidden="true" />
      <span>{label}</span>
    </span>
  );
}

function AccountEnvBadge({
  env,
  liveControl,
  haltedAll = false,
}: {
  env: PortfolioAccountSummary['environment'];
  liveControl?: RuntimeControlItem;
  haltedAll?: boolean;
}) {
  if (env === 'live') {
    const display = getRuntimeControlDisplay(liveControl, haltedAll);
    const isRunning = display.isOpen && !haltedAll;
    return (
      <EnvironmentBadge
        env={isRunning ? 'live' : 'stopped'}
        label={`LIVE · ${display.shortLabel.toUpperCase()}`}
      />
    );
  }
  return <EnvironmentBadge env={env} />;
}

function accountDisplayTitle(acc: PortfolioAccountSummary): string {
  const id = acc.account_id ?? acc.account;
  if (acc.environment === 'paper') return 'MEXC Futures Paper';
  if (acc.environment === 'demo') {
    return acc.is_active_account === false
      ? `Exness Demo #${id} (Lịch sử cũ)`
      : `Exness Demo #${id}`;
  }
  if (acc.environment === 'live') return `Exness Live #${id}`;
  return acc.account;
}

function PerformanceEquitySvg({
  points,
  accountLabel,
  currency,
}: {
  points: PortfolioEquityPoint[];
  accountLabel: string;
  currency: string | null;
}) {
  const {
    activeOffsetLabel,
    formatDateTime: fmtDateTime,
    formatMonthDay: fmtMonthDay,
  } = useTimezone();
  if (points.length < 2) {
    return (
      <div className="flex h-[180px] items-center justify-center rounded-lg border border-border-subtle bg-surface-2 px-4 text-xs text-text-muted">
        Chưa đủ điểm dữ liệu để vẽ đường vốn theo lệnh đóng.
      </div>
    );
  }

  const W = 680;
  const H = 200;
  const padL = 62;
  const padR = 18;
  const padT = 18;
  const padB = 28;

  const vals = points.map((p) => p.equity);
  const rawMin = Math.min(...vals);
  const rawMax = Math.max(...vals);
  const pad = Math.max((rawMax - rawMin) * 0.15, 10);
  const minEq = rawMin - pad;
  const maxEq = rawMax + pad;

  const xAt = (i: number) => padL + (i / Math.max(1, points.length - 1)) * (W - padL - padR);
  const yAt = (v: number) =>
    padT + ((maxEq - v) / Math.max(1e-6, maxEq - minEq)) * (H - padT - padB);

  const linePath = points
    .map((p, i) => `${i === 0 ? 'M' : 'L'}${xAt(i).toFixed(1)},${yAt(p.equity).toFixed(1)}`)
    .join(' ');
  const areaPath = `${linePath} L${xAt(points.length - 1).toFixed(1)},${H - padB} L${xAt(0).toFixed(1)},${H - padB} Z`;

  const yTicks = [maxEq, (maxEq + minEq) / 2, minEq];

  return (
    <div className="flex flex-col gap-2">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="h-auto w-full select-none"
        role="img"
        aria-label={`Biểu đồ đường vốn tài khoản ${accountLabel} (${currency ?? 'N/A'}), từ ${formatAccountMoney(points[0].equity, currency)} đến ${formatAccountMoney(points[points.length - 1].equity, currency)}`}
      >
        <title>Đường vốn {accountLabel}</title>
        <defs>
          <linearGradient id="perfEqGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="var(--info)" stopOpacity="0.28" />
            <stop offset="100%" stopColor="var(--info)" stopOpacity="0.02" />
          </linearGradient>
        </defs>

        {yTicks.map((tv, idx) => {
          const y = yAt(tv);
          return (
            <g key={idx}>
              <line
                x1={padL}
                y1={y}
                x2={W - padR}
                y2={y}
                stroke="var(--border-subtle)"
                strokeDasharray="3 3"
                strokeWidth={1}
              />
              <text
                x={padL - 8}
                y={y + 3.5}
                textAnchor="end"
                fill="var(--text-secondary)"
                fontSize={10}
                fontFamily="var(--font-mono)"
              >
                {Math.round(tv).toLocaleString('en-US')}
              </text>
            </g>
          );
        })}

        <path d={areaPath} fill="url(#perfEqGrad)" />
        <path d={linePath} fill="none" stroke="var(--info)" strokeWidth={2.2} />

        {points.map((p, i) => {
          const label = p.time ? fmtMonthDay(p.time, { fallback: 'Start' }) : 'Start';
          const showLabel =
            i === 0 || i === points.length - 1 || i === Math.floor(points.length / 2);
          return (
            <g key={i}>
              <circle cx={xAt(i)} cy={yAt(p.equity)} r={3} fill="var(--info)" />
              {showLabel && (
                <text
                  x={xAt(i)}
                  y={H - 8}
                  textAnchor="middle"
                  fill="var(--text-secondary)"
                  fontSize={10}
                  fontWeight={600}
                  fontFamily="var(--font-mono)"
                >
                  {label}
                </text>
              )}
            </g>
          );
        })}
      </svg>

      <details className="rounded-lg border border-border-subtle bg-surface-2 px-3 py-2 text-xs">
        <summary className="cursor-pointer font-semibold text-text-secondary hover:text-text-primary">
          Bảng số liệu đường vốn ({points.length} mốc)
        </summary>
        <div className="mt-2 overflow-x-auto">
          <table className="w-full border-collapse text-left font-mono text-[11px]">
            <thead>
              <tr className="border-b border-border-base text-text-muted">
                <th className="py-1 pr-3">Thời gian ({activeOffsetLabel})</th>
                <th className="py-1 text-right">Equity ({currency ?? '—'})</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle">
              {points.map((pt, idx) => (
                <tr key={idx}>
                  <td className="py-1 pr-3 text-text-secondary">
                    {pt.time ? fmtDateTime(pt.time, { includeTz: false }) : 'Baseline'}
                  </td>
                  <td className="py-1 text-right text-text-primary tabular-nums">
                    {formatAccountMoney(pt.equity, currency)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

function ValidationEquityDrawdownSvg({ points }: { points: ValidationEquityPoint[] }) {
  const W = 720;
  const H = 240;
  const padL = 58;
  const padR = 24;
  const eqTop = 18;
  const eqBottom = 148;
  const ddTop = 166;
  const ddBottom = 212;

  const minEq = Math.min(...points.map((p) => p.equity)) - 120;
  const maxEq = Math.max(...points.map((p) => p.equity)) + 120;
  const minDd = Math.min(...points.map((p) => p.drawdownPct), -8);

  const xAt = (i: number) => padL + (i / Math.max(1, points.length - 1)) * (W - padL - padR);
  const yEq = (v: number) =>
    eqTop + ((maxEq - v) / Math.max(1e-6, maxEq - minEq)) * (eqBottom - eqTop);
  const yDd = (dd: number) =>
    ddTop + (Math.abs(dd) / Math.max(1, Math.abs(minDd))) * (ddBottom - ddTop);

  const linePath = points
    .map((p, i) => `${i === 0 ? 'M' : 'L'}${xAt(i).toFixed(1)},${yEq(p.equity).toFixed(1)}`)
    .join(' ');
  const areaPath = `${linePath} L${xAt(points.length - 1).toFixed(1)},${eqBottom} L${xAt(0).toFixed(1)},${eqBottom} Z`;

  return (
    <div className="flex flex-col gap-2">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="h-auto w-full select-none"
        role="img"
        aria-label="Biểu đồ Equity OOS và Drawdown theo Walk-Forward Purged 5 Folds (Dữ liệu minh họa)"
      >
        <title>Equity OOS và Drawdown Walk-Forward (Minh họa)</title>
        <defs>
          <linearGradient id="valEqGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="var(--bull)" stopOpacity="0.28" />
            <stop offset="100%" stopColor="var(--bull)" stopOpacity="0.02" />
          </linearGradient>
        </defs>

        {[maxEq, (maxEq + minEq) / 2, minEq].map((val, idx) => {
          const y = yEq(val);
          return (
            <g key={idx}>
              <line
                x1={padL}
                y1={y}
                x2={W - padR}
                y2={y}
                stroke="var(--border-subtle)"
                strokeDasharray="3 3"
                strokeWidth={1}
              />
              <text
                x={padL - 8}
                y={y + 3.5}
                textAnchor="end"
                fill="var(--text-secondary)"
                fontSize={10}
                fontFamily="var(--font-mono)"
              >
                ${Math.round(val).toLocaleString('en-US')}
              </text>
            </g>
          );
        })}

        <path d={areaPath} fill="url(#valEqGrad)" />
        <path d={linePath} fill="none" stroke="var(--bull)" strokeWidth={2.2} />

        {/* Drawdown baseline */}
        <line
          x1={padL}
          y1={ddTop}
          x2={W - padR}
          y2={ddTop}
          stroke="var(--border-base)"
          strokeWidth={1}
        />
        <text
          x={padL - 8}
          y={ddTop + 10}
          textAnchor="end"
          fill="var(--text-muted)"
          fontSize={9.5}
          fontFamily="var(--font-mono)"
        >
          DD %
        </text>

        {points.map((p, i) => {
          const cx = xAt(i);
          const cy = yEq(p.equity);
          const barH = Math.max(2, yDd(p.drawdownPct) - ddTop);
          return (
            <g key={p.label}>
              <circle cx={cx} cy={cy} r={3.2} fill="var(--bull)" />
              <rect
                x={cx - 10}
                y={ddTop}
                width={20}
                height={barH}
                fill="var(--bear)"
                opacity={0.7}
                rx={2}
              />
              <text
                x={cx}
                y={H - 6}
                textAnchor="middle"
                fill="var(--text-secondary)"
                fontSize={10.5}
                fontWeight={600}
                fontFamily="var(--font-mono)"
              >
                {p.label}
              </text>
            </g>
          );
        })}
      </svg>

      <details className="rounded-lg border border-border-subtle bg-surface-2 px-3 py-2 text-xs">
        <summary className="cursor-pointer font-semibold text-text-secondary hover:text-text-primary">
          Bảng số liệu Equity &amp; Drawdown OOS ({points.length} mốc)
        </summary>
        <div className="mt-2 overflow-x-auto">
          <table className="w-full border-collapse text-left font-mono text-[11px]">
            <thead>
              <tr className="border-b border-border-base text-text-muted">
                <th className="py-1 pr-3">Mốc Fold</th>
                <th className="py-1 pr-3 text-right">Equity OOS</th>
                <th className="py-1 text-right">Drawdown</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle">
              {points.map((pt) => (
                <tr key={pt.label}>
                  <td className="py-1 pr-3 text-text-secondary">{pt.label}</td>
                  <td className="py-1 pr-3 text-right text-text-primary tabular-nums">
                    {formatUsdSigned(pt.equity)}
                  </td>
                  <td className="py-1 text-right text-[var(--bear-text)] tabular-nums">
                    {pt.drawdownPct.toFixed(1)}%
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

function matchesAnalyticsScope(acc: PortfolioAccountSummary, envFilter: EnvFilter): boolean {
  if (envFilter === 'all') return true;
  if (envFilter === 'paper') {
    return acc.environment === 'paper' || (acc.environment === 'shadow' && acc.currency === 'USDT');
  }
  if (envFilter === 'demo') {
    return (
      acc.environment === 'demo' ||
      acc.environment === 'live' ||
      (acc.environment === 'shadow' && acc.currency === 'USD')
    );
  }
  return acc.environment === envFilter;
}

export function AnalyticsPage({
  envFilter,
  controls = [],
  haltedAll = false,
  onNavigate,
}: AnalyticsPageProps) {
  const [demoMode, setDemoMode] = useState<boolean>(() => {
    const params = new URLSearchParams(window.location.search);
    return params.get('demo') === '1';
  });
  const [tab, setTab] = useState<AnalyticsTab>(() => {
    const params = new URLSearchParams(window.location.search);
    return params.get('tab') === 'validation' ? 'validation' : 'performance';
  });

  const [data, setData] = useState<AnalyticsSummaryResponse | null>(
    demoMode ? DEMO_ANALYTICS_SUMMARY : null,
  );
  const [loading, setLoading] = useState(!demoMode);
  const [error, setError] = useState<string | null>(null);
  const [selectedCurveIdx, setSelectedCurveIdx] = useState(0);

  const loadAnalytics = useCallback(async () => {
    if (demoMode) {
      const accounts = DEMO_ANALYTICS_SUMMARY.accounts.filter((a) =>
        matchesAnalyticsScope(a, envFilter),
      );
      setData({ ...DEMO_ANALYTICS_SUMMARY, environment: envFilter, accounts });
      setLoading(false);
      setError(null);
      return;
    }

    setLoading(true);
    setError(null);
    try {
      const res = await fetchAnalyticsSummary('all');
      setData({
        ...res,
        environment: envFilter,
        accounts: res.accounts.filter((a) => matchesAnalyticsScope(a, envFilter)),
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Không tải được dữ liệu hiệu suất');
      setData(null);
    } finally {
      setLoading(false);
    }
  }, [demoMode, envFilter]);

  useEffect(() => {
    loadAnalytics();
  }, [loadAnalytics]);

  const accountsWithCurves = useMemo(
    () =>
      (data?.accounts ?? []).filter(
        (a) => Array.isArray(a.equity_curve) && a.equity_curve.length >= 2,
      ),
    [data],
  );
  const activeCurveAccount = accountsWithCurves[selectedCurveIdx] ?? accountsWithCurves[0] ?? null;
  const threshold = data?.low_sample_threshold ?? 100;
  const vr = ILLUSTRATIVE_VALIDATION_REPORT;

  return (
    <div className="flex flex-col gap-4">
      {/* Header + Tab Switcher */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="font-display text-xl font-bold leading-tight text-text-primary">
            Hiệu suất &amp; Validation / Backtest
          </h1>
          <p className="mt-1 text-xs text-text-muted">
            Expectancy, Fee Drag, cảnh báo mẫu thấp (n &lt; {threshold}) · Walk-Forward Purged,
            DSR/PBO, Holdout và Stress Slippage 2x/3x
          </p>
        </div>

        <div className="flex min-w-0 max-w-full items-center gap-2">
          <StretchyTabs
            ariaLabel="Chế độ xem Hiệu suất và Validation"
            value={tab}
            onChange={setTab}
            items={[
              { id: 'performance', label: 'Hiệu suất Paper / Demo' },
              { id: 'validation', label: 'Validation & Backtest' },
            ]}
          />
        </div>
      </div>

      {tab === 'performance' ? (
        <>
          {/* Cost & provenance notice */}
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-warn-border bg-warn-bg px-4 py-3 text-xs text-[var(--warn-text)]">
            <div className="flex items-start gap-2.5">
              <AlertTriangle size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
              <div>
                <strong>Lưu ý dữ liệu chi phí &amp; tách biệt tài khoản:</strong> Các tài khoản khác
                tiền tệ (USDT vs USD) không cộng gộp. Forex Exness thiếu chuỗi swap lịch sử đầy đủ
                theo kỳ đóng; đọc quyền bật/tắt Live từ Rủi ro &amp; Dừng.
              </div>
            </div>
            <div className="flex items-center gap-2">
              {demoMode && (
                <button
                  type="button"
                  onClick={() => setDemoMode(false)}
                  className="min-h-[44px] rounded border border-warn-border bg-surface-1 px-2.5 py-1 font-semibold text-text-primary hover:bg-surface-2"
                >
                  Chuyển API thật
                </button>
              )}
              <button
                type="button"
                onClick={() => setTab('validation')}
                className="inline-flex min-h-[44px] items-center gap-1 rounded border border-warn-border bg-surface-1 px-2.5 py-1 font-semibold text-text-primary hover:bg-surface-2"
              >
                <span>Mở Validation &amp; Backtest</span>
                <ArrowRight size={12} aria-hidden="true" />
              </button>
            </div>
          </div>

          {error && (
            <div
              role="alert"
              className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-bear-border bg-bear-bg px-4 py-3 text-xs text-[var(--bear-text)]"
            >
              <div className="flex items-center gap-2">
                <AlertTriangle size={16} className="shrink-0" aria-hidden="true" />
                <span>
                  <strong>Lỗi API Hiệu suất:</strong> {error}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={loadAnalytics}
                  className="inline-flex min-h-[44px] items-center gap-1 rounded border border-bear-border bg-surface-1 px-2.5 py-1 font-semibold text-text-primary hover:bg-surface-2"
                >
                  <RefreshCw size={12} aria-hidden="true" />
                  <span>Thử lại</span>
                </button>
                <button
                  type="button"
                  onClick={() => setDemoMode(true)}
                  className="min-h-[44px] rounded border border-warn-border bg-warn-bg px-2.5 py-1 font-semibold text-[var(--warn-text)]"
                >
                  Xem dữ liệu minh họa
                </button>
              </div>
            </div>
          )}

          {loading ? (
            <div
              className="flex flex-col gap-3"
              role="status"
              aria-label="Đang tải tóm tắt hiệu suất"
            >
              <ShimmerText active className="text-xs font-semibold">
                Đang tổng hợp Expectancy R &amp; Fee Drag (tách riêng USDT / USD)…
              </ShimmerText>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
                {[0, 1, 2].map((idx) => (
                  <div
                    key={idx}
                    className="h-44 animate-pulse rounded-xl border border-border-base bg-surface-1"
                  />
                ))}
              </div>
            </div>
          ) : !error && (!data || data.accounts.length === 0) ? (
            <div className="flex items-start gap-3 rounded-xl border border-border-base bg-surface-1 p-5 text-xs text-text-secondary">
              <Inbox size={18} className="mt-0.5 shrink-0 text-text-muted" aria-hidden="true" />
              <div>
                <strong className="block text-sm text-text-primary">
                  Chưa có dữ liệu tài khoản cho bộ lọc hiện tại
                </strong>
                <p className="mt-1 text-text-muted">
                  Chọn môi trường khác trên Topbar hoặc chuyển sang tab Validation &amp; Backtest.
                </p>
              </div>
            </div>
          ) : (
            <>
              {/* Segregated Account Cards */}
              <section
                aria-label="Hiệu suất tách biệt theo tài khoản và tiền tệ"
                className="grid grid-cols-1 gap-3 md:grid-cols-2"
              >
                {data?.accounts.map((acc) => {
                  const lowSample = isLowSampleAccount(acc, threshold);
                  const pnlPos = typeof acc.realized_pnl === 'number' && acc.realized_pnl > 0;
                  const pnlNeg = typeof acc.realized_pnl === 'number' && acc.realized_pnl < 0;
                  const expPos = typeof acc.expectancy_r === 'number' && acc.expectancy_r > 0;
                  const expNeg = typeof acc.expectancy_r === 'number' && acc.expectancy_r < 0;
                  const liveControl = controls.find((c) => c.environment === 'forex_live');
                  const liveDisplay = getRuntimeControlDisplay(liveControl, haltedAll);

                  return (
                    <article
                      key={`${acc.environment}-${acc.account_id ?? acc.account}-${acc.currency ?? 'none'}`}
                      className="flex flex-col gap-3 rounded-xl border border-border-base bg-surface-1 p-4"
                    >
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div>
                          <div className="flex items-center gap-2">
                            <h2 className="text-sm font-bold text-text-primary">
                              {accountDisplayTitle(acc)}
                            </h2>
                            <span className="rounded border border-border-subtle bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-text-muted">
                              {acc.currency ?? 'N/A'}
                            </span>
                          </div>
                          <p className="mt-0.5 font-mono text-[11px] text-text-muted">
                            {acc.cost_basis ?? 'provenance_pending'}
                          </p>
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <AccountEnvBadge
                            env={acc.environment}
                            liveControl={liveControl}
                            haltedAll={haltedAll}
                          />
                          <span className="rounded border border-border-base bg-surface-3 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-text-secondary">
                            Đóng: {acc.closed_trades}
                          </span>
                          <span
                            className={`rounded border px-1.5 py-0.5 font-mono text-[11px] font-semibold ${
                              acc.independent_sample_count != null &&
                              acc.independent_sample_count >= threshold
                                ? 'border-bull-border bg-bull-bg text-bull'
                                : 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
                            }`}
                          >
                            Độc lập:{' '}
                            {acc.independent_sample_count == null
                              ? 'Chưa xác minh'
                              : `${acc.independent_sample_count}/${threshold}`}
                          </span>
                        </div>
                      </div>

                      {acc.environment !== 'shadow' && (
                        <div className="grid grid-cols-2 gap-2.5 rounded-lg border border-border-base bg-surface-2 px-3 py-2.5">
                          <div>
                            <div className="text-[11px] text-text-muted">Equity hiện tại</div>
                            <div className="mt-0.5 font-mono text-base font-bold text-text-primary tabular-nums">
                              {formatAccountMoney(acc.equity ?? acc.balance, acc.currency)}
                            </div>
                          </div>
                          <div>
                            <div className="text-[11px] text-text-muted">Balance chốt</div>
                            <div className="mt-0.5 font-mono text-base font-semibold text-text-secondary tabular-nums">
                              {formatAccountMoney(acc.balance, acc.currency)}
                            </div>
                          </div>
                        </div>
                      )}

                      {(() => {
                        const isVerifiedOk =
                          !lowSample &&
                          acc.independent_sample_count != null &&
                          acc.independent_sample_count >= threshold;
                        const pct =
                          acc.independent_sample_count == null
                            ? 100
                            : Math.min(
                                100,
                                Math.round((acc.independent_sample_count / threshold) * 100),
                              );
                        const boxText = isVerifiedOk
                          ? `Đủ mẫu độc lập: ${acc.independent_sample_count} / ${threshold} sự kiện độc lập (trên tổng ${acc.closed_trades} lệnh đóng). Đủ điều kiện đọc xu hướng thống kê.`
                          : sampleWarning(acc, threshold);
                        return (
                          <div
                            className={`flex flex-col gap-2 rounded-lg border px-3 py-2 text-[11px] font-medium ${
                              isVerifiedOk
                                ? 'border-bull-border bg-bull-bg text-bull'
                                : 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
                            }`}
                          >
                            <div className="flex items-start gap-1.5">
                              {isVerifiedOk ? (
                                <CheckCircle2 size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
                              ) : (
                                <ShieldAlert size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
                              )}
                              <span>{boxText}</span>
                            </div>
                            <div className="h-1.5 w-full overflow-hidden rounded-full border border-border-base bg-surface-3">
                              <div
                                className={`h-full rounded-full ${
                                  isVerifiedOk ? 'bg-bull' : 'bg-warn'
                                }`}
                                style={{ width: `${pct}%` }}
                              />
                            </div>
                          </div>
                        );
                      })()}

                      {acc.environment === 'live' && (
                        <div className="flex items-center gap-1.5 rounded-lg border border-bear-border/70 bg-bear-bg px-2.5 py-1.5 text-[11px] text-[var(--bear-text)]">
                          <Lock size={12} className="shrink-0" aria-hidden="true" />
                          <span>
                            {liveDisplay.isOpen && !haltedAll
                              ? 'Công tắc Live đang bật; quyền mở mới tiền thật cần xác minh riêng.'
                              : `Tài khoản Live (${liveDisplay.label}) · Chỉ đọc lịch sử đối soát.`}
                          </span>
                        </div>
                      )}

                      <div className="grid grid-cols-2 gap-2.5">
                        <div className="rounded-lg border border-border-subtle bg-surface-2 p-2.5">
                          <div className="text-[11px] text-text-muted">Realized PnL</div>
                          <div
                            className={`mt-0.5 font-mono text-base font-bold tabular-nums ${
                              pnlPos
                                ? 'text-[var(--bull-text)]'
                                : pnlNeg
                                  ? 'text-[var(--bear-text)]'
                                  : 'text-text-primary'
                            }`}
                          >
                            {acc.realized_pnl !== null
                              ? formatAccountMoney(acc.realized_pnl, acc.currency, { signed: true })
                              : 'unavailable'}
                          </div>
                        </div>

                        <div className="rounded-lg border border-border-subtle bg-surface-2 p-2.5">
                          <div className="text-[11px] text-text-muted">Expectancy (Mean R)</div>
                          <div
                            className={`mt-0.5 font-mono text-base font-bold tabular-nums ${
                              expPos
                                ? 'text-[var(--bull-text)]'
                                : expNeg
                                  ? 'text-[var(--bear-text)]'
                                  : 'text-text-secondary'
                            }`}
                          >
                            {formatExpectancyR(acc.expectancy_r)}
                          </div>
                        </div>

                        <div className="rounded-lg border border-border-subtle bg-surface-2 p-2.5">
                          <div className="text-[11px] text-text-muted">Fee Drag (Chi phí thực tế)</div>
                          {acc.fee_drag == null ? (
                            <div className="mt-1 flex flex-col items-start gap-1">
                              <span className="inline-flex items-center rounded border border-warn-border bg-warn-bg px-1.5 py-0.5 font-mono text-[11px] font-semibold text-[var(--warn-text)]">
                                unavailable · Thiếu dữ liệu chi phí
                              </span>
                              <button
                                type="button"
                                onClick={() => onNavigate('data')}
                                className="text-left text-[11px] text-[var(--info-text)] underline hover:opacity-90"
                              >
                                Kiểm tra tại Dữ liệu &amp; Độ phủ →
                              </button>
                            </div>
                          ) : (
                            <div className="mt-0.5 font-mono text-sm font-bold text-[var(--warn-text)] tabular-nums">
                              {formatFeeDrag(
                                acc.fee_drag,
                                acc.fee_sample_count,
                                acc.closed_trades,
                                acc.currency,
                              )}
                            </div>
                          )}
                        </div>

                        <div className="rounded-lg border border-border-subtle bg-surface-2 p-2.5">
                          <div className="text-[11px] text-text-muted">Max Drawdown</div>
                          <div className="mt-0.5 font-mono text-sm font-bold text-[var(--bear-text)] tabular-nums">
                            {acc.max_drawdown !== null
                              ? `-${formatAccountMoney(Math.abs(acc.max_drawdown), acc.currency)}`
                              : 'unavailable'}
                          </div>
                        </div>
                      </div>
                    </article>
                  );
                })}
              </section>

              <section
                aria-label="Quy chuẩn hiển thị unavailable"
                className="rounded-xl border border-info-border bg-surface-2 p-3.5 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <strong className="text-[var(--info-text)]">
                    Quy chuẩn hiển thị <code>unavailable</code> (Hiệu suất &amp; Strategy Registry)
                  </strong>
                  <span className="rounded border border-border-base bg-surface-3 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-text-secondary">
                    Không tính là Đạt / Trượt
                  </span>
                </div>
                <div className="mt-2 flex flex-col gap-1.5 text-[11px]">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-text-muted">DSR / PBO / Holdout</span>
                    <span className="rounded border border-warn-border bg-warn-bg px-1.5 py-0.5 font-mono font-semibold text-[var(--warn-text)]">
                      unavailable · Chưa nối API validation
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-text-muted">Hướng xử lý</span>
                    <span className="text-text-secondary">
                      Chạy pipeline validation OOS hoặc đồng bộ swap/funding trước khi đọc gate.
                    </span>
                  </div>
                </div>
              </section>

              {/* Equity Curve Panel */}
              <section className="rounded-xl border border-border-base bg-surface-1 p-4">
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="text-sm font-bold text-text-primary">
                      Đường Vốn Theo Lệnh Đóng (Closed-Trade Balance)
                    </h2>
                    <p className="text-xs text-text-muted">
                      Không cộng gộp tài khoản khác tiền tệ · Equity mark-to-market gắn cờ
                      unavailable nghĩa là chưa đủ dữ liệu để tính, không phải bằng 0; equity
                      mark-to-market cần mark mới.
                    </p>
                  </div>
                  {accountsWithCurves.length > 1 && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      {accountsWithCurves.map((acc, idx) => (
                        <button
                          key={`${acc.environment}-${acc.account}`}
                          type="button"
                          onClick={() => setSelectedCurveIdx(idx)}
                          className={`rounded-md border px-2.5 py-1 font-mono text-[11px] font-semibold ${
                            idx === selectedCurveIdx
                              ? 'border-bull-border bg-bull-bg text-[var(--bull-text)]'
                              : 'border-border-base bg-surface-2 text-text-secondary hover:text-text-primary'
                          }`}
                        >
                          {acc.environment.toUpperCase()} · {acc.account}
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                {activeCurveAccount && activeCurveAccount.equity_curve ? (
                  <PerformanceEquitySvg
                    points={activeCurveAccount.equity_curve}
                    accountLabel={`${activeCurveAccount.environment.toUpperCase()} ${activeCurveAccount.account}`}
                    currency={activeCurveAccount.currency}
                  />
                ) : (
                  <div className="rounded-lg border border-border-subtle bg-surface-2 p-4 text-xs text-text-muted">
                    Các tài khoản đang lọc chưa có chuỗi đường vốn đóng lệnh hợp lệ (`equity_curve:
                    unavailable`).
                  </div>
                )}
              </section>

              <section
                aria-label="Quy chuẩn hiển thị unavailable"
                className="rounded-xl border border-info-border bg-surface-2 p-3.5 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <strong className="text-[var(--info-text)]">
                    Quy chuẩn hiển thị <code>unavailable</code> (Hiệu suất &amp; Strategy Registry)
                  </strong>
                  <span className="rounded border border-border-base bg-surface-3 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-text-secondary">
                    Không tính là Đạt / Trượt
                  </span>
                </div>
                <div className="mt-2 flex flex-col gap-1.5 text-[11px]">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-text-muted">DSR / PBO / Holdout</span>
                    <span className="rounded border border-warn-border bg-warn-bg px-1.5 py-0.5 font-mono font-semibold text-[var(--warn-text)]">
                      unavailable · Chưa nối API validation
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-text-muted">Hướng xử lý</span>
                    <span className="text-text-secondary">
                      Chạy pipeline validation OOS hoặc đồng bộ swap/funding trước khi đọc gate.
                    </span>
                  </div>
                </div>
              </section>
            </>
          )}
        </>
      ) : (
        /* Validation & Backtest Tab (C5) */
        <>
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-warn-border bg-warn-bg px-4 py-3 text-xs text-[var(--warn-text)]">
            <div className="flex items-start gap-2.5">
              <AlertTriangle size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
              <div>
                <strong>DỮ LIỆU MINH HỌA (Không phải kết quả thực hay bằng chứng Holdout):</strong>{' '}
                Holdout cuối: {vr.holdoutStatus} · Universe: {vr.universe} · Cost profile:{' '}
                {vr.costProfile}
              </div>
            </div>
            <button
              type="button"
              onClick={() => onNavigate('strategies')}
              className="min-h-[44px] rounded border border-warn-border bg-surface-1 px-2.5 py-1 font-semibold text-text-primary hover:bg-surface-2"
            >
              Strategy Registry
            </button>
          </div>

          {/* 4 Summary Cards */}
          <section
            aria-label="Chỉ số tóm tắt Validation"
            className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4"
          >
            <article className="rounded-xl border border-border-base bg-surface-1 p-4">
              <div className="text-[11px] font-medium text-text-muted">Equity OOS (Minh họa)</div>
              <div className="mt-1 font-mono text-xl font-bold text-[var(--bull-text)] tabular-nums">
                {formatUsdSigned(vr.summary.equityEnd)}
              </div>
              <div className="mt-1 font-mono text-[11px] text-text-secondary">
                Từ {formatUsdSigned(vr.summary.equityStart)} (+{vr.summary.returnPct}%)
              </div>
            </article>

            <article className="rounded-xl border border-border-base bg-surface-1 p-4">
              <div className="text-[11px] font-medium text-text-muted">Max Drawdown (Minh họa)</div>
              <div className="mt-1 font-mono text-xl font-bold text-[var(--bear-text)] tabular-nums">
                {vr.summary.maxDrawdownPct}%
              </div>
              <div className="mt-1 font-mono text-[11px] text-text-secondary">
                Sharpe OOS {vr.summary.sharpeOos} · {vr.summary.totalTrades} trades
              </div>
            </article>

            <article className="rounded-xl border border-border-base bg-surface-1 p-4">
              <div className="text-[11px] font-medium text-text-muted">DSR / PBO (Minh họa)</div>
              <div className="mt-1 font-mono text-xl font-bold text-text-primary tabular-nums">
                {vr.summary.dsr} / {vr.summary.pboPct}%
              </div>
              <div className="mt-1 font-mono text-[11px] text-text-secondary">
                {vr.totalTrials} trials · Cổng DSR &gt;= 0.90
              </div>
            </article>

            <article className="rounded-xl border border-border-base bg-surface-1 p-4">
              <div className="text-[11px] font-medium text-text-muted">
                Turnover / Phơi nhiễm TB
              </div>
              <div className="mt-1 font-mono text-xl font-bold text-text-primary tabular-nums">
                {vr.summary.turnoverAnnual} / {vr.summary.avgExposurePct}%
              </div>
              <div className="mt-1 font-mono text-[11px] text-text-secondary">
                Holdout tách riêng walk-forward
              </div>
            </article>
          </section>

          {/* Pre-registered Gates */}
          <section className="rounded-xl border border-border-base bg-surface-1 p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-bold text-text-primary">
                  Cổng Kiểm Chứng Đặt Trước (Khóa bằng version/hash)
                </h2>
                <p className="text-xs text-text-muted">
                  Không nới ngưỡng sau khi xem kết quả · Đạt cổng vẫn không tự bật Live · Chỉ số mẫu
                  hiện tại là Dữ liệu minh họa
                </p>
              </div>
              <span className="rounded border border-warn-border bg-warn-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-[var(--warn-text)]">
                DỮ LIỆU MINH HỌA
              </span>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-border-base text-[11px] font-semibold uppercase tracking-wide text-text-muted">
                    <th className="py-2 pr-3">Điều kiện cổng</th>
                    <th className="py-2 pr-3">Quan sát hiện tại</th>
                    <th className="py-2 pr-3">Ngưỡng bắt buộc</th>
                    <th className="py-2 text-right">Trạng thái</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-subtle">
                  {vr.gates.map((g) => (
                    <tr key={g.id}>
                      <td className="py-2.5 pr-3 font-semibold text-text-primary">{g.title}</td>
                      <td className="py-2.5 pr-3 text-text-secondary">
                        <div>{g.observed}</div>
                        {typeof g.progressPct === 'number' && (
                          <div
                            className="mt-1.5 h-1.5 w-full max-w-[220px] overflow-hidden rounded-full bg-surface-3"
                            role="progressbar"
                            aria-valuenow={g.progressPct}
                            aria-valuemin={0}
                            aria-valuemax={100}
                            aria-label={`Tiến độ ${g.title}`}
                          >
                            <div
                              className="h-full rounded-full bg-[var(--warn)]"
                              style={{ width: `${g.progressPct}%` }}
                            />
                          </div>
                        )}
                      </td>
                      <td className="py-2.5 pr-3 font-mono text-[11px] text-text-secondary">
                        {g.expected}
                      </td>
                      <td className="py-2.5 text-right">
                        <GateStatusPill status={g.status} label={g.statusLabel} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          {/* OOS Equity & Drawdown Chart */}
          <section className="rounded-xl border border-border-base bg-surface-1 p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-bold text-text-primary">
                  Đường Vốn &amp; Drawdown OOS (Dữ liệu minh họa · Walk-Forward)
                </h2>
                <p className="text-xs text-text-muted">
                  Signal close → next open, gap stop theo open, ưu tiên SL khi cùng nến, không mô
                  phỏng thanh khoản ngoài spec
                </p>
              </div>
              <span className="rounded border border-warn-border bg-warn-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-[var(--warn-text)]">
                Dữ liệu minh họa · {vr.folds.length} Folds Purged
              </span>
            </div>
            <ValidationEquityDrawdownSvg points={vr.equityCurve} />
          </section>

          {/* Folds & Stress 2x/3x */}
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-[1.45fr_1fr]">
            <section className="rounded-xl border border-border-base bg-surface-1 p-4">
              <div className="mb-3">
                <h2 className="text-sm font-bold text-text-primary">
                  Kết quả theo Fold (Purged Walk-Forward)
                </h2>
                <p className="text-xs text-text-muted">
                  Embargo theo holding horizon tối đa · Warmup chỉ dùng dữ liệu quá khứ
                </p>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-border-base text-[11px] font-semibold uppercase tracking-wide text-text-muted">
                      <th className="py-2 pr-2">Fold</th>
                      <th className="py-2 pr-2">Train → Test (OOS · UTC)</th>
                      <th className="py-2 pr-2">Purge / Embargo</th>
                      <th className="py-2 pr-2 text-right">Trades</th>
                      <th className="py-2 pr-2 text-right">Return</th>
                      <th className="py-2 pr-2 text-right">Max DD</th>
                      <th className="py-2 text-right">Sharpe</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border-subtle">
                    {vr.folds.map((fl) => (
                      <tr key={fl.fold}>
                        <td className="py-2 pr-2 font-semibold text-text-primary">{fl.fold}</td>
                        <td className="py-2 pr-2 font-mono text-[11px] text-text-secondary whitespace-nowrap">
                          {fl.trainRange} → {fl.testRange}
                        </td>
                        <td className="py-2 pr-2 text-[11px] text-text-muted">{fl.purgeEmbargo}</td>
                        <td className="py-2 pr-2 text-right font-mono tabular-nums">{fl.trades}</td>
                        <td className="py-2 pr-2 text-right font-mono font-semibold text-[var(--bull-text)] tabular-nums">
                          +{fl.returnPct.toFixed(2)}%
                        </td>
                        <td className="py-2 pr-2 text-right font-mono text-[var(--bear-text)] tabular-nums">
                          {fl.maxDdPct.toFixed(1)}%
                        </td>
                        <td className="py-2 text-right font-mono tabular-nums">
                          {fl.sharpe.toFixed(2)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            <section className="rounded-xl border border-border-base bg-surface-1 p-4">
              <div className="mb-3">
                <h2 className="text-sm font-bold text-text-primary">
                  Stress Slippage (2x / 3x) &amp; Cờ Thiếu Dữ Liệu
                </h2>
                <p className="text-xs text-text-muted">
                  Thiếu chuỗi chi phí lịch sử trả unavailable, không ngụy tạo số
                </p>
              </div>
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-border-base text-[11px] font-semibold uppercase tracking-wide text-text-muted">
                      <th className="py-2 pr-2">Kịch bản</th>
                      <th className="py-2 pr-2 text-right">Return</th>
                      <th className="py-2 pr-2 text-right">Sharpe</th>
                      <th className="py-2 text-right">Trạng thái</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border-subtle">
                    {vr.stressTests.map((st) => (
                      <tr key={st.level}>
                        <td className="py-2 pr-2">
                          <div className="font-semibold text-text-primary">{st.level}</div>
                          <div className="text-[11px] text-text-muted">{st.slippage}</div>
                        </td>
                        <td
                          className={`py-2 pr-2 text-right font-mono tabular-nums ${
                            st.returnPct === null
                              ? 'text-text-muted'
                              : 'font-semibold text-[var(--bull-text)]'
                          }`}
                        >
                          {st.returnPct !== null ? `+${st.returnPct.toFixed(2)}%` : 'unavailable'}
                        </td>
                        <td className="py-2 pr-2 text-right font-mono tabular-nums">
                          {st.sharpe !== null ? st.sharpe.toFixed(2) : '—'}
                        </td>
                        <td className="py-2 text-right">
                          <GateStatusPill
                            status={
                              st.status === 'ok'
                                ? 'pass'
                                : st.status === 'warn'
                                  ? 'insufficient'
                                  : 'unavailable'
                            }
                            label={st.status}
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        </>
      )}
    </div>
  );
}
