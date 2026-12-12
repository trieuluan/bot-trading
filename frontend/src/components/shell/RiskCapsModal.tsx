import { AlertTriangle, RefreshCw, X } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { createIdempotencyKey, postRiskCaps, type RiskCapEpoch } from '../../lib/c7-api';
import { FIELD_LABELS, aboveDefault, defaultCapsFor, diff, type RiskCapEnvId, type RiskCaps } from '../../lib/risk-caps';

interface Props {
  open: boolean;
  environment: RiskCapEnvId;
  envTitle: string;
  defaultCaps?: RiskCaps;
  next: RiskCaps;
  current: RiskCapEpoch;
  reason: string;
  revertTo?: number;
  onClose: () => void;
  onCompleted: () => Promise<void> | void;
}

// Two-step confirm: step 1 (empty token) -> server challenge bound to this exact payload; step 2 sends token.
export function RiskCapsModal({
  open,
  environment,
  envTitle,
  defaultCaps,
  next,
  current,
  reason,
  revertTo,
  onClose,
  onCompleted,
}: Props) {
  const [token, setToken] = useState<string | null>(null);
  const [serverAbove, setServerAbove] = useState<string[]>([]);
  const [requiresTypedFromServer, setRequiresTypedFromServer] = useState(false);
  const [key, setKey] = useState('');
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [checked, setChecked] = useState(false);
  const [typed, setTyped] = useState('');
  const [error, setError] = useState('');

  const challenge = useCallback(async () => {
    setLoading(true);
    setToken(null);
    setError('');
    try {
      const res = await postRiskCaps(
        { ...next, reason, ...(revertTo ? { revert_to_epoch: revertTo } : {}) },
        environment,
      );
      if (res.confirmation_required && res.confirmation_token) {
        setToken(res.confirmation_token);
        setServerAbove(res.above_default ?? []);
        setRequiresTypedFromServer(Boolean(res.requires_typed_environment));
        setKey(createIdempotencyKey());
        return;
      }
      setError('Máy chủ không trả về confirmation_token hợp lệ. Không giả lập thành công.');
    } catch (err) {
      setError(`Không khởi tạo được bước 1 (${err instanceof Error ? err.message : 'Lỗi kết nối'}). Không đổi cap.`);
    } finally {
      setLoading(false);
    }
  }, [environment, next, reason, revertTo]);

  useEffect(() => {
    if (!open) return;
    setChecked(false);
    setTyped('');
    void challenge();
  }, [open, challenge]);

  if (!open) return null;
  const baseDefaults = defaultCaps ?? defaultCapsFor(environment);
  const above = serverAbove.length ? serverAbove : aboveDefault(next, baseDefaults);
  const danger = above.length > 0;
  const requireTyped = danger || requiresTypedFromServer || environment === 'forex_live';
  const changes = diff(current.caps, next);
  const canSubmit =
    Boolean(token) &&
    checked &&
    (!requireTyped || typed.trim() === environment) &&
    !submitting &&
    !loading;

  async function confirm() {
    if (!canSubmit || !token) return;
    setSubmitting(true);
    setError('');
    try {
      const res = await postRiskCaps(
        {
          ...next,
          reason,
          confirmation_token: token,
          idempotency_key: key,
          ...(revertTo ? { revert_to_epoch: revertTo } : {}),
          ...(danger ? { confirm_above_default: true } : {}),
          ...(requireTyped ? { confirm_environment: typed.trim() } : {}),
        },
        environment,
      );
      if (!res.confirmation_required && res.epoch) {
        await onCompleted();
        onClose();
        return;
      }
      setError('Phản hồi không xác nhận epoch mới. Không giả lập thành công.');
    } catch (err) {
      setError(`Không lưu được cap (${err instanceof Error ? err.message : 'Lỗi kết nối'}). Cap giữ nguyên.`);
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
        aria-label="Xác nhận đổi cap rủi ro"
        className={`flex max-h-[90dvh] w-full max-w-[560px] flex-col overflow-hidden rounded-xl border bg-surface-1 shadow-2xl ${
          danger ? 'border-[var(--accent-danger)]' : 'border-border-active'
        }`}
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            e.stopPropagation();
            onClose();
          }
        }}
      >
        <div className="flex items-center justify-between gap-2 border-b border-border-base px-4 py-3">
          <strong className="font-display text-[15px] font-bold text-text-primary">
            Epoch mới · cap rủi ro {envTitle}
          </strong>
          <button
            type="button"
            onClick={onClose}
            aria-label="Đóng hộp thoại"
            className="inline-flex size-11 shrink-0 items-center justify-center rounded-md border border-border-base bg-surface-2 text-text-secondary hover:bg-surface-3"
          >
            <X size={16} aria-hidden="true" />
          </button>
        </div>
        <div className="flex flex-col gap-3.5 overflow-y-auto p-4.5 pb-[max(1.125rem,env(safe-area-inset-bottom))]">
          {danger && (
            <div
              role="alert"
              className="flex items-start gap-2.5 rounded-lg border border-[var(--accent-danger)] bg-bear-bg p-3 text-xs leading-relaxed text-[var(--bear-text)]"
            >
              <AlertTriangle size={18} className="mt-0.5 shrink-0" aria-hidden="true" />
              <div>
                <strong className="block text-[13px]">VƯỢT MỨC MẶC ĐỊNH — rủi ro tăng</strong>
                <span>
                  Cao hơn mặc định: {above.map((k) => FIELD_LABELS[k as keyof RiskCaps] ?? k).join(', ')}. Epoch được
                  gắn cờ <code>above_default</code>; gate/báo cáo tính epoch này là 1 trial riêng.
                </span>
              </div>
            </div>
          )}
          <ul className="flex flex-col gap-1 rounded-lg border border-border-subtle bg-surface-2 p-3 text-xs">
            {changes.length === 0 && <li className="text-text-muted">Không có thay đổi so với epoch #{current.id}.</li>}
            {changes.map((c) => (
              <li key={c.key} className="flex justify-between gap-2 font-mono">
                <span className="text-text-secondary">{FIELD_LABELS[c.key]}</span>
                <span className="text-text-primary">
                  {c.from} → <strong>{c.to}</strong>
                </span>
              </li>
            ))}
          </ul>
          <p className="text-xs leading-relaxed text-text-secondary">
            Vị thế đang mở giữ cap cũ (không sizing lại, không đóng ép). Cap mới chỉ áp cho lệnh vào mới từ đầu nến H4
            kế tiếp sau khi chạy lại. Hạ cap dưới exposure đang mở: lệnh vào mới chờ exposure tụt; lệnh thoát không bị
            chặn.
          </p>
          {loading && (
            <div className="flex items-center gap-2 text-xs text-text-secondary">
              <RefreshCw size={14} className="animate-spin" aria-hidden="true" />
              <span>Đang lấy token bước 1…</span>
            </div>
          )}
          {token && (
            <>
              <label className="flex cursor-pointer items-start gap-2.5 text-[13px] text-text-primary">
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={(e) => setChecked(e.target.checked)}
                  className="mt-0.5 size-4 shrink-0"
                />
                <span>
                  {danger
                    ? 'Tôi hiểu rủi ro tăng vượt mặc định và chịu trách nhiệm cho epoch mới.'
                    : 'Tôi xác nhận tạo epoch mới với cap trên.'}
                </span>
              </label>
              {requireTyped && (
                <div className="flex flex-col gap-1.5">
                  <label htmlFor="caps-confirm-env" className="text-xs font-medium text-text-secondary">
                    Gõ lại <kbd className="font-mono font-bold text-[var(--bear-text)]">{environment}</kbd> để mở nút xác nhận
                  </label>
                  <input
                    id="caps-confirm-env"
                    type="text"
                    value={typed}
                    onChange={(e) => setTyped(e.target.value)}
                    placeholder={environment}
                    autoComplete="off"
                    className="w-full font-mono text-sm"
                  />
                </div>
              )}
            </>
          )}
          {error && (
            <div
              role="alert"
              className="flex flex-col gap-2 rounded-lg border border-bear-border bg-bear-bg px-3 py-2.5 text-xs text-[var(--bear-text)]"
            >
              <span>{error}</span>
              {!token && !loading && (
                <button
                  type="button"
                  onClick={() => void challenge()}
                  className="inline-flex w-fit items-center gap-1 rounded border border-bear-border bg-surface-1 px-2.5 py-1 font-semibold text-text-primary"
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
              className="inline-flex min-h-[44px] items-center rounded-md border border-border-base bg-surface-2 px-3.5 text-xs font-semibold text-text-primary hover:bg-surface-3"
            >
              Hủy
            </button>
            <button
              type="button"
              disabled={!canSubmit}
              onClick={() => void confirm()}
              className={`inline-flex min-h-[44px] items-center rounded-md border px-3.5 text-xs font-bold disabled:cursor-not-allowed disabled:opacity-45 ${
                danger
                  ? 'border-[var(--accent-danger)] bg-[var(--accent-danger)] text-white'
                  : 'border-bull-border bg-bull text-[var(--text-inverse)]'
              }`}
            >
              {submitting ? 'Đang gửi…' : danger ? 'XÁC NHẬN VƯỢT MẶC ĐỊNH' : 'XÁC NHẬN TẠO EPOCH'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
