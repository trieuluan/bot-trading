import { Lock, RotateCcw } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { fetchRiskCaps, type RiskCapEpoch, type RiskCapsState } from '../../lib/c7-api';
import {
  DEFAULT_CAPS,
  FIELD_LABELS,
  aboveDefault,
  fromForm,
  toForm,
  validateCaps,
  type CapsForm,
  type RiskCaps,
} from '../../lib/risk-caps';
import { RiskCapsModal } from './RiskCapsModal';

type NumKey = Exclude<keyof CapsForm, 'daily_loss_mode'>;
const FIELDS: { key: NumKey; suffix: string; step: string }[] = [
  { key: 'risk_per_trade', suffix: '%', step: '0.05' },
  { key: 'risk_per_pair', suffix: '%', step: '0.1' },
  { key: 'risk_total', suffix: '%', step: '0.5' },
  { key: 'beta_max', suffix: 'vị thế', step: '1' },
  { key: 'gross_max', suffix: 'x', step: '0.5' },
  { key: 'daily_loss', suffix: '%', step: '0.5' },
];
const defaultText = (k: NumKey) => toForm(DEFAULT_CAPS)[k];

export function RiskCapsPanel() {
  const [state, setState] = useState<RiskCapsState | null>(null);
  const [loadError, setLoadError] = useState('');
  const [form, setForm] = useState<CapsForm | null>(null);
  const [reason, setReason] = useState('');
  const [modal, setModal] = useState<{ caps: RiskCaps; revertTo?: number } | null>(null);

  const load = useCallback(async () => {
    try {
      const s = await fetchRiskCaps();
      setState(s);
      setForm(toForm(s.current.caps));
      setLoadError('');
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : 'Lỗi kết nối');
    }
  }, []);
  useEffect(() => {
    void load();
    const t = window.setInterval(() => void load(), 30000);
    return () => window.clearInterval(t);
  }, [load]);

  const parsed = useMemo(() => (form ? fromForm(form) : null), [form]);
  const errors = useMemo(() => validateCaps(parsed), [parsed]);
  const hasErrors = Object.keys(errors).length > 0;
  const locked = state?.locked ?? true;
  const above = parsed && !hasErrors ? aboveDefault(parsed) : [];
  const changed = Boolean(state && parsed && JSON.stringify(parsed) !== JSON.stringify(state.current.caps));
  const canReview = !locked && !hasErrors && changed && reason.trim().length > 0;

  if (!state || !form) {
    return (
      <section className="rounded-xl border border-border-base bg-surface-1 p-4 text-xs text-text-secondary">
        {loadError ? `Không tải được cap rủi ro (${loadError}).` : 'Đang tải cap rủi ro…'}
      </section>
    );
  }
  const set = (k: keyof CapsForm, v: string) => setForm({ ...form, [k]: v });

  return (
    <section
      aria-label="Cap rủi ro Futures Paper"
      className="flex flex-col gap-3 rounded-xl border border-border-base bg-surface-1 p-4"
    >
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="font-display text-sm font-bold text-text-primary">Cap rủi ro · Futures Paper</h2>
          <p className="text-[11px] text-text-muted">
            Epoch hiện hành #{state.current.id} · chạy {(state.current.run_seconds / 86400).toFixed(1)} ngày · chỉ paper,
            không ảnh hưởng Live
          </p>
        </div>
        {locked && (
          <span className="inline-flex items-center gap-1 rounded border border-warn-border bg-warn-bg px-2 py-1 text-[11px] font-semibold text-[var(--warn-text)]">
            <Lock size={12} aria-hidden="true" /> Khóa khi bot chạy
          </span>
        )}
      </header>

      {locked && (
        <div role="status" className="rounded-lg border border-warn-border bg-warn-bg px-3 py-2 text-xs text-[var(--warn-text)]">
          Đang chạy. Dừng bot (Futures Paper → Stop) để sửa cap. API cũng từ chối (409) khi bot chạy.
        </div>
      )}

      <fieldset disabled={locked} className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {FIELDS.map(({ key, suffix, step }) => {
          const raised = above.includes(key as keyof RiskCaps);
          return (
            <div key={key} className="flex flex-col gap-1">
              <label htmlFor={`cap-${key}`} className="text-xs font-medium text-text-secondary">
                {FIELD_LABELS[key as keyof RiskCaps]}
              </label>
              <div className="flex items-center gap-1.5">
                <input
                  id={`cap-${key}`}
                  type="number"
                  inputMode="decimal"
                  step={step}
                  min="0"
                  value={form[key]}
                  onChange={(e) => set(key, e.target.value)}
                  aria-invalid={Boolean(errors[key as keyof RiskCaps])}
                  className={`w-full font-mono text-sm disabled:opacity-60 ${
                    raised ? 'border-[var(--accent-danger)] ring-1 ring-[var(--accent-danger)]' : ''
                  }`}
                />
                <span className="w-12 shrink-0 text-[11px] text-text-muted">{suffix}</span>
              </div>
              <span className="text-[11px] text-text-muted">mặc định {defaultText(key)}</span>
              {errors[key as keyof RiskCaps] && (
                <span role="alert" className="text-[11px] text-[var(--bear-text)]">
                  {errors[key as keyof RiskCaps]}
                </span>
              )}
              {raised && !errors[key as keyof RiskCaps] && (
                <span className="text-[11px] font-semibold text-[var(--bear-text)]">Vượt mặc định · cần xác nhận 2 bước</span>
              )}
            </div>
          );
        })}
        <div className="flex flex-col gap-1">
          <label htmlFor="cap-mode" className="text-xs font-medium text-text-secondary">
            {FIELD_LABELS.daily_loss_mode}
          </label>
          <select
            id="cap-mode"
            value={form.daily_loss_mode}
            onChange={(e) => set('daily_loss_mode', e.target.value)}
            className="w-full text-sm disabled:opacity-60"
          >
            <option value="would_halt">would_halt (chỉ ghi nhận)</option>
            <option value="halt">halt (chặn lệnh vào mới)</option>
          </select>
          <span className="text-[11px] text-text-muted">mặc định would_halt</span>
        </div>
      </fieldset>

      <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <label htmlFor="cap-reason" className="text-xs text-text-secondary">
            Lý do (bắt buộc, lưu audit)
          </label>
          <input
            id="cap-reason"
            type="text"
            maxLength={200}
            disabled={locked}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            className="w-full text-xs disabled:opacity-60"
          />
        </div>
        <button
          type="button"
          disabled={!canReview}
          onClick={() => parsed && setModal({ caps: parsed })}
          className="inline-flex min-h-[40px] items-center justify-center rounded-md border border-border-active bg-surface-2 px-3.5 text-xs font-bold text-text-primary hover:bg-surface-3 disabled:cursor-not-allowed disabled:opacity-45"
        >
          Xem thay đổi
        </button>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full min-w-[520px] text-left text-[11px]">
          <caption className="pb-1 text-left text-xs font-semibold text-text-secondary">Lịch sử epoch (bất biến)</caption>
          <thead className="text-text-muted">
            <tr>
              <th className="py-1 pr-2">#</th>
              <th className="pr-2">Thời gian</th>
              <th className="pr-2">Lý do</th>
              <th className="pr-2">Cờ</th>
              <th className="pr-2">Ngày chạy</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {state.history.map((e: RiskCapEpoch) => (
              <tr key={e.id} className="border-t border-border-subtle">
                <td className="py-1 pr-2 font-mono">{e.id}</td>
                <td className="pr-2 font-mono">{e.created_at.slice(0, 16).replace('T', ' ')}</td>
                <td className="max-w-[220px] truncate pr-2" title={e.reason ?? ''}>{e.reason ?? '—'}</td>
                <td className="pr-2">
                  {e.above_default ? (
                    <span className="font-semibold text-[var(--bear-text)]">above_default</span>
                  ) : (
                    '—'
                  )}
                </td>
                <td className="pr-2 font-mono">{(e.run_seconds / 86400).toFixed(1)}</td>
                <td>
                  {e.id !== state.current.id && (
                    <button
                      type="button"
                      disabled={locked}
                      onClick={() => setModal({ caps: e.caps, revertTo: e.id })}
                      className="inline-flex items-center gap-1 rounded border border-border-base px-2 py-1 font-semibold text-text-primary hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-45"
                    >
                      <RotateCcw size={11} aria-hidden="true" /> Hoàn tác về #{e.id}
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {modal && (
        <RiskCapsModal
          open
          next={modal.caps}
          current={state.current}
          reason={modal.revertTo ? reason.trim() || `revert to epoch ${modal.revertTo}` : reason.trim()}
          revertTo={modal.revertTo}
          onClose={() => setModal(null)}
          onCompleted={async () => {
            setReason('');
            await load();
          }}
        />
      )}
    </section>
  );
}
