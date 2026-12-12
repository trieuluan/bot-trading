import { AlertTriangle, CheckCircle2, Play, RefreshCw, ShieldAlert, Square, X } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  createIdempotencyKey,
  postRuntimeControlAction,
  type ForexAccountsMap,
  type RuntimeControlItem,
  type RuntimeEnvId,
} from '../../lib/c7-api';

export interface EnvironmentMeta {
  id: RuntimeEnvId;
  title: string;
  subtitle: string;
  isLive: boolean;
}

export const RUNTIME_ENV_META: Record<RuntimeEnvId, EnvironmentMeta> = {
  futures_paper: {
    id: 'futures_paper',
    title: 'Futures Paper',
    subtitle: 'MEXC Perpetual · Tiền ảo',
    isLive: false,
  },
  forex_demo: {
    id: 'forex_demo',
    title: 'Forex Demo',
    subtitle: 'Exness Demo · Tiền ảo',
    isLive: false,
  },
  forex_live: {
    id: 'forex_live',
    title: 'Forex Live',
    subtitle: 'Exness Live · TIỀN THẬT',
    isLive: true,
  },
};

export function getEnvironmentMeta(
  envId: RuntimeEnvId,
  forexAccounts?: ForexAccountsMap,
): EnvironmentMeta {
  const base = RUNTIME_ENV_META[envId];
  const acc =
    envId === 'forex_demo'
      ? forexAccounts?.forex_demo
      : envId === 'forex_live'
        ? forexAccounts?.forex_live
        : null;
  if (!acc) return base;
  return {
    ...base,
    subtitle:
      envId === 'forex_demo'
        ? `Exness #${acc} · Tiền ảo`
        : `Exness #${acc} · TIỀN THẬT`,
  };
}

interface EnvironmentControlModalProps {
  open: boolean;
  environment: RuntimeEnvId | null;
  action: 'start' | 'stop';
  haltedAll: boolean;
  controls?: RuntimeControlItem[];
  forexAccounts?: ForexAccountsMap;
  onClose: () => void;
  onCompleted: () => Promise<void> | void;
}

