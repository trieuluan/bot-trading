import { AlertTriangle, Info, Lock, ShieldAlert, X } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { EnvironmentBadge } from '../shell/EnvironmentBadge';
import { openPaperOrder } from '../../lib/api';
import { formatPairPrice } from '../../lib/brain-data';
import { formatAccountMoney } from '../../lib/c7-api';
import type { StrategyEvaluation } from '../../types/brain';
import type { UnifiedPair } from '../../lib/shell-config';

export interface DrawerAccountCapital {
  venueLabel: string;
  envBadge: 'paper' | 'demo' | 'live' | 'shadow';
  envLabel: string;
  accountId: string | null;
  currency: string;
  equity: number | null;
  balance: number | null;
  riskPerTradePct: number;
}

interface ManualOrderDrawerProps {
  open: boolean;
  pair: UnifiedPair;
  evaluation: StrategyEvaluation;
  currentPrice: number | null;
  haltedAll: boolean;
  apiConnected: boolean;
  accountCapital: DrawerAccountCapital;
  riskUsedPct: number | null;
  riskCapPct: number;
  isStale: boolean;
  onClose: () => void;
}

export function ManualOrderDrawer({
  open,
  pair,
  evaluation,
  currentPrice,
  haltedAll,
  apiConnected,
  accountCapital,
  riskUsedPct,
  riskCapPct,
  isStale,
  onClose,
}: ManualOrderDrawerProps) {
  const [side, setSide] = useState<'long' | 'short'>(evaluation.side ?? 'short');
  const [entryStr, setEntryStr] = useState('');
  const [stopStr, setStopStr] = useState('');
  const [targetStr, setTargetStr] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [submitMessage, setSubmitMessage] = useState<{
    type: 'ok' | 'err';
    text: string;
  } | null>(null);

  useEffect(() => {
    if (!open) return;
    const baseEntry = evaluation.entry ?? currentPrice;
    setSide(evaluation.side ?? 'short');
    setEntryStr(baseEntry !== null ? formatPairPrice(baseEntry, pair.decimals) : '');
    setStopStr(
      evaluation.stop !== null
        ? formatPairPrice(evaluation.stop, pair.decimals)
        : baseEntry !== null
          ? formatPairPrice(
              baseEntry * ((evaluation.side ?? 'short') === 'short' ? 1.02 : 0.98),
              pair.decimals,
            )
          : '',
    );
    setTargetStr(
      evaluation.target !== null
        ? formatPairPrice(evaluation.target, pair.decimals)
        : '',
    );
    setSubmitMessage(null);

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, pair.symbol, pair.decimals, evaluation.entry, evaluation.stop, evaluation.target, evaluation.side, currentPrice, onClose]);

  const entryNum = Number(entryStr);
  const stopNum = Number(stopStr);
  const targetNum = targetStr.trim() === '' ? null : Number(targetStr);

  const sizing = useMemo(() => {
    const riskPerTradePct = accountCapital.riskPerTradePct > 0 ? accountCapital.riskPerTradePct : 0.5;
    const equity = accountCapital.equity;
    const hasEquity = typeof equity === 'number' && Number.isFinite(equity) && equity > 0;
    const riskAmount = hasEquity ? equity * (riskPerTradePct / 100) : null;
    const stopDistance =
      Number.isFinite(entryNum) && Number.isFinite(stopNum)
        ? Math.abs(entryNum - stopNum)
        : 0;
    const stopValid =
      stopDistance > 0 &&
      ((side === 'long' && stopNum < entryNum) ||
        (side === 'short' && stopNum > entryNum));

    const unit = pair.market === 'futures' ? pair.symbol.split('_')[0] : 'lot';
    const contractSize = pair.symbol === 'XAUUSD' ? 100 : 100000;
    const rawSize =
      hasEquity && riskAmount !== null && stopValid && entryNum > 0
        ? pair.market === 'futures'
          ? riskAmount / stopDistance
          : riskAmount / (stopDistance * contractSize)
        : null;
    const currentRisk = riskUsedPct ?? 0;
    const projectedRisk = currentRisk + riskPerTradePct;
    const exceedsCap = projectedRisk > riskCapPct;

    return {
      riskPerTradePct,
      riskAmount,
      stopValid,
      size: rawSize,
      unit,
      projectedRisk,
      exceedsCap,
    };
  }, [entryNum, stopNum, side, accountCapital.equity, accountCapital.riskPerTradePct, pair.market, pair.symbol, riskUsedPct, riskCapPct]);

  const lockReason = useMemo(() => {
    if (haltedAll) {
      return 'HALT ALL đang kích hoạt: chặn mọi lệnh mới, chỉ giữ SL/TP bảo vệ.';
    }
    if (pair.env === 'shadow') {
      return 'Chế độ SHADOW chỉ ghi evaluation_trace và quan sát, không bao giờ gửi lệnh.';
    }
    if (pair.market === 'forex') {
      return accountCapital.envBadge === 'live'
        ? 'Exness Live do bot tự động quản lý — không đặt lệnh thủ công từ drawer.'
        : 'Exness Demo do bot tự động quản lý — không đặt lệnh thủ công từ drawer.';
    }
    if (isStale) {
      return 'Dữ liệu nến hoặc quote đang stale — hệ thống fail-closed.';
    }
    if (evaluation.state === 'unavailable' || evaluation.state === 'invalid') {
      return `Trạng thái evaluate() là ${evaluation.state.toUpperCase()}: thiếu dữ liệu/warmup hợp lệ.`;
    }
    if (accountCapital.equity === null || accountCapital.equity <= 0) {
      return 'Chưa đồng bộ được vốn thực tế của ví — không tự giả lập khối lượng.';
    }
    if (sizing.exceedsCap) {
      return `Vượt trần rủi ro danh mục ${riskCapPct.toFixed(1)}% (${sizing.projectedRisk.toFixed(1)}%).`;
    }
    if (!apiConnected) {
      return 'API backend chưa kết nối — không thể gửi lệnh Paper thực tế.';
    }
    return null;
  }, [haltedAll, pair.env, pair.market, accountCapital.envBadge, accountCapital.equity, isStale, evaluation.state, sizing.exceedsCap, riskCapPct, sizing.projectedRisk, apiConnected]);

  if (!open) return null;

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (lockReason || !sizing.stopValid || sizing.size === null) return;
    setSubmitting(true);
    setSubmitMessage(null);
    try {
      const notionalUsd = Number((sizing.size * entryNum).toFixed(2));
      const result = await openPaperOrder({
        request_id: `manual-${pair.symbol}-${Date.now()}`,
        side,
        notional: notionalUsd,
        stop: stopNum,
        target: targetNum ?? stopNum,
      });
      setSubmitMessage({
        type: 'ok',
        text: `Đã gửi lệnh Paper thủ công #${result.trade_id} (${pair.display}).`,
      });
    } catch (err) {
      setSubmitMessage({
        type: 'err',
        text: err instanceof Error ? err.message : 'Gửi lệnh thất bại.',
      });
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-[70] flex justify-end bg-[var(--bg-backdrop)]"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <aside
        role="dialog"
        aria-modal="true"
        aria-label={`Đặt lệnh thủ công ${pair.display}`}
        className="flex h-full w-full max-w-[420px] flex-col border-l border-border-active bg-surface-1 shadow-2xl"
      >
        <div className="flex items-start justify-between gap-3 border-b border-border-base px-5 py-4">
          <div className="min-w-0">
            <h2 className="font-display text-base font-bold text-text-primary">
              Đặt lệnh (Thủ công) · {pair.display}
            </h2>
            <div className="mt-1.5 flex items-center gap-2">
              <EnvironmentBadge env={accountCapital.envBadge} label={accountCapital.envLabel} />
              <span className="font-mono text-[11px] text-text-muted">
                {accountCapital.venueLabel} · H4/D1
              </span>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Đóng drawer đặt lệnh"
            className="inline-flex size-8 shrink-0 items-center justify-center rounded-md border border-border-base bg-surface-2 text-text-secondary hover:bg-surface-3"
          >
            <X size={15} aria-hidden="true" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="flex flex-1 flex-col gap-4 overflow-y-auto p-5">
          <div className="flex items-start gap-2.5 rounded-lg border border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] p-3 text-xs leading-relaxed text-[var(--env-demo-fg)]">
            <Info size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
            <span>
              Lệnh chính do engine bot phát tự động theo nến đóng H4/D1. Ticket thủ công này chỉ là công cụ phụ và vẫn qua Risk Gate 4%.
            </span>
          </div>

          {lockReason && (
            <div className="flex items-start gap-2.5 rounded-lg border border-warn-border bg-warn-bg p-3 text-xs leading-relaxed text-[var(--warn-text)]">
              {haltedAll ? (
                <ShieldAlert size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
              ) : (
                <Lock size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
              )}
              <span>{lockReason}</span>
            </div>
          )}

          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              onClick={() => setSide('long')}
              className={`min-h-[40px] rounded-md border text-xs font-bold transition-colors ${
                side === 'long'
                  ? 'border-bull-border bg-bull-bg text-bull'
                  : 'border-border-base bg-surface-2 text-text-secondary hover:bg-surface-3'
              }`}
            >
              ↗ MUA / LONG
            </button>
            <button
              type="button"
              onClick={() => setSide('short')}
              className={`min-h-[40px] rounded-md border text-xs font-bold transition-colors ${
                side === 'short'
                  ? 'border-bear-border bg-bear-bg text-[var(--bear-text)]'
                  : 'border-border-base bg-surface-2 text-text-secondary hover:bg-surface-3'
              }`}
            >
              ↘ BÁN / SHORT
            </button>
          </div>

          <div className="flex flex-col gap-1.5">
            <label htmlFor="manual-entry-price" className="text-xs font-medium text-text-secondary">
              Giá vào dự kiến (Next Open / Limit)
            </label>
            <input
              id="manual-entry-price"
              type="number"
              step="any"
              value={entryStr}
              onChange={(e) => setEntryStr(e.target.value)}
              className="font-mono text-sm tabular-nums"
              required
            />
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div className="flex flex-col gap-1.5">
              <label htmlFor="manual-stop-price" className="text-xs font-medium text-text-secondary">
                Stop Loss (2 ATR)
              </label>
              <input
                id="manual-stop-price"
                type="number"
                step="any"
                value={stopStr}
                onChange={(e) => setStopStr(e.target.value)}
                className="font-mono text-sm tabular-nums"
                required
              />
            </div>

            <div className="flex flex-col gap-1.5">
              <label htmlFor="manual-target-price" className="text-xs font-medium text-text-secondary">
                Take Profit
              </label>
              <input
                id="manual-target-price"
                type="text"
                value={targetStr}
                placeholder="null (Thoát kênh)"
                onChange={(e) => setTargetStr(e.target.value)}
                className="font-mono text-sm tabular-nums"
              />
            </div>
          </div>

          {!sizing.stopValid && entryStr !== '' && stopStr !== '' && (
            <div className="flex items-center gap-2 rounded-md border border-bear-border bg-bear-bg px-3 py-2 text-xs text-[var(--bear-text)]">
              <AlertTriangle size={14} className="shrink-0" aria-hidden="true" />
              <span>Stop Loss sai phía so với chiều {side.toUpperCase()}.</span>
            </div>
          )}

          <div className="rounded-lg border border-border-base bg-surface-2 p-3.5 text-xs">
            <div className="flex items-center justify-between py-1">
              <span className="text-text-muted">Ví áp dụng</span>
              <span className="font-semibold text-text-primary">
                {accountCapital.venueLabel}
                {accountCapital.accountId ? ` (#${accountCapital.accountId})` : ''}
              </span>
            </div>
            <div className="flex items-center justify-between py-1">
              <span className="text-text-muted">Equity tính khối lượng</span>
              <span className="font-mono font-bold text-text-primary tabular-nums">
                {formatAccountMoney(accountCapital.equity, accountCapital.currency, { fallback: 'Chưa đồng bộ' })}
              </span>
            </div>
            <div className="flex items-center justify-between border-b border-border-subtle pb-1.5 pt-0.5">
              <span className="text-text-muted">Balance chốt</span>
              <span className="font-mono text-text-secondary tabular-nums">
                {formatAccountMoney(accountCapital.balance, accountCapital.currency, { fallback: '—' })}
              </span>
            </div>
            <div className="flex items-center justify-between py-1 pt-1.5">
              <span className="text-text-muted">Risk / lệnh ({sizing.riskPerTradePct.toFixed(1)}% equity)</span>
              <span className="font-mono font-semibold text-text-primary tabular-nums">
                {formatAccountMoney(sizing.riskAmount, accountCapital.currency)}
              </span>
            </div>
            <div className="flex items-center justify-between py-1">
              <span className="text-text-muted">Size tính tự động từ SL</span>
              <span className="font-mono font-bold text-[var(--env-demo-fg)] tabular-nums">
                {sizing.size !== null
                  ? `${sizing.size.toFixed(pair.market === 'futures' ? 0 : 2)} ${sizing.unit}`
                  : '—'}
              </span>
            </div>
            <div className="flex items-center justify-between py-1">
              <span className="text-text-muted">Ngân sách danh mục sau lệnh</span>
              <span className="font-mono font-semibold text-text-primary tabular-nums">
                {sizing.projectedRisk.toFixed(1)}% / {riskCapPct.toFixed(1)}%
              </span>
            </div>
            <div className="flex items-center justify-between py-1">
              <span className="text-text-muted">Phí + Trượt giá ước tính</span>
              <span className="font-mono text-text-secondary">
                {pair.market === 'futures' ? '10 bps + funding' : 'Spread bid/ask + swap'}
              </span>
            </div>
          </div>

          {submitMessage && (
            <div
              className={`rounded-md border px-3 py-2 text-xs ${
                submitMessage.type === 'ok'
                  ? 'border-bull-border bg-bull-bg text-bull'
                  : 'border-bear-border bg-bear-bg text-[var(--bear-text)]'
              }`}
            >
              {submitMessage.text}
            </div>
          )}

          <div className="mt-auto pt-2">
            <button
              type="submit"
              disabled={Boolean(lockReason) || !sizing.stopValid || submitting}
              className={`inline-flex min-h-[44px] w-full items-center justify-center rounded-md px-4 text-xs font-bold transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${
                side === 'long'
                  ? 'bg-bull text-[var(--text-inverse)] hover:opacity-90'
                  : 'bg-[var(--accent-danger)] text-white hover:bg-[var(--accent-danger-hover)]'
              }`}
            >
              {submitting
                ? 'Đang gửi lệnh...'
                : `Gửi lệnh thủ công ${side.toUpperCase()} (${accountCapital.envLabel})`}
            </button>
          </div>
        </form>
      </aside>
    </div>
  );
}
