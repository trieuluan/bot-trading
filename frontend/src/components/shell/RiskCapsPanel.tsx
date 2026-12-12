import { AlertTriangle, Info, Lock, RotateCcw, ShieldAlert } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useTimezone } from '../../lib/timezone-context';
import {
  fetchRiskCaps,
  formatAccountMoney,
  type AccountCapitalsMap,
  type RiskCapEpoch,
  type RiskCapsState,
} from '../../lib/c7-api';
import {
  FIELD_LABELS,
  aboveDefault,
  defaultCapsFor,
  fromForm,
  toForm,
  validateCaps,
  type CapsForm,
  type RiskCapEnvId,
  type RiskCaps,
} from '../../lib/risk-caps';
import { RiskCapsModal } from './RiskCapsModal';

interface RiskCapsPanelProps {
  accountCapitals?: AccountCapitalsMap;
  selectedEnv?: RiskCapEnvId;
  onSelectEnv?: (env: RiskCapEnvId) => void;
}

type NumKey = Exclude<keyof CapsForm, 'daily_loss_mode'>;

const ENV_META: Record<
  RiskCapEnvId,
  {
    id: RiskCapEnvId;
    title: string;
    shortTitle: string;
    clusterLabel: string;
    clusterHint: string;
    notionalHint: string;
    beNote: string;
  }
> = {
  futures_paper: {
    id: 'futures_paper',
    title: 'Futures Paper',
    shortTitle: 'Futures Paper',
    clusterLabel: 'Cụm BTC-beta tối đa (cùng chiều)',
    clusterHint: 'Tương quan BTC >= 0.7 trong 90 ngày',
    notionalHint: 'SL Crypto rộng 4–8% → 1 lệnh ~0.1x equity',
    beNote:
      'Cơ chế Backend Futures: cluster="btc_beta" đếm các vị thế cùng chiều có tương quan BTC >= 0.7. Mặc định gross_max 2.0x.',
  },
  forex_demo: {
    id: 'forex_demo',
    title: 'Forex Demo',
    shortTitle: 'Forex Demo',
    clusterLabel: 'Tối đa cùng chiều / 1 đồng tiền',
    clusterHint: 'Kiểm từng đồng tiền (USD, EUR, JPY, XAU…)',
    notionalHint: 'SL Forex ~0.5–1% → 1 lệnh 0.5% ≈ 0.5x–1.0x equity',
    beNote:
      'Cơ chế Backend Forex (cluster="currency"): tách mỗi cặp thành 2 chân tiền tệ và chặn theo từng đồng tiền. Do SL Forex ngắn, mặc định gross_max là 6.0x (2.0x sẽ kẹt ở lệnh thứ 2–3).',
  },
  forex_live: {
    id: 'forex_live',
    title: 'Forex Live',
    shortTitle: 'Forex Live',
    clusterLabel: 'Tối đa cùng chiều / 1 đồng tiền',
    clusterHint: 'Kiểm từng đồng tiền (USD, EUR, JPY, XAU…)',
    notionalHint: 'Mặc định 4.0x (phù hợp SL ngắn & kiểm soát rủi ro)',
    beNote:
      'Môi trường tiền thật: đọc từ Epoch forex_live (trừ khi .env set cứng EXNESS_LIVE_*_PCT). Luôn yêu cầu gõ xác nhận forex_live khi lưu.',
  },
};

const ENV_ORDER: RiskCapEnvId[] = ['futures_paper', 'forex_demo', 'forex_live'];

const FIELDS: { key: NumKey; suffix: string; step: string }[] = [
  { key: 'risk_per_trade', suffix: '%', step: '0.05' },
  { key: 'risk_per_pair', suffix: '%', step: '0.1' },
  { key: 'risk_total', suffix: '%', step: '0.5' },
  { key: 'beta_max', suffix: 'vị thế', step: '1' },
  { key: 'gross_max', suffix: 'x', step: '0.5' },
  { key: 'daily_loss', suffix: '%', step: '0.5' },
];

