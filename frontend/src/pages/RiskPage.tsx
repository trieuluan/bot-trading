import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Lock,
  OctagonAlert,
  RefreshCw,
  RotateCcw,
  XCircle,
} from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { EnvironmentBadge } from '../components/shell/EnvironmentBadge';
import { EnvironmentControlPanel } from '../components/shell/EnvironmentControlPanel';
import { RiskCapsPanel } from '../components/shell/RiskCapsPanel';
import {
  fetchDemoHealth,
  fetchRiskEnvironments,
  fetchRiskStatus,
  formatAccountMoney,
  getRuntimeControlDisplay,
  type AccountCapitalsMap,
  type DemoHealthResponse,
  type ForexAccountsMap,
  type RiskEnvironmentTelemetry,
  type RiskEnvironmentsResponse,
  type RiskStatusResponse,
  type RuntimeControlItem,
  type RuntimeEnvId,
} from '../lib/c7-api';
import { defaultCapsFor, type RiskCapEnvId } from '../lib/risk-caps';
import { UNIFIED_PAIRS, type EnvFilter } from '../lib/shell-config';
import type { UnavailableField } from '../types/brain';

interface RiskPageProps {
  haltedAll: boolean;
  envFilter: EnvFilter;
  controls: RuntimeControlItem[];
  forexAccounts?: ForexAccountsMap;
  accountCapitals?: AccountCapitalsMap;
  controlsLoading: boolean;
  controlsError: string | null;
  onRefreshControls: () => Promise<void> | void;
  onOpenHaltModal: () => void;
}

interface PairRiskRow {
  symbol: string;
  display: string;
  env: 'paper' | 'demo' | 'shadow';
  envLabel: string;
  stepSize: string;
  riskPerTrade: string;
  portfolioCap: string;
  evalTone: 'ready' | 'no_signal' | 'unavailable';
  evalLabel: string;
}

const PAIR_RISK_ROWS: PairRiskRow[] = [
  {
    symbol: 'NEAR_USDT',
    display: 'NEAR/USDT',
    env: 'paper',
    envLabel: 'PAPER',
    stepSize: '1 NEAR',
    riskPerTrade: '0.5%',
    portfolioCap: '4.0%',
    evalTone: 'ready',
    evalLabel: 'READY · Donchian SHORT',
  },
  {
    symbol: 'EURUSD',
    display: 'EUR/USD',
    env: 'demo',
    envLabel: 'DEMO',
    stepSize: '0.01 lot',
    riskPerTrade: '0.5%',
    portfolioCap: '4.0%',
    evalTone: 'ready',
    evalLabel: 'READY · EMA Pullback SHORT',
  },
  {
    symbol: 'USDCHF',
    display: 'USD/CHF',
    env: 'demo',
    envLabel: 'DEMO',
    stepSize: '0.01 lot',
    riskPerTrade: '0.5%',
    portfolioCap: '4.0%',
    evalTone: 'ready',
    evalLabel: 'READY · BB Squeeze LONG',
  },
  {
    symbol: 'DOGE_USDT',
    display: 'DOGE/USDT',
    env: 'paper',
    envLabel: 'PAPER',
    stepSize: '10 DOGE',
    riskPerTrade: '0.5%',
    portfolioCap: '4.0%',
    evalTone: 'unavailable',
    evalLabel: 'unavailable · Thiếu funding',
  },
  {
    symbol: 'XAUUSD',
    display: 'XAU/USD',
    env: 'shadow',
    envLabel: 'SHADOW',
    stepSize: '0.01 lot',
    riskPerTrade: '0.5%',
    portfolioCap: '4.0%',
    evalTone: 'unavailable',
    evalLabel: 'unavailable · Thiếu swap lịch sử',
  },
  ...UNIFIED_PAIRS.filter(
    (p) =>
      !['NEAR_USDT', 'EURUSD', 'USDCHF', 'DOGE_USDT', 'XAUUSD'].includes(p.symbol),
  )
    .slice(0, 6)
    .map((p) => ({
      symbol: p.symbol,
      display: p.display,
      env: p.env,
      envLabel: p.envLabel,
      stepSize: p.market === 'futures' ? '0.001 / step' : '0.01 lot',
      riskPerTrade: '0.5%',
      portfolioCap: '4.0%',
      evalTone: 'no_signal' as const,
      evalLabel: 'NO_SIGNAL · Chờ đóng nến H4',
    })),
];