export function EnvironmentControlModal({
  open,
  environment,
  action,
  haltedAll,
  controls,
  forexAccounts,
  onClose,
  onCompleted,
}: EnvironmentControlModalProps) {
  const [challengeLoading, setChallengeLoading] = useState(false);
  const [challengeToken, setChallengeToken] = useState<string | null>(null);
  const [requiresTypedEnv, setRequiresTypedEnv] = useState(false);
  const [willAutoStop, setWillAutoStop] = useState<RuntimeEnvId | null>(null);
  const [expiresIn, setExpiresIn] = useState<number | null>(null);
  const [idempotencyKey, setIdempotencyKey] = useState<string>('');
  const [checked, setChecked] = useState(false);
  const [typedEnv, setTypedEnv] = useState('');
  const [reason, setReason] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const checkboxRef = useRef<HTMLInputElement>(null);

  const requestChallenge = useCallback(async () => {
    if (!environment) return;
    setChallengeLoading(true);
    setChallengeToken(null);
    setError('');
    try {
      const res = await postRuntimeControlAction(environment, action, {});
      if (res.confirmation_required && res.confirmation_token) {
        setChallengeToken(res.confirmation_token);
        setRequiresTypedEnv(
          Boolean(res.requires_typed_environment ?? (environment === 'forex_live' && action === 'start')),
        );
        setWillAutoStop(res.will_auto_stop ?? null);
        setExpiresIn(res.expires_in_seconds ?? 300);
        setIdempotencyKey(createIdempotencyKey());
        requestAnimationFrame(() => checkboxRef.current?.focus());
        return;
      }
      setError('Máy chủ không trả về confirmation_token hợp lệ. Không giả lập thành công.');
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Lỗi kết nối';
      setError(`Không khởi tạo được xác nhận 2 bước (${msg}). Không giả lập trạng thái.`);
    } finally {
      setChallengeLoading(false);
    }
  }, [environment, action]);

  useEffect(() => {
    if (!open || !environment) return;
    setChecked(false);
    setTypedEnv('');
    setReason('');
    setSubmitting(false);
    setError('');
    setRequiresTypedEnv(environment === 'forex_live' && action === 'start');
    if (action === 'start' && (environment === 'forex_demo' || environment === 'forex_live')) {
      const peerId: RuntimeEnvId = environment === 'forex_demo' ? 'forex_live' : 'forex_demo';
      const peerRow = controls?.find((c) => c.environment === peerId);
      setWillAutoStop(peerRow && peerRow.enabled && peerRow.mode === 'open' ? peerId : null);
    } else {
      setWillAutoStop(null);
    }
    void requestChallenge();
  }, [open, environment, action, controls, requestChallenge]);

  if (!open || !environment) return null;

  const meta = getEnvironmentMeta(environment, forexAccounts);
  const isLiveStart = environment === 'forex_live' && action === 'start';
  const isForexStart = action === 'start' && (environment === 'forex_demo' || environment === 'forex_live');
  const peerEnv: RuntimeEnvId | null =
    environment === 'forex_demo' ? 'forex_live' : environment === 'forex_live' ? 'forex_demo' : null;
  const peerAcc = peerEnv ? forexAccounts?.[peerEnv] : null;
  const typedEnvOk = !requiresTypedEnv || typedEnv.trim() === environment;
  const canSubmit = Boolean(challengeToken) && checked && typedEnvOk && !submitting && !challengeLoading;

  async function handleConfirm() {
    if (!canSubmit || !environment || !challengeToken) return;
    setSubmitting(true);
    setError('');
    try {
      const result = await postRuntimeControlAction(environment, action, {
        confirmation_token: challengeToken,
        idempotency_key: idempotencyKey || createIdempotencyKey(),
        ...(requiresTypedEnv ? { confirm_environment: typedEnv.trim() } : {}),
        ...(reason.trim() ? { reason: reason.trim() } : {}),
      });
      if (!result.confirmation_required && result.enabled === (action === 'start')) {
        await onCompleted();
        onClose();
        return;
      }
      setError(
        `Phản hồi từ máy chủ không xác nhận trạng thái ${action === 'start' ? 'Bật' : 'Dừng'} cho ${meta.title}. Không giả lập thành công.`,
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Lỗi kết nối';
      setError(
        `Không thực hiện được ${action === 'start' ? 'Start' : 'Stop'} ${meta.title} (${msg}). Trạng thái giữ nguyên.`,
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-[var(--bg-backdrop)] p-3"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`${action === 'start' ? 'Bật' : 'Dừng'} ${meta.title}`}
        className={`flex max-h-[90dvh] w-full max-w-[540px] flex-col overflow-hidden rounded-xl border bg-surface-1 shadow-2xl ${
          isLiveStart ? 'border-[var(--accent-danger)]' : 'border-border-active'
        }`}
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            e.stopPropagation();
            onClose();
          }
        }}
      >
        <div
          className={`flex items-center justify-between gap-2 border-b px-4 py-3 ${
            isLiveStart ? 'border-bear-border bg-bear-bg/60' : 'border-border-base'
          }`}
        >
          <div className="flex min-w-0 items-center gap-2">
            {isLiveStart ? (
              <ShieldAlert size={18} className="shrink-0 text-[var(--bear-text)]" aria-hidden="true" />
            ) : action === 'start' ? (
              <Play size={16} className="shrink-0 text-bull" aria-hidden="true" />
            ) : (
              <Square size={16} className="shrink-0 text-[var(--warn-text)]" aria-hidden="true" />
            )}
            <strong className="truncate font-display text-[15px] font-bold text-text-primary">
              {isLiveStart
                ? `CẢNH BÁO TIỀN THẬT · Bật ${meta.title}`
                : action === 'start'
                  ? `Xác nhận Start ${meta.title}`
                  : `Xác nhận Stop ${meta.title}`}
            </strong>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Đóng hộp thoại"
            className="inline-flex size-11 shrink-0 items-center justify-center rounded-md border border-border-base bg-surface-2 text-text-secondary hover:bg-surface-3 hover:text-text-primary"
          >
            <X size={16} aria-hidden="true" />
          </button>
        </div>

        <div className="flex flex-col gap-3.5 overflow-y-auto p-4.5 pb-[max(1.125rem,env(safe-area-inset-bottom))]">
          {isLiveStart ? (
            <div className="flex items-start gap-2.5 rounded-lg border border-[var(--accent-danger)] bg-bear-bg p-3 text-xs leading-relaxed text-[var(--bear-text)]">
              <AlertTriangle size={18} className="mt-0.5 shrink-0" aria-hidden="true" />
              <div>
                <strong className="block text-[13px]">CẢNH BÁO GIAO DỊCH TIỀN THẬT (REAL MONEY)</strong>
                <span className="mt-1 block">
                  Thao tác này mở công tắc gửi lệnh mới trên tài khoản thật{' '}
                  <strong>
                    {forexAccounts?.forex_live ? `Exness Live (#${forexAccounts.forex_live})` : 'Exness Live'}
                  </strong>
                  . Lỗ/lãi phát sinh là tiền thật. Yêu cầu xác nhận 2 bước và gõ lại chính xác tên môi trường.
                </span>
              </div>
            </div>
          ) : action === 'stop' ? (
            <div className="flex items-start gap-2.5 rounded-lg border border-warn-border bg-warn-bg p-3 text-xs leading-relaxed text-[var(--warn-text)]">
              <AlertTriangle size={17} className="mt-0.5 shrink-0" aria-hidden="true" />
              <span>
                <strong>Ngừng mở mới, vẫn giữ SL/TP:</strong> {meta.title} sẽ chuyển sang chế độ{' '}
                <strong>Chỉ quản lý (manage_only)</strong>. Hệ thống ngừng mở vị thế mới nhưng vẫn giữ nguyên quản lý SL/TP bảo vệ và thoát lệnh cho các vị thế đang mở.
              </span>
            </div>
          ) : (
            <div className="flex items-start gap-2.5 rounded-lg border border-bull-border bg-bull-bg p-3 text-xs leading-relaxed text-bull">
              <CheckCircle2 size={17} className="mt-0.5 shrink-0" aria-hidden="true" />
              <span>
                Mở công tắc nhận tín hiệu và mở vị thế mới cho <strong>{meta.title}</strong> ({meta.subtitle}).
              </span>
            </div>
          )}

          {isForexStart && peerEnv && (
            <div
              className={`rounded-lg border px-3 py-2 text-xs leading-relaxed ${
                willAutoStop
                  ? 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
                  : 'border-border-base bg-surface-2 text-text-secondary'
              }`}
            >
              {willAutoStop === 'forex_live' ? (
                <span>
                  <strong>Chế độ loại trừ (Demo ⇄ Live):</strong> Bật <strong>Forex Demo</strong> sẽ{' '}
                  <strong>tự động tắt mở lệnh mới trên Forex Live</strong>
                  {peerAcc ? ` (#${peerAcc})` : ''} và chuyển bot sang kết nối Demo.
                </span>
              ) : willAutoStop === 'forex_demo' ? (
                <span>
                  <strong>Chế độ loại trừ (Demo ⇄ Live):</strong> Bật <strong>Forex Live (TIỀN THẬT)</strong> sẽ{' '}
                  <strong>tự động tắt Forex Demo</strong>
                  {peerAcc ? ` (#${peerAcc})` : ''} và chuyển kết nối bot sang tài khoản thật.
                </span>
              ) : (
                <span>
                  <strong>Loại trừ lẫn nhau:</strong> Forex Demo và Forex Live không chạy song song — bật{' '}
                  <strong>{meta.title}</strong> sẽ chuyển feed, C6 và runner sang tài khoản này.
                </span>
              )}
            </div>
          )}

          {haltedAll && action === 'start' && (
            <div className="rounded-lg border border-bear-border bg-bear-bg px-3 py-2.5 text-xs leading-relaxed text-[var(--bear-text)]">
              <strong>Lưu ý HALT đang thắng công tắc:</strong> HALT latch hiện đang kích hoạt. Dù bạn bật công tắc {meta.title}, mọi lệnh mở mới vẫn bị chặn cho đến khi thực hiện Rearm HALT thủ công.
            </div>
          )}

          {challengeLoading && (
            <div className="flex items-center gap-2 rounded-lg border border-border-base bg-surface-2 px-3 py-2.5 text-xs text-text-secondary">
              <RefreshCw size={14} className="animate-spin" aria-hidden="true" />
              <span>Đang lấy confirmation token bước 1 từ máy chủ…</span>
            </div>
          )}

          {challengeToken && (
            <>
              <div className="flex items-center justify-between rounded-md border border-border-subtle bg-surface-2 px-3 py-1.5 font-mono text-[11px] text-text-muted">
                <span>Bước 1 OK · Token sẵn sàng</span>
                <span>Hiệu lực: {expiresIn ?? 300}s</span>
              </div>

              <label className="flex cursor-pointer items-start gap-2.5 text-[13px] text-text-primary">
                <input
                  ref={checkboxRef}
                  type="checkbox"
                  checked={checked}
                  onChange={(e) => setChecked(e.target.checked)}
                  className="mt-0.5 size-4 shrink-0"
                />
                <span>
                  {isLiveStart
                    ? 'Tôi hiểu đây là tài khoản TIỀN THẬT (Forex Live), đã kiểm tra cấu hình rủi ro và chịu trách nhiệm cho lệnh mở mới.'
                    : action === 'stop'
                      ? `Tôi xác nhận dừng mở lệnh mới trên ${meta.title} (vẫn giữ SL/TP bảo vệ).`
                      : `Tôi xác nhận bật công tắc mở lệnh mới cho ${meta.title}.`}
                </span>
              </label>

              {requiresTypedEnv && (
                <div className="flex flex-col gap-1.5">
                  <label htmlFor="live-confirm-env" className="text-xs font-medium text-text-secondary">
                    Gõ lại chính xác tên môi trường{' '}
                    <kbd className="rounded border border-bear-border bg-bear-bg px-1.5 py-0.5 font-mono text-[11px] font-bold text-[var(--bear-text)]">
                      {environment}
                    </kbd>{' '}
                    để mở nút Start Live
                  </label>
                  <input
                    id="live-confirm-env"
                    type="text"
                    value={typedEnv}
                    onChange={(e) => setTypedEnv(e.target.value)}
                    placeholder={environment}
                    autoComplete="off"
                    className="w-full font-mono text-sm"
                  />
                </div>
              )}

              <div className="flex flex-col gap-1.5">
                <label htmlFor="env-control-reason" className="text-xs text-text-secondary">
                  Lý do thao tác (tùy chọn, lưu vào audit log)
                </label>
                <input
                  id="env-control-reason"
                  type="text"
                  maxLength={200}
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  placeholder={action === 'stop' ? 'Ví dụ: Bảo trì hoặc theo dõi tin mạnh' : 'Ví dụ: Mở phiên H4'}
                  className="w-full text-xs"
                />
              </div>
            </>
          )}

          {error && (
            <div
              role="alert"
              className="flex flex-col gap-2 rounded-lg border border-bear-border bg-bear-bg px-3 py-2.5 text-xs leading-relaxed text-[var(--bear-text)]"
            >
              <span>{error}</span>
              {!challengeToken && !challengeLoading && (
                <button
                  type="button"
                  onClick={() => void requestChallenge()}
                  className="inline-flex w-fit items-center gap-1 rounded border border-bear-border bg-surface-1 px-2.5 py-1 font-semibold text-text-primary hover:bg-surface-2"
                >
                  <RefreshCw size={12} aria-hidden="true" />
                  <span>Thử lại bước 1</span>
                </button>
              )}
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              onClick={onClose}
              className="inline-flex min-h-[44px] items-center justify-center rounded-md border border-border-base bg-surface-2 px-3.5 text-xs font-semibold text-text-primary hover:bg-surface-3"
            >
              Hủy
            </button>
            <button
              type="button"
              disabled={!canSubmit}
              onClick={() => void handleConfirm()}
              className={`inline-flex min-h-[44px] items-center justify-center gap-1.5 rounded-md border px-3.5 text-xs font-bold transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${
                isLiveStart
                  ? 'border-[var(--accent-danger)] bg-[var(--accent-danger)] text-white hover:bg-[var(--accent-danger-hover)]'
                  : action === 'start'
                    ? 'border-bull-border bg-bull text-[var(--text-inverse)] hover:opacity-90'
                    : 'border-warn-border bg-[var(--warn)] text-[var(--text-inverse)] hover:opacity-90'
              }`}
            >
              <span>
                {submitting
                  ? 'Đang gửi…'
                  : isLiveStart
                    ? 'XÁC NHẬN START LIVE (TIỀN THẬT)'
                    : action === 'start'
                      ? `XÁC NHẬN START`
                      : `XÁC NHẬN STOP`}
              </span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
