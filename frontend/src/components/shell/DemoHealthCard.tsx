import { AlertTriangle, CheckCircle2, Clock, ShieldAlert, XCircle } from 'lucide-react';
import type { DemoHealthResponse } from '../../lib/c7-api';
import { useTimezone } from '../../lib/timezone-context';

interface DemoHealthCardProps {
  demoHealth: DemoHealthResponse | null;
  loading?: boolean;
  error?: string | null;
  compact?: boolean;
}

/**
 * Shared Exness Demo (#30000149831) health card.
 * Keeps Demo intent cancellation metrics strictly separated from the halted legacy Live snapshot (76.3%).
 */
export function DemoHealthCard({
  demoHealth,
  loading = false,
  error = null,
  compact = false,
}: DemoHealthCardProps) {
  const { formatDateTime: fmtDateTime } = useTimezone();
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

  const asOfLabel =
    stopMgmt?.as_of != null
      ? fmtDateTime(stopMgmt.as_of, { fallback: String(stopMgmt.as_of) })
      : null;

  return (
    <article
      aria-label="Sức khỏe Exness Demo"
      className="flex flex-col gap-2.5 rounded-xl border border-border-base bg-surface-1 p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="font-display text-sm font-bold text-text-primary">
            Sức khỏe Exness Demo (#30000149831)
          </h2>
          {!compact && (
            <p className="mt-0.5 text-[11px] text-text-muted">
              Đo riêng cho tài khoản Demo, tách biệt hoàn toàn với Live đã dừng
            </p>
          )}
        </div>
        <StopPill tone={stopMgmtTone} label={loading ? 'Đang tải...' : stopMgmtLabel} />
      </div>

      {error && (
        <div className="flex items-start gap-2 rounded-lg border border-bear-border bg-bear-bg px-3 py-2 text-[11px] text-[var(--bear-text)]">
          <AlertTriangle size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      <div className="grid grid-cols-1 gap-2 rounded-lg border border-border-subtle bg-surface-2 p-3 text-xs">
        <div className="flex items-baseline justify-between gap-2">
          <span className="text-text-secondary">Tỷ lệ hủy intent Demo</span>
          <span className="font-mono font-bold text-text-primary tabular-nums">
            {loading ? '—' : intentCancelText}
          </span>
        </div>

        <div className="flex items-baseline justify-between gap-2">
          <span className="text-text-secondary">Snapshot Live cũ đã dừng</span>
          <span className="font-mono text-text-muted tabular-nums">76.3% (tách riêng)</span>
        </div>

        <div className="flex items-baseline justify-between gap-2">
          <span className="text-text-secondary">Quyền mở lệnh Demo</span>
          <span
            className={`font-mono font-semibold ${
              demoHealth?.entry_authorized ? 'text-bull' : 'text-[var(--warn-text)]'
            }`}
          >
            {demoHealth?.entry_authorized ? 'Được phép' : 'Bị chặn (fail-closed)'}
          </span>
        </div>

        {asOfLabel && (
          <div className="flex items-baseline justify-between gap-2">
            <span className="text-text-secondary">Quan sát lúc</span>
            <span className="font-mono text-[11px] text-text-muted tabular-nums">{asOfLabel}</span>
          </div>
        )}
      </div>

      <div className="mt-auto flex items-start gap-2 rounded-lg border border-warn-border/60 bg-warn-bg/50 px-3 py-2 text-[11px] leading-relaxed text-[var(--warn-text)]">
        <ShieldAlert size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
        <span>
          {demoHealth?.entry_authorization_reason ??
            'Nếu stop_management_available = false hoặc không đặt/sửa được SL, chặn mở mới và không dùng dữ liệu Demo để kết luận.'}
        </span>
      </div>
    </article>
  );
}

function StopPill({ tone, label }: { tone: 'bull' | 'bear' | 'warn'; label: string }) {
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