export function RiskCapsPanel({
  accountCapitals,
  selectedEnv: controlledEnv,
  onSelectEnv,
}: RiskCapsPanelProps) {
  const { activeOffsetLabel, formatDateTime: fmtDateTime } = useTimezone();
  const [internalEnv, setInternalEnv] = useState<RiskCapEnvId>('futures_paper');
  const selectedEnv = controlledEnv ?? internalEnv;
  const setSelectedEnv = useCallback(
    (env: RiskCapEnvId) => {
      if (onSelectEnv) onSelectEnv(env);
      else setInternalEnv(env);
    },
    [onSelectEnv],
  );
  const [states, setStates] = useState<Partial<Record<RiskCapEnvId, RiskCapsState>>>({});
  const [loadError, setLoadError] = useState('');
  const [forms, setForms] = useState<Partial<Record<RiskCapEnvId, CapsForm>>>({});
  const [reason, setReason] = useState('');
  const [modal, setModal] = useState<{ caps: RiskCaps; revertTo?: number } | null>(null);

  const loadAll = useCallback(async () => {
    const settled = await Promise.allSettled(
      ENV_ORDER.map(async (env) => [env, await fetchRiskCaps(env)] as const),
    );
    const nextStates: Partial<Record<RiskCapEnvId, RiskCapsState>> = {};
    let firstErr = '';
    for (const item of settled) {
      if (item.status === 'fulfilled') {
        const [env, s] = item.value;
        nextStates[env] = s;
      } else if (!firstErr) {
        firstErr = item.reason instanceof Error ? item.reason.message : 'Lỗi kết nối';
      }
    }
    if (Object.keys(nextStates).length > 0) {
      setStates((prev) => ({ ...prev, ...nextStates }));
      setForms((prev) => {
        const updated = { ...prev };
        for (const [env, s] of Object.entries(nextStates) as [RiskCapEnvId, RiskCapsState][]) {
          if (!updated[env] || s.locked) {
            updated[env] = toForm(s.current.caps);
          }
        }
        return updated;
      });
      setLoadError('');
    } else if (firstErr) {
      setLoadError(firstErr);
    }
  }, []);

  const reloadCurrent = useCallback(async () => {
    const s = await fetchRiskCaps(selectedEnv);
    setStates((prev) => ({ ...prev, [selectedEnv]: s }));
    setForms((prev) => ({ ...prev, [selectedEnv]: toForm(s.current.caps) }));
  }, [selectedEnv]);

  useEffect(() => {
    void loadAll();
    const t = window.setInterval(() => void loadAll(), 30000);
    return () => window.clearInterval(t);
  }, [loadAll]);

  const state = states[selectedEnv] ?? null;
  const form = forms[selectedEnv] ?? null;
  const meta = ENV_META[selectedEnv];
  const defaults = state?.defaults ?? defaultCapsFor(selectedEnv);
  const defaultForm = useMemo(() => toForm(defaults), [defaults]);

  const parsed = useMemo(() => (form ? fromForm(form) : null), [form]);
  const errors = useMemo(() => validateCaps(parsed), [parsed]);
  const hasErrors = Object.keys(errors).length > 0;
  const locked = state?.locked ?? true;
  const above = parsed && !hasErrors ? aboveDefault(parsed, defaults) : [];
  const changed = Boolean(
    state && parsed && JSON.stringify(parsed) !== JSON.stringify(state.current.caps),
  );
  const canReview = !locked && !hasErrors && changed && reason.trim().length > 0;

  const capInfo = accountCapitals?.[selectedEnv];
  const activeEquity = capInfo?.equity ?? capInfo?.balance ?? null;
  const activeCurrency = capInfo?.currency ?? (selectedEnv === 'futures_paper' ? 'USDT' : 'USD');
  const perTradeAmount =
    activeEquity !== null && parsed && Number.isFinite(parsed.risk_per_trade)
      ? activeEquity * parsed.risk_per_trade
      : null;
  const totalRiskAmount =
    activeEquity !== null && parsed && Number.isFinite(parsed.risk_total)
      ? activeEquity * parsed.risk_total
      : null;
  const showLiveMinLotWarn =
    selectedEnv === 'forex_live' && perTradeAmount !== null && perTradeAmount < 3.0;

  if (!state || !form) {
    return (
      <section className="rounded-xl border border-border-base bg-surface-1 p-4 text-xs text-text-secondary">
        {loadError ? `Không tải được cap rủi ro (${loadError}).` : 'Đang tải cap rủi ro…'}
      </section>
    );
  }

  const setField = (k: keyof CapsForm, v: string) =>
    setForms((prev) => ({
      ...prev,
      [selectedEnv]: { ...form, [k]: v },
    }));

  return (
    <section
      aria-label={`Cap rủi ro ${meta.title}`}
      className="flex flex-col gap-3 rounded-xl border border-border-base bg-surface-1 p-4"
    >
      {/* Environment Tabs + Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-3">
        <div
          role="tablist"
          aria-label="Chọn môi trường cấu hình cap rủi ro"
          className="flex flex-wrap items-center gap-1.5"
        >
          {ENV_ORDER.map((envId) => {
            const m = ENV_META[envId];
            const envState = states[envId];
            const envLocked = envState?.locked ?? true;
            const isSelected = selectedEnv === envId;
            return (
              <button
                key={envId}
                type="button"
                role="tab"
                aria-selected={isSelected}
                onClick={() => {
                  setSelectedEnv(envId);
                  setReason('');
                }}
                className={`inline-flex min-h-[34px] items-center gap-1.5 rounded-lg border px-3 py-1 text-xs font-semibold transition-colors ${
                  isSelected
                    ? envId === 'forex_live'
                      ? 'border-bear-border bg-bear-bg text-[var(--bear-text)]'
                      : 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)]'
                    : 'border-border-base bg-surface-2 text-text-secondary hover:border-border-active hover:text-text-primary'
                }`}
              >
                {envLocked ? (
                  <Lock size={12} aria-hidden="true" />
                ) : (
                  <span className="size-2 rounded-full bg-bull" aria-hidden="true" />
                )}
                <span>{m.shortTitle}</span>
              </button>
            );
          })}
        </div>

        <div className="flex flex-wrap items-center gap-2 font-mono text-xs tabular-nums">
          <span className="text-text-muted">Vốn thực:</span>
          <strong className="text-text-primary">
            {formatAccountMoney(activeEquity, activeCurrency, { fallback: 'Chưa đồng bộ' })}
          </strong>
          {perTradeAmount !== null && (
            <>
              <span className="text-text-muted">·</span>
              <span className="text-text-secondary">
                1 lệnh:{' '}
                <strong className="text-text-primary">
                  {formatAccountMoney(perTradeAmount, activeCurrency)}
                </strong>
              </span>
            </>
          )}
        </div>
      </div>

      <header className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="font-display text-sm font-bold text-text-primary">
            Cap rủi ro · {meta.title}
          </h2>
          <p className="text-[11px] text-text-muted">
            Epoch hiện hành #{state.current.id} · chạy {(state.current.run_seconds / 86400).toFixed(1)} ngày · tách riêng khỏi các môi trường khác
          </p>
        </div>
        {locked && (
          <span className="inline-flex items-center gap-1 rounded border border-warn-border bg-warn-bg px-2 py-1 text-[11px] font-semibold text-[var(--warn-text)]">
            <Lock size={12} aria-hidden="true" /> Khóa khi {meta.shortTitle} chạy
          </span>
        )}
      </header>

      {locked && (
        <div role="status" className="rounded-lg border border-warn-border bg-warn-bg px-3 py-2 text-xs text-[var(--warn-text)]">
          {meta.title} đang chạy. Dừng riêng ({meta.title} → Stop) ở panel trên để sửa cap. API cũng từ chối (409) khi môi trường này đang bật.
        </div>
      )}

      {!locked && selectedEnv === 'forex_live' && (
        <div role="status" className="flex items-start gap-2 rounded-lg border border-bear-border bg-bear-bg px-3 py-2 text-xs text-[var(--bear-text)]">
          <ShieldAlert size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
          <span>
            <strong>Môi trường tiền thật (Forex Live):</strong> Đã mở khóa sửa khi dừng, nhưng mọi thay đổi đều bắt buộc gõ xác nhận <code>forex_live</code> ở bước lưu.
          </span>
        </div>
      )}

      <div className="flex items-start gap-2 rounded-lg border border-border-subtle bg-surface-2/60 px-3 py-2 text-[11px] text-text-secondary">
        <Info size={14} className="mt-0.5 shrink-0 text-[var(--env-demo-fg)]" aria-hidden="true" />
        <span>{meta.beNote}</span>
      </div>

      {showLiveMinLotWarn && (
        <div className="flex items-start gap-2 rounded-lg border border-warn-border bg-warn-bg px-3 py-2 text-xs text-[var(--warn-text)]">
          <AlertTriangle size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
          <span>
            Lưu ý min lot 0.01: với vốn Live {formatAccountMoney(activeEquity, activeCurrency)} và mức rủi ro mỗi lệnh{' '}
            {formatAccountMoney(perTradeAmount, activeCurrency)}, các cặp Forex SL 30–50 pip thường cần ~$3–5 cho 0.01 lot nên bot sẽ chặn hoặc fallback 1 chân.
          </span>
        </div>
      )}

      <fieldset disabled={locked} className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {FIELDS.map(({ key, suffix, step }) => {
          const raised = above.includes(key as keyof RiskCaps);
          const label =
            key === 'beta_max' ? meta.clusterLabel : FIELD_LABELS[key as keyof RiskCaps];
          const extraHint =
            key === 'risk_per_trade' && perTradeAmount !== null
              ? `≈ ${formatAccountMoney(perTradeAmount, activeCurrency)} / lệnh`
              : key === 'risk_total' && totalRiskAmount !== null
                ? `≈ ${formatAccountMoney(totalRiskAmount, activeCurrency)} toàn ví`
                : key === 'beta_max'
                  ? meta.clusterHint
                  : key === 'gross_max'
                    ? meta.notionalHint
                    : null;

          return (
            <div key={key} className="flex flex-col gap-1">
              <label htmlFor={`cap-${selectedEnv}-${key}`} className="text-xs font-medium text-text-secondary">
                {label}
              </label>
              <div className="flex items-center gap-1.5">
                <input
                  id={`cap-${selectedEnv}-${key}`}
                  type="number"
                  inputMode="decimal"
                  step={step}
                  min="0"
                  value={form[key]}
                  onChange={(e) => setField(key, e.target.value)}
                  aria-invalid={Boolean(errors[key as keyof RiskCaps])}
                  className={`w-full font-mono text-sm disabled:opacity-60 ${
                    raised ? 'border-[var(--accent-danger)] ring-1 ring-[var(--accent-danger)]' : ''
                  }`}
                />
                <span className="w-12 shrink-0 text-[11px] text-text-muted">{suffix}</span>
              </div>
              <span className="text-[11px] text-text-muted">
                mặc định {defaultForm[key]}
                {suffix === '%' ? '%' : ''}
                {extraHint ? ` · ${extraHint}` : ''}
              </span>
              {errors[key as keyof RiskCaps] && (
                <span role="alert" className="text-[11px] text-[var(--bear-text)]">
                  {errors[key as keyof RiskCaps]}
                </span>
              )}
              {raised && !errors[key as keyof RiskCaps] && (
                <span className="text-[11px] font-semibold text-[var(--bear-text)]">
                  Vượt mặc định · cần gõ {selectedEnv}
                </span>
              )}
            </div>
          );
        })}
        <div className="flex flex-col gap-1">
          <label htmlFor={`cap-${selectedEnv}-mode`} className="text-xs font-medium text-text-secondary">
            {FIELD_LABELS.daily_loss_mode}
          </label>
          <select
            id={`cap-${selectedEnv}-mode`}
            value={form.daily_loss_mode}
            onChange={(e) => setField('daily_loss_mode', e.target.value)}
            className="w-full text-sm disabled:opacity-60"
          >
            <option value="would_halt">would_halt (chỉ ghi nhận)</option>
            <option value="halt">halt (chặn lệnh vào mới)</option>
          </select>
          <span className="text-[11px] text-text-muted">mặc định {defaults.daily_loss_mode}</span>
        </div>
      </fieldset>

      <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <label htmlFor={`cap-${selectedEnv}-reason`} className="text-xs text-text-secondary">
            Lý do (bắt buộc, lưu audit riêng cho {meta.shortTitle})
          </label>
          <input
            id={`cap-${selectedEnv}-reason`}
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
          <caption className="pb-1 text-left text-xs font-semibold text-text-secondary">
            Lịch sử epoch · {meta.title} (bất biến)
          </caption>
          <thead className="text-text-muted">
            <tr>
              <th className="py-1 pr-2">#</th>
              <th className="pr-2">Thời gian ({activeOffsetLabel})</th>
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
                <td className="pr-2 font-mono" title={fmtDateTime(e.created_at, { fallback: e.created_at })}>
                  {fmtDateTime(e.created_at, {
                    includeTz: false,
                    fallback: e.created_at.slice(0, 16).replace('T', ' '),
                  })}
                </td>
                <td className="max-w-[220px] truncate pr-2" title={e.reason ?? ''}>
                  {e.reason ?? '—'}
                </td>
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
          environment={selectedEnv}
          envTitle={meta.title}
          defaultCaps={defaults}
          next={modal.caps}
          current={state.current}
          reason={modal.revertTo ? reason.trim() || `revert to epoch ${modal.revertTo}` : reason.trim()}
          revertTo={modal.revertTo}
          onClose={() => setModal(null)}
          onCompleted={async () => {
            setReason('');
            await reloadCurrent();
          }}
        />
      )}
    </section>
  );
}
