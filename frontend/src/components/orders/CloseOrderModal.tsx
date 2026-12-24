import { AlertTriangle, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { formatAccountMoney } from '../../lib/c7-api';
import { formatPriceValue } from '../../lib/f4-data';
import type { UnifiedOrderRow } from '../../types/brain';

export function CloseOrderModal({
  order,
  retry,
  current,
  confirmedToken,
  onClose,
  onSubmit,
}: {
  order: UnifiedOrderRow;
  retry: boolean;
  current: UnifiedOrderRow | null;
  confirmedToken: string | null;
  onClose: () => void;
  onSubmit: () => Promise<void>;
}) {
  const dialog = useRef<HTMLDivElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    cancel.current?.focus();
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const fresh = order.current_price != null && order.mark_updated_at != null && now - order.mark_updated_at <= 30;
  const check = current?.manual_close?.recheck;
  const invalidReason = !current || !current.runner_position_id || !['open', 'closing'].includes(current.status ?? '')
    ? 'Lệnh không còn mở hoặc không còn trong danh sách.'
    : retry && (current.status !== 'closing' || check?.state !== 'open' || check.token !== confirmedToken ||
        check.checked_at == null || now - check.checked_at > 60 || current.manual_close?.retry_pending)
      ? 'Kết quả kiểm tra đã thay đổi hoặc hết hạn. Hãy kiểm tra lại.'
      : !retry && (current.status !== 'open' || !!current.manual_close?.requested_at)
        ? 'Lệnh đang đóng hoặc đã có yêu cầu đóng.' : '';
  const parts = (order.split_parts ?? []).filter((part) => retry
    ? part.status === 'open' && !check?.unresolved?.includes(part.name)
    : part.status !== 'closed').sort((a, b) =>
    (Number(a.label?.match(/^TP(\d+)$/)?.[1]) || Infinity) - (Number(b.label?.match(/^TP(\d+)$/)?.[1]) || Infinity));
  const size =
    (retry ? check?.open_lots ?? order.size : order.size) == null
      ? 'Chưa có dữ liệu'
      : `${retry ? check?.open_lots ?? order.size : order.size} ${retry && check?.open_lots != null ? 'lot' : order.size_unit === 'coin' ? (order.symbol?.split('_')[0] ?? '') : (order.size_unit ?? '')}`;
  async function submit() {
    if (invalidReason) return;
    dialog.current?.focus();
    setSending(true);
    setError('');
    try {
      await onSubmit();
      onClose();
    } catch {
      setError('Chưa xác nhận được yêu cầu. Hãy làm mới và kiểm tra trạng thái trước khi thử lại.');
      requestAnimationFrame(() => cancel.current?.focus());
    } finally {
      setSending(false);
    }
  }
  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-[var(--bg-backdrop)] p-3 backdrop-blur-sm"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !sending) onClose();
      }}
    >
      <div
        ref={dialog}
        role="dialog"
        tabIndex={-1}
        aria-modal="true"
        aria-labelledby="close-order-title"
        className="flex max-h-[90dvh] w-full max-w-[540px] flex-col overflow-hidden rounded-xl border border-border-active bg-surface-1 shadow-2xl"
        onKeyDown={(event) => {
          event.stopPropagation();
          if (event.key === 'Escape' && !sending) {
            event.preventDefault();
            onClose();
          }
          if (event.key === 'Tab') {
            const controls = Array.from(
              dialog.current?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') ?? [],
            );
            if (!controls.length) {
              event.preventDefault();
              return;
            }
            if (event.shiftKey && document.activeElement === controls[0]) {
              event.preventDefault();
              controls[controls.length - 1].focus();
            } else if (
              !event.shiftKey &&
              document.activeElement === controls[controls.length - 1]
            ) {
              event.preventDefault();
              controls[0].focus();
            }
          }
        }}
      >
        <div className="flex items-center justify-between gap-2 border-b border-border-base px-4 py-3">
          <strong
            id="close-order-title"
            className="font-display text-[15px] font-bold text-text-primary"
          >
            {retry ? 'Xác nhận gửi lại' : 'Xác nhận đóng lệnh'} {order.symbol}
          </strong>
          <button
            type="button"
            aria-label="Đóng hộp thoại"
            disabled={sending}
            onClick={onClose}
            className="inline-flex size-11 items-center justify-center rounded-md border border-border-base bg-surface-2 text-text-secondary disabled:opacity-50"
          >
            <X size={16} />
          </button>
        </div>
        <div className="flex flex-col gap-3 overflow-y-auto p-4">
          {!retry && parts.length > 1 && (
            <div className="flex gap-2 rounded-lg border border-warn-border bg-warn-bg p-3 text-xs text-[var(--warn-text)]">
              <AlertTriangle size={16} className="shrink-0" />
              <span>
                <strong>Vị thế đang tách {parts.length} phần.</strong> Xác nhận sẽ đóng tất cả các
                phần còn mở. Không hỗ trợ đóng lẻ từng phần.
              </span>
            </div>
          )}
          {retry && (
            <div className="rounded-lg border border-warn-border bg-warn-bg p-3 text-xs text-[var(--warn-text)]">
              Đã kiểm tra trên Exness. Chỉ gửi lại nếu các phần vẫn còn mở và không thay đổi.
            </div>
          )}
          <div className="grid grid-cols-2 gap-3 rounded-lg border border-border-subtle bg-surface-2 p-3 text-xs">
            {[
              ['Cặp & Chiều', `${order.symbol ?? '—'} · ${(order.side ?? '—').toUpperCase()}`],
              ['Môi trường', order.environment === 'demo' ? 'Exness Demo' : 'MEXC Giả lập'],
              ['Mã lệnh', order.ticket ?? order.id],
              ['Khối lượng', size],
              ['Giá vào', formatPriceValue(order.entry)],
              ['Giá hiện tại', formatPriceValue(order.current_price)],
              [
                'Lãi / lỗ tạm tính',
                fresh && order.floating_pnl != null
                  ? formatAccountMoney(
                      order.floating_pnl,
                      order.market === 'futures' ? 'USDT' : 'USD',
                      { signed: true },
                    ) + (order.floating_r != null ? ` (Tạm ${order.floating_r > 0 ? '+' : ''}${order.floating_r.toFixed(2)}R)` : '')
                  : 'Chưa có dữ liệu',
              ],
            ].map(([label, value]) => (
              <div key={label}>
                <div className="text-text-muted">{label}</div>
                <div className={`mt-1 break-words font-mono font-semibold ${label === 'Lãi / lỗ tạm tính' && fresh && order.floating_pnl != null ? order.floating_pnl > 0 ? 'text-[var(--bull-text)]' : order.floating_pnl < 0 ? 'text-[var(--bear-text)]' : 'text-text-primary' : 'text-text-primary'}`}>
                  {value}
                </div>
              </div>
            ))}
          </div>
          {!fresh && (
            <p className="text-xs text-[var(--warn-text)]">
              Giá cũ hoặc chưa có; không hiển thị lãi / lỗ tạm tính.
            </p>
          )}
          {(retry || parts.length > 1) && (
            <div className="rounded-lg border border-warn-border bg-surface-2 p-3 text-xs text-text-secondary">
              <strong className="text-[var(--warn-text)]">{retry ? 'Các phần sẽ gửi đóng lại:' : 'Các phần sẽ đóng cùng lúc:'}</strong>
              {retry && check?.unresolved?.map((name) => <p key={name} className="mt-2 text-[var(--warn-text)]">Chưa rõ kết quả phần {(current?.split_parts ?? order.split_parts ?? []).find((part) => part.name === name)?.label ?? name}. Lần gửi này không gồm phần đó.</p>)}
              {parts.map((part, index) => (
                <div key={part.name} className="mt-2 flex flex-wrap justify-between gap-x-2 gap-y-0.5 font-mono">
                  <span className="whitespace-nowrap">
                    Phần {index + 1} ({part.label ?? part.name})
                  </span>
                  <span className="whitespace-nowrap">{part.status === 'unknown' || part.size == null ? 'Chưa rõ' : `${part.size} ${part.unit}`}{fresh && part.floating_pnl != null ? ` · ${formatAccountMoney(part.floating_pnl, 'USD', { signed: true })}` : ''}</span>
                </div>
              ))}
            </div>
          )}
          <div className="flex justify-between rounded-lg border border-border-subtle bg-surface-2 p-3 text-xs">
            <span className="text-text-muted">Lý do đóng ghi nhận</span>
            <strong className="text-text-primary">Đóng tay</strong>
          </div>
          {error && (
            <p role="alert" className="text-xs text-[var(--bear-text)]">
              {error}
            </p>
          )}
          {invalidReason && <p role="alert" className="text-xs text-[var(--warn-text)]">{invalidReason}</p>}
        </div>
        <div className="flex flex-col-reverse gap-2 border-t border-border-base p-4 sm:flex-row sm:justify-end">
          <button
            ref={cancel}
            type="button"
            disabled={sending}
            onClick={onClose}
            className="min-h-11 rounded-md border border-border-base bg-surface-2 px-4 text-xs font-bold text-text-primary focus:outline-2 focus:outline-offset-2 focus:outline-sky-400 disabled:opacity-50"
          >
            Giữ lệnh (Hủy)
          </button>
          <button
            type="button"
            disabled={sending || !!invalidReason}
            onClick={submit}
            className="min-h-11 rounded-md border border-bear-border bg-[var(--accent-danger)] px-4 text-xs font-bold text-white disabled:opacity-50"
          >
            {sending ? 'Đang gửi…' : retry ? 'Xác nhận gửi lại' : 'Xác nhận đóng lệnh'}
          </button>
        </div>
      </div>
    </div>
  );
}
