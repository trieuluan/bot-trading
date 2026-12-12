import { AlertTriangle, RotateCcw, ShieldCheck, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { postRiskAction } from '../../lib/c7-api';

interface HaltConfirmModalProps {
  open: boolean;
  haltedAll: boolean;
  onClose: () => void;
  onHalted: (nextHalted: boolean) => void;
}

export function HaltConfirmModal({
  open,
  haltedAll,
  onClose,
  onHalted,
}: HaltConfirmModalProps) {
  const [checked, setChecked] = useState(false);
  const [phrase, setPhrase] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [adapters, setAdapters] = useState<Record<string, string> | null>(null);
  const checkboxRef = useRef<HTMLInputElement>(null);

  const action: 'halt' | 'rearm' = haltedAll ? 'rearm' : 'halt';
  const expectedPhrase = haltedAll ? 'REARM' : 'HALT ALL';

  useEffect(() => {
    if (!open) return;
    setChecked(false);
    setPhrase('');
    setSubmitting(false);
    setError('');
    setAdapters(null);
    const id = requestAnimationFrame(() => checkboxRef.current?.focus());
    return () => cancelAnimationFrame(id);
  }, [open, haltedAll]);

  if (!open) return null;

  const phraseOk = phrase.trim().toUpperCase() === expectedPhrase;
  const canSubmit = checked && phraseOk && !submitting;

  async function handleConfirm() {
    if (!canSubmit) return;
    setSubmitting(true);
    setError('');
    try {
      const challenge = await postRiskAction(action, {});
      if (challenge.adapters) setAdapters(challenge.adapters);

      if (challenge.confirmation_required && challenge.confirmation_token) {
        const result = await postRiskAction(action, {
          confirmation_token: challenge.confirmation_token,
          reconciled: action === 'rearm',
        });
        if (result.adapters) setAdapters(result.adapters);
        if (!result.confirmation_required && result.halted === (action === 'halt')) {
          onHalted(result.halted);
          onClose();
          return;
        }
        setError(
          `Phản hồi từ ${action === 'halt' ? 'POST /api/risk/halt-all' : 'POST /api/risk/rearm'} không xác nhận trạng thái mong muốn. Không giả lập thành công.`,
        );
        return;
      }

      if (!challenge.confirmation_required && challenge.halted === (action === 'halt')) {
        onHalted(challenge.halted);
        onClose();
        return;
      }

      setError(
        'Máy chủ không trả về confirmation_token hợp lệ. Không giả lập thành công.',
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Lỗi kết nối';
      setError(
        `Không thực hiện được ${action === 'halt' ? 'HALT ALL' : 'Rearm'} (${msg}). Hệ thống fail-closed: không giả lập trạng thái.`,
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
        aria-label={
          haltedAll
            ? 'Xác nhận Rearm Sau Đối Soát (2 bước)'
            : 'Xác nhận Dừng Khẩn Cấp Toàn Hệ Thống (HALT ALL)'
        }
        className="flex max-h-[88dvh] w-full max-w-[540px] flex-col overflow-hidden rounded-xl border border-border-active bg-surface-1 shadow-2xl"
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            e.stopPropagation();
            onClose();
          }
        }}
      >
        <div className="flex items-center justify-between gap-2 border-b border-border-base px-4 py-3">
          <strong className="font-display text-[15px] font-bold text-text-primary">
            {haltedAll
              ? 'Xác nhận Rearm Thủ Công (2 bước)'
              : 'Xác nhận Dừng Khẩn Cấp Toàn Hệ Thống (HALT ALL)'}
          </strong>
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
          {haltedAll ? (
            <div className="flex items-start gap-2.5 rounded-lg border border-warn-border bg-warn-bg p-3 text-xs leading-relaxed text-[var(--warn-text)]">
              <ShieldCheck size={17} className="mt-0.5 shrink-0" aria-hidden="true" />
              <span>
                HALT latch đang kích hoạt: mọi lệnh mở mới trên Paper, Demo và Shadow đều bị chặn;{' '}
                <strong>SL/TP bảo vệ vị thế đang mở vẫn được giữ</strong>. Chỉ Rearm sau khi đã đối soát broker và nguyên nhân chạm ngưỡng.
              </span>
            </div>
          ) : (
            <div className="flex items-start gap-2.5 rounded-lg border border-bear-border bg-bear-bg p-3 text-xs leading-relaxed text-[var(--bear-text)]">
              <AlertTriangle size={17} className="mt-0.5 shrink-0" aria-hidden="true" />
              <span>
                Lệnh này sẽ latch HALT bền vững: tạm dừng mở lệnh mới trên MEXC Paper, Exness Demo và Shadow;{' '}
                <strong>vẫn giữ SL/TP bảo vệ cho vị thế đang mở</strong>. Cần Rearm thủ công 2 bước sau đối soát để mở lại.
              </span>
            </div>
          )}

          <label className="flex cursor-pointer items-start gap-2.5 text-[13px] text-text-primary">
            <input
              ref={checkboxRef}
              type="checkbox"
              checked={checked}
              onChange={(e) => setChecked(e.target.checked)}
              className="mt-0.5 size-4 shrink-0"
            />
            <span>
              {haltedAll
                ? 'Tôi đã đối soát vị thế mở, lệnh chờ, SL/TP trên sàn và xác nhận nguyên nhân HALT đã được xử lý.'
                : 'Tôi đã kiểm tra vị thế mở, trạng thái feed và chịu trách nhiệm cho thao tác này.'}
            </span>
          </label>

          <div className="flex flex-col gap-1.5">
            <label htmlFor="halt-confirm-phrase" className="text-xs text-text-secondary">
              Gõ chính xác cụm từ{' '}
              <kbd className="rounded border border-border-base bg-surface-3 px-1.5 py-0.5 font-mono text-[11px] font-bold text-text-primary">
                {expectedPhrase}
              </kbd>{' '}
              để mở nút xác nhận
            </label>
            <input
              id="halt-confirm-phrase"
              type="text"
              value={phrase}
              onChange={(e) => setPhrase(e.target.value)}
              placeholder={expectedPhrase}
              autoComplete="off"
              className="w-full font-mono text-sm"
            />
          </div>

          {adapters && (
            <div className="rounded-lg border border-border-subtle bg-surface-2 px-3 py-2 text-[11px] text-text-secondary">
              <div className="font-semibold text-text-primary">Trạng thái adapter:</div>
              <div className="mt-1 flex flex-wrap gap-2 font-mono">
                {Object.entries(adapters).map(([name, status]) => (
                  <span
                    key={name}
                    className="rounded border border-border-base bg-surface-1 px-1.5 py-0.5"
                  >
                    {name}: {status}
                  </span>
                ))}
              </div>
            </div>
          )}

          {error && (
            <div
              role="alert"
              className="rounded-lg border border-bear-border bg-bear-bg px-3 py-2.5 text-xs leading-relaxed text-[var(--bear-text)]"
            >
              {error}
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
              className={`inline-flex min-h-[44px] items-center justify-center gap-1.5 rounded-md border px-3.5 text-xs font-bold text-white transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${
                haltedAll
                  ? 'border-bull-border bg-bull text-[var(--text-inverse)] hover:opacity-90'
                  : 'border-[var(--accent-danger)] bg-[var(--accent-danger)] hover:bg-[var(--accent-danger-hover)]'
              }`}
            >
              {haltedAll && <RotateCcw size={13} aria-hidden="true" />}
              <span>
                {submitting
                  ? 'Đang gửi…'
                  : haltedAll
                    ? 'XÁC NHẬN REARM'
                    : 'KÍCH HOẠT HALT ALL'}
              </span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