function asNumeric(field: UnavailableField | undefined): number | null {
  if (!field || field.status === 'unavailable') return null;
  return typeof field.value === 'number' && Number.isFinite(field.value)
    ? field.value
    : null;
}

function StatusPill({
  tone,
  label,
}: {
  tone: 'bull' | 'bear' | 'warn';
  label: string;
}) {
  if (tone === 'bull') {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-bull-border bg-bull-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-bull whitespace-nowrap">
        <CheckCircle2 size={11} aria-hidden="true" />
        <span>{label}</span>
      </span>
    );
  }
  if (tone === 'bear') {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-bear-border bg-bear-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-[var(--bear-text)] whitespace-nowrap">
        <XCircle size={11} aria-hidden="true" />
        <span>{label}</span>
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded border border-warn-border bg-warn-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-[var(--warn-text)] whitespace-nowrap">
      <Clock size={11} aria-hidden="true" />
      <span>{label}</span>
    </span>
  );
}

export function RiskPage({
  haltedAll,
  envFilter,
  controls,
  forexAccounts,
  accountCapitals,
  controlsLoading,
  controlsError,
  onRefreshControls,
  onOpenHaltModal,
}: RiskPageProps) {
  const [riskStatus, setRiskStatus] = useState<RiskStatusResponse | null>(null);
  const [riskEnvs, setRiskEnvs] = useState<RiskEnvironmentsResponse | null>(null);
  const [demoHealth, setDemoHealth] = useState<DemoHealthResponse | null>(null);
  const [selectedEnv, setSelectedEnv] = useState<RiskCapEnvId>('futures_paper');
  const [loading, setLoading] = useState(true);
  const [apiError, setApiError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    setApiError(null);
    const [riskRes, envRes, demoRes] = await Promise.allSettled([
      fetchRiskStatus(),
      fetchRiskEnvironments(),
      fetchDemoHealth(),
    ]);

    if (riskRes.status === 'fulfilled') {
      setRiskStatus(riskRes.value);
    } else {
      setRiskStatus(null);
      setApiError(
        riskRes.reason instanceof Error
          ? riskRes.reason.message
          : 'Không tải được /api/risk/status',
      );
    }

    if (envRes.status === 'fulfilled') {
      setRiskEnvs(envRes.value);
    } else {
      setRiskEnvs(null);
    }

    if (demoRes.status === 'fulfilled') {
      setDemoHealth(demoRes.value);
    } else {
      setDemoHealth(null);
    }

    setLoading(false);
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const stopMgmt = demoHealth?.stop_management_available;
  const stopMgmtTone: 'bull' | 'bear' | 'warn' =
    stopMgmt?.value === true
      ? 'bull'
      : stopMgmt?.value === false
        ? 'bear'
        : 'warn';
  const stopMgmtLabel =
    stopMgmt?.value === true
      ? 'stop_management: true'
      : stopMgmt?.value === false
        ? 'stop_management: false'
        : 'stop_management: unavailable';

  const intentCancel = demoHealth?.intent_cancellation_rate;
  const intentCancelText =
    intentCancel && intentCancel.status !== 'unavailable' && intentCancel.value !== null
      ? `${String(intentCancel.value)}%`
      : 'unavailable';

  const ENV_LIST: { id: RiskCapEnvId; title: string }[] = [
    { id: 'futures_paper', title: 'MEXC Futures Paper' },
    {
      id: 'forex_demo',
      title: `Exness Forex Demo${forexAccounts?.forex_demo ? ` (#${forexAccounts.forex_demo})` : ''}`,
    },
    {
      id: 'forex_live',
      title: `Exness Forex Live${forexAccounts?.forex_live ? ` (#${forexAccounts.forex_live})` : ''}`,
    },
  ];

  const buildEnvTelemetry = (envId: RiskCapEnvId): RiskEnvironmentTelemetry => {
    const live = riskEnvs?.environments?.[envId];
    if (live) return live;
    const def = defaultCapsFor(envId);
    const cap = accountCapitals?.[envId];
    const eq = cap?.equity ?? cap?.balance ?? null;
    return {
      environment: envId,
      account_id: cap?.account_id ?? null,
      currency: cap?.currency ?? (envId === 'futures_paper' ? 'USDT' : 'USD'),
      equity: eq,
      baseline_equity: cap?.initial_balance ?? eq,
      baseline_source: 'Đang đồng bộ từ API...',
      epoch_id: null,
      caps: {
        risk_per_trade_pct: Number((def.risk_per_trade * 100).toFixed(2)),
        risk_per_pair_pct: Number((def.risk_per_pair * 100).toFixed(2)),
        risk_total_pct: Number((def.risk_total * 100).toFixed(2)),
        beta_max: def.beta_max,
        gross_max: def.gross_max,
        daily_loss_pct: Number((def.daily_loss * 100).toFixed(2)),
        daily_loss_mode: def.daily_loss_mode,
      },
      open_count: cap?.open_positions ?? 0,
      pending_count: 0,
      staging_count: 0,
      risk_used_amount: 0,
      risk_used_pct: 0,
      daily_loss_pct: asNumeric(riskStatus?.daily_loss) ?? 0,
      notional_amount: 0,
      notional_ratio: 0,
      pair_breakdown: [],
      cluster: {
        kind: envId === 'futures_paper' ? 'btc_beta' : 'currency',
        beta_long: 0,
        beta_short: 0,
        beta_max: def.beta_max,
        currency_legs: [],
      },
      c6: {
        stop_management_available:
          envId === 'forex_demo' && typeof stopMgmt?.value === 'boolean' ? stopMgmt.value : null,
        sl_covered_count: 0,
        active_count: 0,
      },
    };
  };

  const activeTelemetry = buildEnvTelemetry(selectedEnv);
  const activeTitle = ENV_LIST.find((item) => item.id === selectedEnv)?.title ?? selectedEnv;

  const filteredRows =
    envFilter === 'all' || envFilter === 'shadow'
      ? PAIR_RISK_ROWS
      : PAIR_RISK_ROWS.filter((r) => r.env === envFilter);

  return (
    <div className="flex flex-col gap-4">
      {/* Page Header */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="font-display text-xl font-bold leading-tight text-text-primary">
            Rủi Ro &amp; Portfolio Risk Gate (&le; 4.0%)
          </h1>
          <p className="mt-1 text-xs text-text-muted">
            0.5%/lệnh · Lỗ ngày trần 5% UTC · Cụm BTC-beta &le; 3 · Notional &le; 2x (hard cap 3x) · Công tắc Start/Stop từng môi trường
          </p>
        </div>

        <button
          type="button"
          onClick={() => {
            void loadData();
            void onRefreshControls();
          }}
          disabled={loading}
          className="inline-flex min-h-[36px] items-center gap-1.5 rounded-md border border-border-base bg-surface-2 px-3 text-xs font-semibold text-text-primary hover:bg-surface-3 disabled:opacity-60"
        >
          <RefreshCw size={13} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
          <span>Làm mới C3/C6</span>
        </button>
      </div>

      {apiError && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-xl border border-warn-border bg-warn-bg px-4 py-3 text-xs text-[var(--warn-text)]"
        >
          <AlertTriangle size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
          <span>
            <strong>Chưa đọc được telemetry C3:</strong> {apiError}. Giao diện giữ chế độ fail-closed và không giả lập số liệu live.
          </span>
        </div>
      )}

      {/* Global Kill Switch / HALT Latch Banner */}
      <section
        aria-label="Công tắc Dừng Khẩn Cấp"
        className={`flex flex-col justify-between gap-3 rounded-xl border p-4 sm:flex-row sm:items-center ${
          haltedAll
            ? 'border-bear-border bg-bear-bg text-[var(--bear-text)]'
            : 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
        }`}
      >
        <div className="flex min-w-0 items-start gap-3">
          <OctagonAlert size={20} className="mt-0.5 shrink-0" aria-hidden="true" />
          <div className="min-w-0 text-xs leading-relaxed">
            <strong className="block text-sm">
              {haltedAll
                ? 'HALT LATCH ĐANG KÍCH HOẠT (BỀN VỮNG)'
                : 'Công tắc Dừng Khẩn Cấp (Global Kill Switch)'}
            </strong>
            <span className="mt-0.5 block">
              HALT chỉ chặn mở mới trên Paper, Demo và Shadow;{' '}
              <strong>vẫn giữ nguyên quản lý SL/TP bảo vệ</strong> cho vị thế đang mở. Cần Rearm thủ công 2 bước sau đối soát.
            </span>
          </div>
        </div>

        <button
          type="button"
          onClick={onOpenHaltModal}
          className={`inline-flex min-h-[44px] w-full shrink-0 items-center justify-center gap-1.5 rounded-md border px-4 text-xs font-bold transition-colors sm:w-auto ${
            haltedAll
              ? 'border-bull-border bg-bull text-[var(--text-inverse)] hover:opacity-90'
              : 'border-[var(--accent-danger)] bg-[var(--accent-danger)] text-white hover:bg-[var(--accent-danger-hover)]'
          }`}
        >
          {haltedAll ? (
            <>
              <RotateCcw size={15} aria-hidden="true" />
              <span>REARM THỦ CÔNG (2 BƯỚC)</span>
            </>
          ) : (
            <>
              <OctagonAlert size={15} aria-hidden="true" />
              <span>HALT ALL NGAY</span>
            </>
          )}
        </button>
      </section>

      {/* Environment Start / Stop Control Panel (S1/S2) */}
      <EnvironmentControlPanel
        controls={controls}
        forexAccounts={forexAccounts}
        accountCapitals={accountCapitals}
        haltedAll={haltedAll}
        loading={controlsLoading}
        error={controlsError}
        onRefresh={onRefreshControls}
      />

      {/* Paper & Forex risk caps by epoch: locked while target env runs */}
      <RiskCapsPanel
        accountCapitals={accountCapitals}
        selectedEnv={selectedEnv}
        onSelectEnv={setSelectedEnv}
      />

      {/* Row 1: 3 Clickable Environment Summary Cards */}
      <section aria-label="Tổng quan rủi ro 3 môi trường" className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-xs font-bold uppercase tracking-wide text-text-muted">
            Giám Sát Rủi Ro Thực Tế · Bấm chọn môi trường xem chi tiết
          </h2>
          <span className="text-xs text-text-muted">
            Đồng bộ theo từng Epoch &amp; tài khoản riêng biệt
          </span>
        </div>

        <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
          {ENV_LIST.map(({ id, title }) => {
            const t = buildEnvTelemetry(id);
            const ctrl = controls.find((c) => c.environment === id);
            const disp = getRuntimeControlDisplay(ctrl, haltedAll, controlsError);
            const isSelected = selectedEnv === id;
            const riskRatio =
              t.caps.risk_total_pct > 0
                ? Math.min(100, (t.risk_used_pct / t.caps.risk_total_pct) * 100)
                : 0;

            const clusterSummary =
              t.cluster.kind === 'btc_beta'
                ? `BTC-beta: ${Math.max(t.cluster.beta_long, t.cluster.beta_short)}/${t.cluster.beta_max}`
                : t.cluster.currency_legs.length > 0
                  ? `Tiền tệ: ${t.cluster.currency_legs[0].currency} ${t.cluster.currency_legs[0].direction} ${t.cluster.currency_legs[0].count}/${t.cluster.currency_legs[0].cap}`
                  : `Tiền tệ: 0/${t.cluster.beta_max}`;

            const badgeEnv: 'paper' | 'demo' | 'live' | 'stopped' =
              disp.isOpen && !haltedAll
                ? id === 'futures_paper'
                  ? 'paper'
                  : id === 'forex_demo'
                    ? 'demo'
                    : 'live'
                : 'stopped';

            return (
              <button
                key={id}
                type="button"
                onClick={() => setSelectedEnv(id)}
                className={`flex flex-col gap-3 rounded-xl border p-4 text-left transition-all cursor-pointer ${
                  isSelected
                    ? 'border-[var(--env-demo-border)] bg-surface-1 ring-2 ring-[var(--env-demo-border)]/40'
                    : id === 'forex_live'
                      ? 'border-bear-border bg-surface-1/80 hover:border-border-active'
                      : 'border-border-base bg-surface-1/80 hover:border-border-active'
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="font-display text-sm font-bold text-text-primary truncate">
                      {title}
                    </div>
                    <div className="mt-0.5 font-mono text-xs text-text-muted">
                      {formatAccountMoney(t.equity, t.currency)} ·{' '}
                      {t.epoch_id ? `Epoch #${t.epoch_id}` : 'Mặc định'}
                    </div>
                  </div>
                  <EnvironmentBadge env={badgeEnv} label={disp.shortLabel.toUpperCase()} />
                </div>

                <div className="space-y-1">
                  <div className="flex items-baseline justify-between gap-2 text-xs">
                    <span className="text-text-secondary">Ngân sách rủi ro mở</span>
                    <span className="font-mono font-bold text-text-primary tabular-nums">
                      {t.risk_used_pct.toFixed(2)}% / {t.caps.risk_total_pct.toFixed(1)}% (
                      {t.open_count + t.pending_count} lệnh)
                    </span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-3">
                    <div
                      className={`h-full rounded-full ${haltedAll ? 'bg-[var(--accent-danger)]' : 'bg-bull'}`}
                      style={{ width: `${riskRatio}%` }}
                    />
                  </div>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-2 font-mono text-xs text-text-muted">
                  <span>{clusterSummary}</span>
                  <span>
                    Notional: {t.notional_ratio.toFixed(2)}x/{t.caps.gross_max.toFixed(1)}x
                  </span>
                  <span
                    className={`font-semibold ${
                      isSelected ? 'text-[var(--env-demo-fg)]' : 'text-text-primary'
                    }`}
                  >
                    {isSelected ? 'Đang xem ▼' : 'Xem chi tiết →'}
                  </span>
                </div>
              </button>
            );
          })}
        </div>
      </section>

      {/* Row 2: 3 Dynamic C3/C6 Detail Cards for Selected Environment */}
      <section aria-label="Chi tiết cổng rủi ro môi trường đang chọn" className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-xs font-bold uppercase tracking-wide text-text-muted">
            Chi Tiết Cổng Rủi Ro C3 / C6: {activeTitle}
          </h2>
          <span className="text-xs text-text-muted">
            {activeTelemetry.cluster.kind === 'btc_beta'
              ? 'Cơ chế cụm BTC-beta · Lọc riêng vị thế MEXC'
              : 'Cơ chế cụm Tiền tệ (currency_legs) · Lọc riêng tài khoản Exness'}
          </span>
        </div>

        <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
          {/* Card 1: Dynamic Risk Budget */}
          {(() => {
            const t = activeTelemetry;
            const riskRatio =
              t.caps.risk_total_pct > 0
                ? Math.min(100, (t.risk_used_pct / t.caps.risk_total_pct) * 100)
                : 0;
            const maxRiskAmount =
              t.equity !== null ? (t.equity * t.caps.risk_total_pct) / 100 : null;
            return (
              <article className="flex flex-col gap-3 rounded-xl border border-border-base bg-surface-1 p-4">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="font-display text-sm font-bold text-text-primary">
                    Ngân Sách Rủi Ro Đang Mở
                  </h3>
                  <StatusPill
                    tone="bull"
                    label={`${t.caps.risk_per_trade_pct.toFixed(2)}% / lệnh`}
                  />
                </div>

                <div className="flex items-baseline justify-between gap-2">
                  <span className="font-mono text-base font-bold text-text-primary tabular-nums">
                    {t.risk_used_pct.toFixed(2)}% / {t.caps.risk_total_pct.toFixed(1)}% trần
                  </span>
                  <span className="font-mono text-xs text-text-muted tabular-nums">
                    {formatAccountMoney(t.risk_used_amount, t.currency)} /{' '}
                    {formatAccountMoney(maxRiskAmount, t.currency)}
                  </span>
                </div>

                <div className="h-2 w-full overflow-hidden rounded-full bg-surface-3">
                  <div
                    className={`h-full rounded-full ${haltedAll ? 'bg-[var(--accent-danger)]' : 'bg-bull'}`}
                    style={{ width: `${riskRatio}%` }}
                  />
                </div>

                <div className="flex items-center justify-between font-mono text-xs text-text-muted">
                  <span>Trần mỗi cặp: {t.caps.risk_per_pair_pct.toFixed(1)}%</span>
                  <span>
                    {t.open_count} mở · {t.pending_count} chờ · {t.staging_count} staging
                  </span>
                </div>

                <div className="mt-auto space-y-1.5">
                  {t.pair_breakdown.length > 0 ? (
                    t.pair_breakdown.map((p) => (
                      <div
                        key={p.symbol}
                        className="flex items-center justify-between gap-2 rounded-md border border-border-subtle bg-surface-2 px-2.5 py-1.5 font-mono text-xs"
                      >
                        <span className="font-semibold text-text-primary">
                          {p.symbol} ({p.side})
                        </span>
                        <span className="text-text-secondary">
                          {p.risk_pct.toFixed(2)}% / {t.caps.risk_per_pair_pct.toFixed(1)}% ·{' '}
                          {p.count} lệnh
                        </span>
                      </div>
                    ))
                  ) : (
                    <div className="rounded-md border border-border-subtle bg-surface-2 px-2.5 py-2 text-xs text-text-muted">
                      Hiện có 0 vị thế mở trong tài khoản này
                      {t.staging_count > 0 ? ` (${t.staging_count} lệnh đang staging M15/H1)` : ''}.
                    </div>
                  )}
                </div>
              </article>
            );
          })()}

          {/* Card 2: Per-Environment UTC Daily Loss */}
          {(() => {
            const t = activeTelemetry;
            const lossAbs = Math.max(0, t.daily_loss_pct);
            const lossRatio =
              t.caps.daily_loss_pct > 0
                ? Math.min(100, (lossAbs / t.caps.daily_loss_pct) * 100)
                : 0;
            const pillLabel =
              t.daily_loss_pct < 0
                ? `+${Math.abs(t.daily_loss_pct).toFixed(2)}% / ${t.caps.daily_loss_pct.toFixed(1)}%`
                : `-${lossAbs.toFixed(2)}% / ${t.caps.daily_loss_pct.toFixed(1)}%`;
            const pillTone: 'bull' | 'warn' | 'bear' =
              lossAbs >= t.caps.daily_loss_pct
                ? 'bear'
                : lossAbs >= t.caps.daily_loss_pct * 0.7
                  ? 'warn'
                  : 'bull';
            const pnlDiff =
              t.equity !== null && t.baseline_equity !== null
                ? t.equity - t.baseline_equity
                : null;

            return (
              <article className="flex flex-col gap-3 rounded-xl border border-border-base bg-surface-1 p-4">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="font-display text-sm font-bold text-text-primary">
                    Lỗ Ngày UTC (Realized + Floating)
                  </h3>
                  <StatusPill tone={pillTone} label={pillLabel} />
                </div>

                <div className="flex items-baseline justify-between gap-2">
                  <span className="font-mono text-base font-bold text-text-primary tabular-nums">
                    {formatAccountMoney(t.equity, t.currency)}
                  </span>
                  <span
                    className={`font-mono text-xs font-semibold tabular-nums ${
                      pnlDiff !== null && pnlDiff < 0 ? 'text-[var(--bear-text)]' : 'text-bull'
                    }`}
                  >
                    {pnlDiff !== null
                      ? `${formatAccountMoney(pnlDiff, t.currency, { signed: true })} so với mốc`
                      : 'Chờ đồng bộ vốn'}
                  </span>
                </div>

                <div className="h-2 w-full overflow-hidden rounded-full bg-surface-3">
                  <div
                    className={`h-full rounded-full ${
                      lossAbs >= t.caps.daily_loss_pct
                        ? 'bg-[var(--accent-danger)]'
                        : 'bg-[var(--warn)]'
                    }`}
                    style={{ width: `${lossRatio}%` }}
                  />
                </div>

                <div className="space-y-1.5 rounded-md border border-border-subtle bg-surface-2 p-2.5 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-text-secondary">Nguồn mốc ngày:</span>
                    <span className="font-mono text-right text-text-primary">
                      {t.baseline_source}
                    </span>
                  </div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-text-secondary">Chế độ chạm trần:</span>
                    <span className="font-mono font-semibold text-text-primary">
                      {t.caps.daily_loss_mode === 'halt'
                        ? 'Chặn cứng (halt + rearm)'
                        : 'Quan sát cảnh báo (would_halt)'}
                    </span>
                  </div>
                </div>

                <p className="mt-auto text-xs leading-relaxed text-text-muted">
                  Đo riêng theo từng ví. Chạm trần {t.caps.daily_loss_pct.toFixed(1)}% ở chế độ{' '}
                  <code className="font-mono text-text-secondary">halt</code> sẽ tự latch HALT.
                </p>
              </article>
            );
          })()}

          {/* Card 3: BTC-beta (Futures) OR Currency Legs + Notional + C6 (Forex) */}
          {(() => {
            const t = activeTelemetry;
            if (t.cluster.kind === 'btc_beta') {
              const betaMaxUsed = Math.max(t.cluster.beta_long, t.cluster.beta_short);
              const betaRatio =
                t.cluster.beta_max > 0
                  ? Math.min(100, (betaMaxUsed / t.cluster.beta_max) * 100)
                  : 0;
              return (
                <article className="flex flex-col gap-3 rounded-xl border border-border-base bg-surface-1 p-4">
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="font-display text-sm font-bold text-text-primary">
                      Cụm BTC-beta &amp; Notional Gộp
                    </h3>
                    <StatusPill
                      tone="bull"
                      label={`${betaMaxUsed} / ${t.cluster.beta_max} cụm`}
                    />
                  </div>

                  <div className="flex items-baseline justify-between gap-2">
                    <span className="font-mono text-base font-bold text-text-primary tabular-nums">
                      Long {t.cluster.beta_long}/{t.cluster.beta_max} · Short{' '}
                      {t.cluster.beta_short}/{t.cluster.beta_max}
                    </span>
                    <span className="font-mono text-xs text-text-muted tabular-nums">
                      Notional {t.notional_ratio.toFixed(2)}x / {t.caps.gross_max.toFixed(1)}x
                    </span>
                  </div>

                  <div className="h-2 w-full overflow-hidden rounded-full bg-surface-3">
                    <div
                      className="h-full rounded-full bg-[var(--env-demo-fg)]"
                      style={{ width: `${betaRatio}%` }}
                    />
                  </div>

                  <div className="grid grid-cols-2 gap-2 text-xs">
                    <div className="rounded-md border border-border-subtle bg-surface-2 px-2.5 py-1.5">
                      <div className="text-text-muted">Ngưỡng BTC-beta</div>
                      <div className="font-mono font-semibold text-text-primary">
                        corr &ge; 0.7 (90 ngày)
                      </div>
                    </div>
                    <div className="rounded-md border border-border-subtle bg-surface-2 px-2.5 py-1.5">
                      <div className="text-text-muted">Trần Notional Epoch</div>
                      <div className="font-mono font-semibold text-text-primary">
                        {t.caps.gross_max.toFixed(2)}x equity
                      </div>
                    </div>
                  </div>

                  <p className="mt-auto text-xs leading-relaxed text-text-muted">
                    Chỉ tính vị thế thuộc <code className="font-mono">venue=mexc</code>. Tối đa{' '}
                    {t.cluster.beta_max} vị thế cùng chiều trong cụm tương quan BTC.
                  </p>
                </article>
              );
            }

            const notionalProgress =
              t.caps.gross_max > 0
                ? Math.min(100, (t.notional_ratio / t.caps.gross_max) * 100)
                : 0;
            const isLive = selectedEnv === 'forex_live';

            return (
              <article
                className={`flex flex-col gap-3 rounded-xl border bg-surface-1 p-4 ${
                  isLive ? 'border-bear-border' : 'border-border-base'
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="font-display text-sm font-bold text-text-primary">
                    Tiền Tệ, Notional &amp; Sức Khỏe C6
                  </h3>
                  {isLive ? (
                    <span className="inline-flex items-center gap-1 rounded border border-bear-border bg-bear-bg px-2 py-0.5 font-mono text-xs font-semibold text-[var(--bear-text)]">
                      <Lock size={11} aria-hidden="true" />
                      <span>Bảo vệ 2 bước</span>
                    </span>
                  ) : (
                    <StatusPill tone={stopMgmtTone} label={stopMgmtLabel} />
                  )}
                </div>

                <div className="flex items-baseline justify-between gap-2">
                  <span className="font-mono text-base font-bold text-text-primary tabular-nums">
                    Notional {t.notional_ratio.toFixed(2)}x / {t.caps.gross_max.toFixed(1)}x
                  </span>
                  <span className="font-mono text-xs text-text-muted">
                    Trần {t.cluster.beta_max} cùng chiều / tiền tệ
                  </span>
                </div>

                <div className="h-2 w-full overflow-hidden rounded-full bg-surface-3">
                  <div
                    className="h-full rounded-full bg-[var(--env-demo-fg)]"
                    style={{ width: `${notionalProgress}%` }}
                  />
                </div>

                <div className="flex flex-wrap gap-1.5">
                  {t.cluster.currency_legs.length > 0 ? (
                    t.cluster.currency_legs.map((leg) => (
                      <span
                        key={`${leg.currency}-${leg.direction}`}
                        className="rounded border border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] px-2 py-0.5 font-mono text-xs font-semibold text-[var(--env-demo-fg)]"
                      >
                        {leg.currency} {leg.direction}: {leg.count}/{leg.cap}
                      </span>
                    ))
                  ) : (
                    <span className="rounded border border-border-subtle bg-surface-2 px-2 py-0.5 font-mono text-xs text-text-muted">
                      Phơi nhiễm USD / EUR / GBP / JPY / XAU: 0/{t.cluster.beta_max}
                    </span>
                  )}
                </div>

                <div className="rounded-md border border-border-subtle bg-surface-2 px-2.5 py-2 space-y-1 text-xs">
                  {isLive ? (
                    <div className="flex items-center justify-between gap-2 text-[var(--bear-text)]">
                      <span className="font-semibold">Tài khoản tiền thật</span>
                      <span className="font-mono">
                        SL sàn: {t.c6.sl_covered_count}/{t.c6.active_count}
                      </span>
                    </div>
                  ) : (
                    <>
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-text-secondary">SL gắn trên sàn Exness:</span>
                        <span className="font-mono font-semibold text-text-primary">
                          {t.c6.sl_covered_count}/{t.c6.active_count} · Hủy intent: {intentCancelText}
                        </span>
                      </div>
                      <div className="text-text-muted">
                        Snapshot Live cũ #28000110257 (76.3%) được tách riêng khỏi Demo.
                      </div>
                    </>
                  )}
                </div>

                <p className="mt-auto text-xs leading-relaxed text-text-muted">
                  {isLive
                    ? 'Start Live yêu cầu xác nhận 2 bước + gõ lại tên ở panel trên; khi tắt vẫn giữ SL/TP bảo vệ.'
                    : demoHealth?.entry_authorization_reason ??
                      'Kiểm tra C6 động do runner thực hiện trước mỗi lệnh Demo.'}
                </p>
              </article>
            );
          })()}
        </div>
      </section>

      {/* Row 3: Per-Pair Sizing & Risk Gate Table */}
      <section
        aria-label="Thông số sizing và risk gate từng cặp"
        className="overflow-hidden rounded-xl border border-border-base bg-surface-1"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-base px-4 py-3">
          <h2 className="font-display text-sm font-bold text-text-primary">
            Thông Số Sizing &amp; Risk Gate Từng Cặp
          </h2>
          <span className="text-[11px] text-text-muted">
            Sizing tự động từ khoảng SL và ngân sách rủi ro 0.5%/lệnh
          </span>
        </div>

        {/* Desktop / Tablet Table */}
        <div className="hidden overflow-x-auto sm:block">
          <table className="w-full border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-border-base bg-surface-2 text-[11px] font-semibold text-text-muted">
                <th className="px-4 py-2.5">Cặp</th>
                <th className="px-4 py-2.5">Môi trường</th>
                <th className="px-4 py-2.5 text-right">Step Size</th>
                <th className="px-4 py-2.5 text-right">Rủi ro / lệnh</th>
                <th className="px-4 py-2.5 text-right">Trần danh mục</th>
                <th className="px-4 py-2.5 text-right">Trạng thái Eval</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle">
              {filteredRows.map((row) => (
                <tr key={row.symbol} className="hover:bg-surface-2/60">
                  <td className="px-4 py-2.5 font-mono font-bold text-text-primary">
                    {row.display}
                  </td>
                  <td className="px-4 py-2.5">
                    <EnvironmentBadge env={row.env} label={row.envLabel} />
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-text-secondary tabular-nums">
                    {row.stepSize}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-text-secondary tabular-nums">
                    {row.riskPerTrade}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-text-secondary tabular-nums">
                    {row.portfolioCap}
                  </td>
                  <td className="px-4 py-2.5 text-right">
                    <StatusPill
                      tone={
                        row.evalTone === 'ready'
                          ? 'bull'
                          : row.evalTone === 'unavailable'
                            ? 'bear'
                            : 'warn'
                      }
                      label={row.evalLabel}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* Mobile Cards */}
        <div className="flex flex-col divide-y divide-border-subtle sm:hidden">
          {filteredRows.map((row) => (
            <div key={row.symbol} className="flex flex-col gap-1.5 p-3.5 text-xs">
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono font-bold text-text-primary">{row.display}</span>
                <EnvironmentBadge env={row.env} label={row.envLabel} />
              </div>
              <div className="flex items-center justify-between text-[11px] text-text-muted">
                <span>Step: {row.stepSize}</span>
                <span>
                  {row.riskPerTrade} / trần {row.portfolioCap}
                </span>
              </div>
              <div>
                <StatusPill
                  tone={
                    row.evalTone === 'ready'
                      ? 'bull'
                      : row.evalTone === 'unavailable'
                        ? 'bear'
                        : 'warn'
                  }
                  label={row.evalLabel}
                />
              </div>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
