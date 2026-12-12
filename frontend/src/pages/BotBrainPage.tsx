import { Clock, Search } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { EnvironmentBadge } from '../components/shell/EnvironmentBadge';
import { EvalStateBadge } from '../components/chart/EvalStateBadge';
import {
  computeNextCandleClose,
  fetchBrainOverview,
  fetchRiskStatus,
  fetchServerTimeOffset,
} from '../lib/c7-api';
import {
  buildUnavailablePairOverview,
  formatPairPrice,
  strategyVersionLabel,
  mapBrainOverviewResponse,
} from '../lib/brain-data';
import { extractSetupQuality } from '../lib/setup-quality';
import { UNIFIED_PAIRS, type EnvFilter, type UnifiedPair } from '../lib/shell-config';
import { useTimezone } from '../lib/timezone-context';
import type { PairBrainOverview } from '../types/brain';

type BrainFilterTab = 'all' | 'ready' | 'dynamic' | 'futures' | 'forex';

interface BotBrainPageProps {
  envFilter: EnvFilter;
  apiConnected: boolean;
  onSelectPair: (pair: UnifiedPair) => void;
}

export function BotBrainPage({
  envFilter,
  apiConnected,
  onSelectPair,
}: BotBrainPageProps) {
  const { formatDateTime: fmtDateTime, localizeUtcText } = useTimezone();
  const [tab, setTab] = useState<BrainFilterTab>('all');
  const [query, setQuery] = useState('');
  const [serverOffsetMs, setServerOffsetMs] = useState(0);
  const [countdown, setCountdown] = useState(() => computeNextCandleClose('H4', 0));
  const [riskAvailable, setRiskAvailable] = useState(false);
  const [livePairs, setLivePairs] = useState<PairBrainOverview[] | null>(null);
  const [brainError, setBrainError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchServerTimeOffset().then(({ offsetMs }) => {
      if (!cancelled) {
        setServerOffsetMs(offsetMs);
        setCountdown(computeNextCandleClose('H4', offsetMs));
      }
    });
    fetchRiskStatus()
      .then((res) => {
        if (!cancelled) {
          const fieldValues = Object.values(res).filter(
            (v) => typeof v === 'object' && v !== null,
          );
          const allUnavail =
            fieldValues.length === 0 ||
            fieldValues.every(
              (v) => typeof v === 'object' && v !== null && v.status === 'unavailable',
            );
          setRiskAvailable(!allUnavail);
        }
      })
      .catch(() => {
        if (!cancelled) setRiskAvailable(false);
      });
    const loadBrain = () => {
      fetchBrainOverview()
        .then((res) => {
          if (!cancelled && Array.isArray(res.pairs)) {
            setLivePairs(mapBrainOverviewResponse(res.pairs));
            setBrainError(null);
          }
        })
        .catch((err) => {
          if (!cancelled) {
            setBrainError(err instanceof Error ? err.message : 'Không tải được Bot Brain overview');
          }
        });
    };
    loadBrain();
    const timer = window.setInterval(loadBrain, 15000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    const id = window.setInterval(() => {
      setCountdown(computeNextCandleClose('H4', serverOffsetMs));
    }, 1000);
    return () => window.clearInterval(id);
  }, [serverOffsetMs]);

  const allPairs: PairBrainOverview[] = useMemo(() => {
    if (livePairs) {
      return livePairs;
    }
    return UNIFIED_PAIRS.map((p) =>
      buildUnavailablePairOverview(
        p,
        brainError ?? 'Đang tải evaluation_trace từ API…',
      ),
    );
  }, [livePairs, brainError]);

  const envScoped = useMemo(() => {
    if (envFilter === 'all' || envFilter === 'shadow') return allPairs;
    return allPairs.filter((item) => item.pair.env === envFilter);
  }, [allPairs, envFilter]);

  const counts = useMemo(() => {
    const ready = envScoped.filter((p) => p.evalState === 'ready');
    const dynamic = envScoped.filter((p) => Boolean(p.executionBadge));
    const unavailableOrInvalid = envScoped.filter(
      (p) => p.evalState === 'unavailable' || p.evalState === 'invalid',
    );
    const noSignal = envScoped.filter((p) => p.evalState === 'no_signal');
    const futures = envScoped.filter((p) => p.pair.market === 'futures');
    const forex = envScoped.filter((p) => p.pair.market === 'forex');
    return {
      all: envScoped.length,
      ready,
      dynamic: dynamic.length,
      unavailableOrInvalid,
      noSignal,
      futures: futures.length,
      forex: forex.length,
    };
  }, [envScoped]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return envScoped.filter((item) => {
      if (tab === 'ready' && item.evalState !== 'ready') return false;
      if (tab === 'dynamic' && !item.executionBadge) return false;
      if (tab === 'futures' && item.pair.market !== 'futures') return false;
      if (tab === 'forex' && item.pair.market !== 'forex') return false;
      if (!q) return true;
      return (
        item.pair.symbol.toLowerCase().includes(q) ||
        item.pair.display.toLowerCase().includes(q) ||
        item.signalLabel.toLowerCase().includes(q) ||
        item.summaryText.toLowerCase().includes(q)
      );
    });
  }, [envScoped, tab, query]);

  return (
    <div className="flex flex-col gap-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="font-display text-xl font-bold leading-tight text-text-primary">
            Bot Brain · Pipeline &amp; Tổng Quan 21 Cặp
          </h1>
          <p className="mt-1 text-xs text-text-muted">
            Nến đóng H4/D1 UTC → evaluate() từng chiến thuật → Checklist khối → Risk Gate (≤ 4%) → Lệnh Paper / Demo / Shadow
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span
            className="inline-flex min-h-[34px] items-center gap-1.5 rounded-md border border-border-base bg-surface-1 px-3 font-mono text-xs text-text-secondary tabular-nums"
            title={`Nến H4 kế đóng lúc ${fmtDateTime(countdown.nextCloseSec, { fallback: countdown.nextCloseUtcIso })}`}
          >
            <Clock size={13} className="text-text-muted" aria-hidden="true" />
            <span>
              Đóng nến H4 kế: <strong className="text-text-primary">{countdown.remainingText}</strong>
            </span>
          </span>
        </div>
      </div>

      {brainError && (
        <div role="alert" className="rounded-xl border border-bear-border bg-bear-bg px-4 py-3 text-xs text-[var(--bear-text)]">
          Lỗi API Bot Brain: {brainError}
        </div>
      )}

      {/* 4 KPI cards */}
      <section aria-label="Tổng quan trạng thái 21 cặp" className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <article className="rounded-xl border border-border-base bg-surface-1 p-4">
          <div className="text-xs text-text-muted">Trạng thái READY</div>
          <div className="mt-1.5 font-display text-2xl font-bold text-text-primary tabular-nums">
            {counts.ready.length} cặp
          </div>
          <p className="mt-1 truncate text-[11px] text-text-muted">
            {counts.ready.length > 0
              ? counts.ready.map((r) => r.pair.symbol).join(', ')
              : 'Chưa có cặp nào đạt READY'}
          </p>
        </article>

        <article className="rounded-xl border border-border-base bg-surface-1 p-4">
          <div className="text-xs text-text-muted">UNAVAILABLE / INVALID</div>
          <div className="mt-1.5 font-display text-2xl font-bold text-text-primary tabular-nums">
            {counts.unavailableOrInvalid.length} cặp
          </div>
          <p className="mt-1 text-[11px] text-text-muted">
            Thiếu funding/swap hoặc warmup nến H4/D1
          </p>
        </article>

        <article className="rounded-xl border border-border-base bg-surface-1 p-4">
          <div className="text-xs text-text-muted">no_signal (H4/D1)</div>
          <div className="mt-1.5 font-display text-2xl font-bold text-text-primary tabular-nums">
            {counts.noSignal.length} cặp
          </div>
          <p className="mt-1 text-[11px] text-text-muted">
            Đạt warmup, chưa có tín hiệu đóng nến
          </p>
        </article>

        <article className="rounded-xl border border-border-base bg-surface-1 p-4">
          <div className="text-xs text-text-muted">Risk Gate Danh mục</div>
          {(() => {
            const sampleRiskUsed = envScoped.find((p) => p.riskUsedPct !== null)?.riskUsedPct ?? null;
            const sampleCap = envScoped[0]?.riskCapPct ?? 4.0;
            const sampleOrder = envScoped[0]?.orderRiskPct ?? 0.5;
            const showValue = riskAvailable && sampleRiskUsed !== null;
            const used = sampleRiskUsed;
            return (
              <>
                <div className="mt-1.5 font-mono text-2xl font-bold text-text-primary tabular-nums">
                  {showValue && used !== null
                    ? `${used.toFixed(1)}% / ${sampleCap.toFixed(1)}%`
                    : `— / ${sampleCap.toFixed(1)}%`}
                </div>
                <p className="mt-1 text-[11px] text-text-muted">
                  {showValue && used !== null
                    ? `${sampleOrder}%/lệnh · Còn lại ${Math.max(0, sampleCap - used).toFixed(1)}%`
                    : 'C3 risk status: unavailable'}
                </p>
              </>
            );
          })()}
        </article>
      </section>

      {/* Filter tabs + Search */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5" role="tablist" aria-label="Lọc danh sách 21 cặp">
          {(
            [
              { id: 'all', label: `Tất cả (${counts.all})` },
              { id: 'ready', label: `READY (${counts.ready.length})` },
              { id: 'dynamic', label: `Thực thi động (${counts.dynamic})` },
              { id: 'futures', label: `Futures (${counts.futures})` },
              { id: 'forex', label: `Forex (${counts.forex})` },
            ] as { id: BrainFilterTab; label: string }[]
          ).map((item) => {
            const active = tab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setTab(item.id)}
                className={`min-h-[34px] rounded-md border px-3 text-xs font-semibold transition-colors ${
                  active
                    ? 'border-border-active bg-surface-2 text-text-primary'
                    : 'border-border-base bg-surface-1 text-text-secondary hover:bg-surface-2 hover:text-text-primary'
                }`}
              >
                {item.label}
              </button>
            );
          })}
        </div>

        <div className="relative w-full sm:w-64">
          <Search
            size={14}
            className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-text-muted"
            aria-hidden="true"
          />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Lọc cặp hoặc lý do..."
            aria-label="Lọc cặp hoặc lý do"
            className="w-full pl-8 text-xs"
          />
        </div>
      </div>

      {/* Desktop Table */}
      <div className="hidden overflow-x-auto rounded-xl border border-border-base bg-surface-1 lg:block">
        <table className="w-full border-collapse text-left text-xs">
          <thead>
            <tr className="border-b border-border-base bg-surface-2 text-[11px] font-semibold text-text-muted">
              <th className="px-4 py-2.5">Cặp / Sàn</th>
              <th className="px-3 py-2.5">Môi trường</th>
              <th className="px-3 py-2.5">Trạng thái evaluate()</th>
              <th className="px-3 py-2.5">Chiến thuật chính (H4/D1)</th>
              <th className="px-3 py-2.5">Chất lượng Q (Quan sát)</th>
              <th className="px-3 py-2.5">Kết quả Checklist / Risk Gate</th>
              <th className="px-4 py-2.5 text-right">Chuẩn bị vào</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-subtle">
            {filtered.length === 0 ? (
              <tr>
                <td colSpan={7} className="px-4 py-8 text-center text-xs text-text-muted">
                  Không có cặp nào khớp bộ lọc hiện tại.
                </td>
              </tr>
            ) : (
              filtered.map((item) => {
                const primaryEval = item.evaluations[item.primaryStrategyId];
                const verLabel = strategyVersionLabel(primaryEval);
                const qSummary = extractSetupQuality(primaryEval?.features);
                const showQualityPill =
                  item.evalState !== 'no_signal' &&
                  item.evalState !== 'unavailable' &&
                  qSummary.q !== null;
                return (
                  <tr
                    key={item.pair.symbol}
                    onClick={() => onSelectPair(item.pair)}
                    className="cursor-pointer transition-colors hover:bg-surface-2/70"
                  >
                    <td className="px-4 py-3">
                      <div className="font-mono text-xs font-bold text-text-primary">
                        {item.pair.display}
                      </div>
                      <div className="mt-0.5 font-mono text-[11px] text-text-muted tabular-nums">
                        {item.pair.venue} · {formatPairPrice(item.price, item.pair.decimals)}
                      </div>
                    </td>
                    <td className="px-3 py-3">
                      <EnvironmentBadge
                        env={item.pair.envLabel === 'LIVE' ? 'live' : item.pair.env}
                        label={item.pair.envLabel}
                      />
                    </td>
                    <td className="px-3 py-3">
                      <EvalStateBadge state={item.evalState} label={item.signalLabel} />
                      {item.executionBadge && (
                        <div className="mt-1 inline-block rounded border border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] px-1.5 py-0.5 font-mono text-[10px] font-semibold text-[var(--env-demo-fg)]">
                          {item.executionBadge}
                        </div>
                      )}
                    </td>
                    <td className="px-3 py-3 font-mono text-[11px] text-text-secondary">
                      {item.primaryStrategyId} {verLabel}
                    </td>
                    <td className="px-3 py-3 whitespace-nowrap">
                      {showQualityPill && qSummary.q !== null ? (
                        <span
                          className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[11px] font-semibold tabular-nums ${qSummary.style.badgeClass}`}
                        >
                          {qSummary.q.toFixed(2)} · {qSummary.style.compactGradeLabel}
                        </span>
                      ) : (
                        <span className="font-mono text-xs text-text-muted">—</span>
                      )}
                    </td>
                    <td className="max-w-md px-3 py-3 text-xs leading-relaxed text-text-secondary">
                      {localizeUtcText(item.summaryText)}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <EvalStateBadge state={item.evalState} />
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      {/* Tablet & Mobile Card Grid */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 lg:hidden">
        {filtered.length === 0 ? (
          <div className="col-span-full rounded-xl border border-border-base bg-surface-1 p-6 text-center text-xs text-text-muted">
            Không có cặp nào khớp bộ lọc hiện tại.
          </div>
        ) : (
          filtered.map((item) => {
            const primaryEval = item.evaluations[item.primaryStrategyId];
            const verLabel = strategyVersionLabel(primaryEval);
            const qSummary = extractSetupQuality(primaryEval?.features);
            const showQualityPill =
              item.evalState !== 'no_signal' &&
              item.evalState !== 'unavailable' &&
              qSummary.q !== null;
            return (
              <button
                key={item.pair.symbol}
                type="button"
                onClick={() => onSelectPair(item.pair)}
                className="flex flex-col gap-2 rounded-xl border border-border-base bg-surface-1 p-4 text-left transition-colors hover:border-border-active hover:bg-surface-2/50"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-sm font-bold text-text-primary">
                    {item.pair.display}
                  </span>
                  <EnvironmentBadge
                    env={item.pair.envLabel === 'LIVE' ? 'live' : item.pair.env}
                    label={item.pair.envLabel}
                  />
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <EvalStateBadge state={item.evalState} label={item.signalLabel} />
                    {item.executionBadge && (
                      <span className="rounded border border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] px-1.5 py-0.5 font-mono text-[10px] font-semibold text-[var(--env-demo-fg)]">
                        {item.executionBadge}
                      </span>
                    )}
                  </div>
                  {showQualityPill && qSummary.q !== null ? (
                    <span
                      className={`inline-flex items-center rounded border px-2 py-0.5 font-mono text-[11px] font-semibold tabular-nums ${qSummary.style.badgeClass}`}
                    >
                      Q: {qSummary.q.toFixed(2)} · {qSummary.style.compactGradeLabel}
                    </span>
                  ) : (
                    <span className="font-mono text-[11px] text-text-muted">Q: —</span>
                  )}
                </div>
                <div className="font-mono text-[11px] text-text-muted">
                  {item.primaryStrategyId} {verLabel} · {formatPairPrice(item.price, item.pair.decimals)}
                </div>
                <p className="text-xs leading-relaxed text-text-secondary">
                  {localizeUtcText(item.summaryText)}
                </p>
              </button>
            );
          })
        )}
      </div>
    </div>
  );
}
