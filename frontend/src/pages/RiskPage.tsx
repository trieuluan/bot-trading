import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Lock,
  OctagonAlert,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  XCircle,
} from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { EnvironmentBadge } from '../components/shell/EnvironmentBadge';
import { EnvironmentControlPanel } from '../components/shell/EnvironmentControlPanel';
import { RiskCapsPanel } from '../components/shell/RiskCapsPanel';
import {
  fetchDemoHealth,
  fetchRiskStatus,
  getRuntimeControlDisplay,
  type AccountCapitalsMap,
  type DemoHealthResponse,
  type ForexAccountsMap,
  type RiskStatusResponse,
  type RuntimeControlItem,
} from '../lib/c7-api';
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
  const [demoHealth, setDemoHealth] = useState<DemoHealthResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [apiError, setApiError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    setApiError(null);
    const [riskRes, demoRes] = await Promise.allSettled([
      fetchRiskStatus(),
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

  const dailyLossVal = asNumeric(riskStatus?.daily_loss);
  const btcBetaVal = asNumeric(riskStatus?.btc_beta_cluster);
  const notionalVal = asNumeric(riskStatus?.gross_notional);

  const dailyLossUnavailable =
    !riskStatus?.daily_loss || riskStatus.daily_loss.status === 'unavailable';
  const btcBetaUnavailable =
    !riskStatus?.btc_beta_cluster || riskStatus.btc_beta_cluster.status === 'unavailable';
  const notionalUnavailable =
    !riskStatus?.gross_notional || riskStatus.gross_notional.status === 'unavailable';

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

      {/* Paper-futures risk caps by epoch (UI1): locked while futures_paper runs */}
      <RiskCapsPanel accountCapitals={accountCapitals} />

      {/* Row 1: 3 Portfolio Risk Gate Cards */}
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
        {/* Card 1: Portfolio Risk Budget */}
        <article className="flex flex-col gap-2.5 rounded-xl border border-border-base bg-surface-1 p-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="font-display text-sm font-bold text-text-primary">
              Ngân Sách Rủi Ro Danh Mục
            </h2>
            <StatusPill tone="bull" label="0.5% / lệnh" />
          </div>

          <div className="flex items-baseline justify-between gap-2">
            <span className="text-xs text-text-secondary">
              Mức dùng rủi ro danh mục (0.5%/lệnh)
            </span>
            <span className="font-mono text-base font-bold text-text-primary tabular-nums">
              {haltedAll ? '0.0% / 4.0% trần' : '4.0% trần'}
            </span>
          </div>

          <div className="h-2 w-full overflow-hidden rounded-full bg-surface-3">
            <div className="h-full w-0 rounded-full bg-bull" />
          </div>

          <div className="flex items-center justify-between font-mono text-[11px] text-text-muted">
            <span>Cấu hình: 0.5%/lệnh</span>
            <span className="text-bull">Trần danh mục: 4.0%</span>
          </div>

          <p className="mt-auto text-[11px] leading-relaxed text-text-muted">
            Tổng rủi ro vị thế mở + lệnh chờ + lệnh mới &le; 4.0% theo account/currency. Lưu ý: 4% là trần ngân sách rủi ro, không bảo đảm mức lỗ tối đa khi thị trường gap.
          </p>
        </article>

        {/* Card 2: Daily Loss UTC */}
        <article className="flex flex-col gap-2.5 rounded-xl border border-border-base bg-surface-1 p-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="font-display text-sm font-bold text-text-primary">
              Lỗ Ngày UTC (Realized + Unrealized)
            </h2>
            <StatusPill
              tone={dailyLossUnavailable ? 'warn' : dailyLossVal !== null && dailyLossVal >= 5 ? 'bear' : 'bull'}
              label={
                dailyLossUnavailable
                  ? 'unavailable / 5.0%'
                  : `${dailyLossVal?.toFixed(2)}% / 5.0%`
              }
            />
          </div>

          <div className="h-2 w-full overflow-hidden rounded-full bg-surface-3">
            <div
              className="h-full rounded-full bg-[var(--warn)]"
              style={{
                width: `${dailyLossVal !== null ? Math.min(100, (dailyLossVal / 5) * 100) : 0}%`,
              }}
            />
          </div>

          <div className="flex items-center justify-between text-xs">
            <span className="text-text-secondary">Trạng thái từ C3</span>
            <span className="font-mono text-[11px] font-semibold text-text-primary">
              {dailyLossUnavailable
                ? riskStatus?.daily_loss?.reason ?? 'C3 risk engine unavailable'
                : `${dailyLossVal?.toFixed(2)}% equity`}
            </span>
          </div>

          <p className="mt-auto text-[11px] leading-relaxed text-text-muted">
            Chạm trần 5% equity đầu ngày UTC sẽ tự latch HALT (không tự mở lại, cần Rearm thủ công sau đối soát).
          </p>
        </article>

        {/* Card 3: BTC-beta Cluster & Gross Notional */}
        <article className="flex flex-col gap-2.5 rounded-xl border border-border-base bg-surface-1 p-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="font-display text-sm font-bold text-text-primary">
              Cụm BTC-beta &amp; Notional Gộp
            </h2>
            <StatusPill
              tone={btcBetaUnavailable ? 'warn' : 'bull'}
              label={
                btcBetaUnavailable ? 'x / 3 vị thế' : `${btcBetaVal ?? 0} / 3 vị thế`
              }
            />
          </div>

          <div className="h-2 w-full overflow-hidden rounded-full bg-surface-3">
            <div
              className="h-full rounded-full bg-[var(--env-demo-fg)]"
              style={{
                width: `${btcBetaVal !== null ? Math.min(100, (btcBetaVal / 3) * 100) : 0}%`,
              }}
            />
          </div>

          <div className="flex items-center justify-between gap-2 text-xs">
            <span className="text-text-secondary">Notional Futures gộp</span>
            <span className="font-mono font-bold text-text-primary tabular-nums">
              {notionalUnavailable
                ? 'unavailable / 2x (hard cap 3x)'
                : `${notionalVal?.toFixed(2)}x / 2x (hard cap 3x)`}
            </span>
          </div>

          <p className="mt-auto text-[11px] leading-relaxed text-text-muted">
            Cụm BTC-beta tính từ returns H4/D1 trailing 90 ngày (correlation &ge; 0.7). Tối đa 1 vị thế/cặp; thiếu dữ liệu fail closed.
          </p>
        </article>
      </div>

      {/* Row 2: 3 Venue & Demo Health Cards */}
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
        {/* Exness Live Status */}
        {(() => {
          const liveControl = controls.find((c) => c.environment === 'forex_live');
          const liveDisplay = getRuntimeControlDisplay(liveControl, haltedAll, controlsError);
          return (
            <article className="flex flex-col gap-2.5 rounded-xl border border-bear-border bg-surface-1 p-4">
              <div className="flex items-center justify-between gap-2">
                <h2 className="font-display text-sm font-bold text-text-primary">
                  Exness Forex Live{forexAccounts?.forex_live ? ` (#${forexAccounts.forex_live})` : ''}
                </h2>
                <EnvironmentBadge
                  env={liveDisplay.isOpen && !haltedAll ? 'live' : 'stopped'}
                  label={liveDisplay.label.toUpperCase()}
                />
              </div>
              <p className="text-xs leading-relaxed text-text-muted">
                {liveDisplay.isOpen
                  ? haltedAll
                    ? 'Công tắc Live đang bật nhưng HALT latch đang chặn mở mới; vẫn giữ SL/TP.'
                    : 'Đang mở quyền vào lệnh tiền thật theo cấu hình rủi ro 0.5%/lệnh. Dùng nút Stop ở panel trên để ngừng mở mới.'
                  : 'Đang ở chế độ ngừng mở mới, vẫn giữ SL/TP bảo vệ. Có thể Start Live (xác nhận 2 bước + gõ lại tên) ở panel điều khiển phía trên.'}
              </p>
              <div className="mt-auto inline-flex w-fit items-center gap-1.5 rounded-md border border-bear-border bg-bear-bg px-2.5 py-1.5 text-[11px] font-semibold text-[var(--bear-text)]">
                <Lock size={12} aria-hidden="true" />
                <span>Tài khoản tiền thật · Bảo vệ 2 bước</span>
              </div>
            </article>
          );
        })()}

        {/* Exness Demo Health (C6) */}
        <article className="flex flex-col gap-2.5 rounded-xl border border-border-base bg-surface-1 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-display text-sm font-bold text-text-primary">
              Sức khỏe Exness Demo (#30000149831)
            </h2>
            <StatusPill tone={stopMgmtTone} label={stopMgmtLabel} />
          </div>

          <div className="flex items-baseline justify-between gap-2 text-xs">
            <span className="text-text-secondary">Tỷ lệ hủy intent Demo</span>
            <span className="font-mono font-bold text-text-primary">
              {intentCancelText}
            </span>
          </div>

          <div className="flex items-baseline justify-between gap-2 text-xs">
            <span className="text-text-secondary">Snapshot Live cũ đã dừng</span>
            <span className="font-mono text-text-muted">
              76.3% (tách riêng)
            </span>
          </div>

          <p className="mt-auto text-[11px] leading-relaxed text-text-muted">
            {demoHealth?.entry_authorization_reason ??
              'Nếu stop_management_available = false hoặc không đặt/sửa được SL, chặn mở mới và không dùng dữ liệu Demo để kết luận.'}
          </p>
        </article>

        {/* MEXC Futures Paper */}
        <article className="flex flex-col gap-2.5 rounded-xl border border-border-base bg-surface-1 p-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="font-display text-sm font-bold text-text-primary">
              MEXC Futures Paper
            </h2>
            {haltedAll ? (
              <StatusPill tone="bear" label="PAPER · HALTED" />
            ) : (
              <EnvironmentBadge env="paper" label="PAPER · BẬT" />
            )}
          </div>
          <p className="text-xs leading-relaxed text-text-muted">
            Rủi ro 0.5%/lệnh · Sizing tự động từ SL (2 ATR) sau phí/slippage/funding as-of, làm tròn xuống theo step.
          </p>
          <div className="mt-auto inline-flex w-fit items-center gap-1.5 rounded-md border border-bull-border bg-bull-bg px-2.5 py-1.5 font-mono text-[11px] font-semibold text-bull">
            <ShieldAlert size={12} aria-hidden="true" />
            <span>{haltedAll ? 'Khóa mở mới · Giữ SL/TP' : 'Trần 4.0% · 2x (hard 3x)'}</span>
          </div>
        </article>
      </div>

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
