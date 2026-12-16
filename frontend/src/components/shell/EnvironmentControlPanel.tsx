import { AlertTriangle, OctagonAlert, Play, RefreshCw, ShieldAlert, Square } from 'lucide-react';
import { useState } from 'react';
import { useTimezone } from '../../lib/timezone-context';
import {
  formatAccountMoney,
  getRuntimeControlDisplay,
  type AccountCapitalsMap,
  type ForexAccountsMap,
  type RuntimeControlItem,
  type RuntimeEnvId,
} from '../../lib/c7-api';
import { EnvironmentControlModal, getEnvironmentMeta } from './EnvironmentControlModal';
import { EffectiveEntryStatus } from './EffectiveEntryStatus';
import type { DemoHealthResponse } from '../../lib/c7-api';

interface EnvironmentControlPanelProps {
  controls: RuntimeControlItem[];
  haltedAll: boolean;
  loading: boolean;
  error: string | null;
  forexAccounts?: ForexAccountsMap;
  accountCapitals?: AccountCapitalsMap;
  onRefresh: () => Promise<void> | void;
  demoHealth: DemoHealthResponse | null;
}

const ENV_ORDER: RuntimeEnvId[] = ['futures_paper', 'forex_demo', 'forex_live'];

export function EnvironmentControlPanel({
  controls,
  haltedAll,
  loading,
  error,
  forexAccounts,
  accountCapitals,
  onRefresh,
  demoHealth,
}: EnvironmentControlPanelProps) {
  const { formatDateTime: fmtDateTime } = useTimezone();
  const [modalEnv, setModalEnv] = useState<RuntimeEnvId | null>(null);
  const [modalAction, setModalAction] = useState<'start' | 'stop'>('start');

  const controlMap = new Map(controls.map((c) => [c.environment, c]));
  const demoOpen = Boolean(
    controlMap.get('forex_demo')?.enabled && controlMap.get('forex_demo')?.mode === 'open',
  );
  const liveOpen = Boolean(
    controlMap.get('forex_live')?.enabled && controlMap.get('forex_live')?.mode === 'open',
  );

  function openModal(env: RuntimeEnvId, action: 'start' | 'stop') {
    setModalEnv(env);
    setModalAction(action);
  }

  return (
    <section
      aria-label="Điều khiển Start/Stop từng môi trường"
      className="flex flex-col gap-3 rounded-xl border border-border-base bg-surface-1 p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="font-display text-sm font-bold text-text-primary">
            Điều khiển Môi trường (Start / Stop)
          </h2>
          <p className="mt-0.5 text-xs text-text-muted">
            Futures Paper chạy độc lập · Forex Demo và Forex Live loại trừ lẫn nhau (bật bên này tự
            tắt bên kia, điều khiển hoàn toàn trên UI).
          </p>
        </div>

        <button
          type="button"
          onClick={() => void onRefresh()}
          disabled={loading}
          className="inline-flex min-h-[34px] items-center gap-1.5 rounded-md border border-border-base bg-surface-2 px-2.5 text-xs font-semibold text-text-primary hover:bg-surface-3 disabled:opacity-60"
        >
          <RefreshCw size={13} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
          <span>Làm mới công tắc</span>
        </button>
      </div>

      {haltedAll && (
        <div
          role="status"
          className="flex items-start gap-2.5 rounded-lg border border-bear-border bg-bear-bg px-3.5 py-2.5 text-xs leading-relaxed text-[var(--bear-text)]"
        >
          <OctagonAlert size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
          <span>
            <strong>HALT latch đang thắng công tắc:</strong> Toàn bộ lệnh mở mới đều bị chặn trên
            mọi môi trường dù công tắc bên dưới đang bật. Cần Rearm thủ công 2 bước để mở lại.
          </span>
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-lg border border-bear-border bg-bear-bg px-3.5 py-2.5 text-xs leading-relaxed text-[var(--bear-text)]"
        >
          <AlertTriangle size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
          <span>
            <strong>Không tải được trạng thái công tắc (/api/controls):</strong> {error}. Giao diện
            giữ chế độ fail-closed và không giả lập trạng thái bật/tắt.
          </span>
        </div>
      )}

      <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
        {ENV_ORDER.map((envId) => {
          const meta = getEnvironmentMeta(envId, forexAccounts);
          const control = controlMap.get(envId);
          const display = getRuntimeControlDisplay(control, haltedAll, error);
          const isLive = meta.isLive;
          const changedAtText = control?.changed_at
            ? fmtDateTime(control.changed_at, { fallback: control.changed_at })
            : null;
          const cap = accountCapitals?.[envId];
          const capCcy = cap?.currency ?? (envId === 'futures_paper' ? 'USDT' : 'USD');

          const badgeClass =
            display.state === 'running'
              ? display.haltedBlocked
                ? 'border-bear-border bg-bear-bg text-[var(--bear-text)]'
                : isLive
                  ? 'border-[var(--accent-danger)] bg-bear-bg text-[var(--bear-text)]'
                  : 'border-bull-border bg-bull-bg text-bull'
              : display.state === 'manage_only'
                ? 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
                : display.state === 'stopped'
                  ? 'border-bear-border bg-bear-bg text-[var(--bear-text)]'
                  : 'border-border-base bg-surface-2 text-text-muted';

          return (
            <article
              key={envId}
              className={`flex flex-col gap-3 rounded-xl border p-4 ${
                isLive ? 'border-bear-border bg-surface-2/70' : 'border-border-base bg-surface-2/40'
              }`}
            >
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <h3 className="font-display text-sm font-bold text-text-primary">
                      {meta.title}
                    </h3>
                    {isLive && (
                      <span className="inline-flex items-center gap-1 rounded border border-[var(--accent-danger)] bg-bear-bg px-1.5 py-0.5 font-mono text-[10px] font-bold tracking-wide text-[var(--bear-text)]">
                        <ShieldAlert size={10} aria-hidden="true" />
                        TIỀN THẬT
                      </span>
                    )}
                  </div>
                  <p className="mt-0.5 text-[11px] text-text-muted">{meta.subtitle}</p>
                </div>

                <span
                  className={`inline-flex shrink-0 items-center rounded border px-2 py-0.5 font-mono text-[11px] font-semibold whitespace-nowrap ${badgeClass}`}
                >
                  Công tắc: {display.isOpen ? (haltedAll ? 'ĐANG BẬT (Bị HALT đè)' : isLive ? 'ĐANG BẬT (TIỀN THẬT)' : 'ĐANG BẬT (OPEN)') : 'ĐANG DỪNG'}
                </span>
              </div>

              <EffectiveEntryStatus
                environment={envId}
                control={control}
                haltedAll={haltedAll}
                health={demoHealth}
              />
              <div className="rounded-lg border border-border-subtle bg-surface-1 p-2.5 text-[11px] space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-text-muted">Equity hiện tại</span>
                  <strong className="font-mono text-xs font-bold text-text-primary tabular-nums">
                    {formatAccountMoney(cap?.equity ?? cap?.balance, capCcy)}
                  </strong>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-text-muted">
                    1 lệnh ({cap?.risk_per_trade_pct ?? 0.5}% risk)
                  </span>
                  <span className="font-mono font-semibold text-text-primary tabular-nums">
                    {formatAccountMoney(cap?.risk_per_trade_amount, capCcy)}
                  </span>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-text-muted">
                    Trần mở cùng lúc ({cap?.risk_cap_pct ?? 4}%)
                  </span>
                  <span className="font-mono text-text-secondary tabular-nums">
                    {formatAccountMoney(cap?.risk_cap_amount, capCcy)}
                  </span>
                </div>
                <div className="border-t border-border-subtle pt-1 font-mono text-[10px] text-text-muted tabular-nums">
                  {envId === 'futures_paper'
                    ? `PnL nổi: ${formatAccountMoney(cap?.unrealized_pnl, capCcy, { signed: true })} · Mở: ${cap?.open_positions ?? 0} lệnh`
                    : `Margin giữ: ${formatAccountMoney(cap?.used_margin, capCcy)} · Free: ${formatAccountMoney(cap?.free_margin, capCcy)}`}
                </div>
              </div>

              <div className="rounded-lg border border-border-subtle bg-surface-1 px-3 py-2 text-[11px] leading-relaxed text-text-secondary">
                {display.state === 'running' ? (
                  display.haltedBlocked ? (
                    <span className="text-[var(--bear-text)]">
                      Công tắc đang <strong>Đang chạy</strong> nhưng bị{' '}
                      <strong>HALT chặn mở mới</strong> · vẫn giữ SL/TP.
                    </span>
                  ) : isLive ? (
                    <span className="text-[var(--bear-text)]">
                      Công tắc Live đang bật cho <strong>tiền thật</strong>; quyền mở mới cần xác
                      minh riêng.
                    </span>
                  ) : (
                    <span>Công tắc đang bật; quyền mở mới cần xác minh qua các cổng an toàn.</span>
                  )
                ) : display.state === 'manage_only' ? (
                  <span>
                    <strong>Ngừng mở mới, vẫn giữ SL/TP</strong> (chế độ chỉ quản lý vị thế đang
                    mở).
                  </span>
                ) : display.state === 'stopped' ? (
                  <span>Đã dừng mở mới · vẫn giữ SL/TP bảo vệ.</span>
                ) : (
                  <span>Chưa có dữ liệu từ API điều khiển (/api/controls).</span>
                )}
              </div>

              {(changedAtText || control?.reason) && (
                <div className="flex flex-col gap-0.5 font-mono text-[10px] text-text-muted">
                  {changedAtText && <span>Cập nhật: {changedAtText}</span>}
                  {control?.reason && <span className="truncate">Lý do: {control.reason}</span>}
                </div>
              )}

              <div className="mt-auto grid grid-cols-2 gap-2 pt-1">
                <button
                  type="button"
                  disabled={!control || display.isOpen}
                  onClick={() => openModal(envId, 'start')}
                  className={`inline-flex min-h-[40px] items-center justify-center gap-1.5 rounded-md border px-3 text-xs font-bold transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${
                    isLive
                      ? 'border-[var(--accent-danger)] bg-bear-bg text-[var(--bear-text)] hover:bg-[var(--accent-danger)] hover:text-white'
                      : 'border-bull-border bg-bull-bg text-bull hover:bg-bull hover:text-[var(--text-inverse)]'
                  }`}
                >
                  <Play size={13} aria-hidden="true" />
                  <span>
                    {envId === 'forex_demo' && liveOpen
                      ? 'Bật Demo (Tắt Live)'
                      : envId === 'forex_live' && demoOpen
                        ? 'Bật Live (Tắt Demo)'
                        : isLive
                          ? 'Start Live'
                          : 'Start'}
                  </span>
                </button>

                <button
                  type="button"
                  disabled={!control || !display.isOpen}
                  title="Stop: ngừng mở mới, vẫn giữ SL/TP"
                  onClick={() => openModal(envId, 'stop')}
                  className="inline-flex min-h-[40px] items-center justify-center gap-1.5 rounded-md border border-border-base bg-surface-1 px-3 text-xs font-semibold text-text-primary transition-colors hover:border-warn-border hover:bg-warn-bg hover:text-[var(--warn-text)] disabled:cursor-not-allowed disabled:opacity-45"
                >
                  <Square size={12} aria-hidden="true" />
                  <span>Stop</span>
                </button>
              </div>
            </article>
          );
        })}
      </div>

      <EnvironmentControlModal
        open={modalEnv !== null}
        environment={modalEnv}
        action={modalAction}
        haltedAll={haltedAll}
        controls={controls}
        forexAccounts={forexAccounts}
        onClose={() => setModalEnv(null)}
        onCompleted={onRefresh}
      />
    </section>
  );
}
