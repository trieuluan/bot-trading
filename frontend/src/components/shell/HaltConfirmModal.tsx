import { AlertTriangle, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';

interface HaltConfirmModalProps {
  open: boolean;
  haltedAll: boolean;
  onClose: () => void;
  onHalted: () => void;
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
  const checkboxRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    setChecked(false);
    setPhrase('');
    setSubmitting(false);
    setError('');
    const id = requestAnimationFrame(() => checkboxRef.current?.focus());
    return () => cancelAnimationFrame(id);
  }, [open]);

  if (!open) return null;

  const phraseOk = phrase.trim().toUpperCase() === 'HALT ALL';
  const canSubmit = checked && phraseOk && !submitting && !haltedAll;

  async function handleConfirm() {
    if (!canSubmit) return;
    setSubmitting(true);
    setError('');
    try {
      const response = await fetch('/api/risk/halt-all', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          acknowledged: true,
          confirm_phrase: 'HALT ALL',
        }),
      });
      if (!response.ok) {
        const detail =
          response.status === 404 || response.status === 405 || response.status === 501
            ? 'Backend C3 (POST /api/risk/halt-all) chưa triển khai trên máy chủ hiện tại. Hệ thống không giả lập trạng thái HALT.'
            : `Máy chủ trả về lỗi HTTP ${response.status}. Trạng thái HALT chưa được kích hoạt.`;
        setError(detail);
        return;
      }
      const data = (await response.json().catch(() => null)) as
        | { halted?: boolean; ok?: boolean }
        | null;
      if (data?.halted === true || data?.ok === true) {
        onHalted();
        onClose();
      } else {
        setError(
          'Phản hồi từ POST /api/risk/halt-all không xác nhận halted=true. Không giả lập thành công.',
        );
      }
    } catch {
      setError(
        'Không kết nối được backend C3 (POST /api/risk/halt-all). Hệ thống không giả lập trạng thái HALT.',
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
        aria-label="Xác nhận Dừng Khẩn Cấp Toàn Hệ Thống (HALT ALL)"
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
            Xác nhận Dừng Khẩn Cấp Toàn Hệ Thống (HALT ALL)
          </strong>
          <button
            type="button"
            onClick={onClose}
            aria-label="Đóng hộp thoại"
            className="inline-flex size-8 items-center justify-center rounded-md border border-border-base bg-surface-2 text-text-secondary hover:bg-surface-3 hover:text-text-primary"
          >
            <X size={16} aria-hidden="true" />
          </button>
        </div>

        <div className="flex flex-col gap-3.5 overflow-y-auto p-4.5">
          <div className="flex items-start gap-2.5 rounded-lg border border-bear-border bg-bear-bg p-3 text-xs leading-relaxed text-[var(--bear-text)]">
            <AlertTriangle size={17} className="mt-0.5 shrink-0" aria-hidden="true" />
            <span>
              {haltedAll
                ? 'Hệ thống đang ở trạng thái HALT ALL. Việc mở lệnh mới trên Paper, Demo và Shadow đang bị khóa; SL/TP bảo vệ vị thế mở vẫn được giữ.'
                : 'Lệnh này sẽ tạm dừng mở lệnh mới trên MEXC Paper, Exness Demo và Shadow; vẫn giữ SL/TP bảo vệ cho vị thế đang mở.'}
            </span>
          </div>

          {!haltedAll && (
            <>
              <label className="flex cursor-pointer items-start gap-2.5 text-[13px] text-text-primary">
                <input
                  ref={checkboxRef}
                  type="checkbox"
                  checked={checked}
                  onChange={(e) => setChecked(e.target.checked)}
                  className="mt-0.5 size-4 shrink-0"
                />
                <span>
                  Tôi đã kiểm tra vị thế mở, trạng thái feed và chịu trách nhiệm cho thao tác này.
                </span>
              </label>

              <div className="flex flex-col gap-1.5">
                <label htmlFor="halt-confirm-phrase" className="text-xs text-text-secondary">
                  Gõ chính xác cụm từ{' '}
                  <kbd className="rounded border border-border-base bg-surface-3 px-1.5 py-0.5 font-mono text-[11px] font-bold text-text-primary">
                    HALT ALL
                  </kbd>{' '}
                  để mở nút xác nhận
                </label>
                <input
                  id="halt-confirm-phrase"
                  type="text"
                  value={phrase}
                  onChange={(e) => setPhrase(e.target.value)}
                  placeholder="HALT ALL"
                  autoComplete="off"
                  className="w-full font-mono text-sm"
                />
              </div>
            </>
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
              className="inline-flex min-h-[40px] items-center justify-center rounded-md border border-border-base bg-surface-2 px-3.5 text-xs font-semibold text-text-primary hover:bg-surface-3"
            >
              {haltedAll ? 'Đóng' : 'Hủy'}
            </button>
            {!haltedAll && (
              <button
                type="button"
                disabled={!canSubmit}
                onClick={() => void handleConfirm()}
                className="inline-flex min-h-[40px] items-center justify-center rounded-md border border-[var(--accent-danger)] bg-[var(--accent-danger)] px-3.5 text-xs font-bold text-white transition-colors hover:bg-[var(--accent-danger-hover)] disabled:cursor-not-allowed disabled:opacity-45"
              >
                {submitting ? 'Đang gửi…' : 'KÍCH HOẠT HALT ALL'}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
