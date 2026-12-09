import {
  Brain,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Minus,
  Sparkles,
  SlidersHorizontal,
  XCircle,
} from 'lucide-react';
import { useState } from 'react';
import { EvalStateBadge } from '../chart/EvalStateBadge';
import {
  STRATEGIES,
  STRATEGY_ORDER,
  formatPairPrice,
} from '../../lib/brain-data';
import type {
  BrainTimeframe,
  PairBrainOverview,
  StrategyId,
} from '../../types/brain';

interface EmbeddedBotBrainProps {
  overview: PairBrainOverview;
  selectedStrategyId: StrategyId;
  timeframe: BrainTimeframe;
  countdown: {
    remainingText: string;
    lastClosedUtcIso: string;
  };
  onSelectStrategy: (id: StrategyId) => void;
  onNavigateBrainOverview: () => void;
}

export function EmbeddedBotBrain({
  overview,
  selectedStrategyId,
  timeframe,
  countdown,
  onSelectStrategy,
  onNavigateBrainOverview,
}: EmbeddedBotBrainProps) {
  const [expanded, setExpanded] = useState(true);
  const { pair } = overview;
  const evaluation = overview.evaluations[selectedStrategyId];
  const meta = STRATEGIES[selectedStrategyId];

  const isStep1Ok = evaluation.state !== 'invalid';
  const isStep2Ok = evaluation.state !== 'unavailable' && evaluation.state !== 'invalid';
  const isStep3Ready = evaluation.state === 'ready';
  const isStep4Ok = evaluation.state === 'ready' || evaluation.state === 'no_signal';

  return (
    <section
      aria-label={`Bot Brain cho ${pair.display}`}
      className="rounded-xl border border-border-base bg-surface-1 p-4"
    >
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <Brain size={17} className="shrink-0 text-text-secondary" aria-hidden="true" />
          <h2 className="font-display text-sm font-bold text-text-primary">
            Bot Brain · {pair.display}
          </h2>
          <span className="rounded border border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] px-2 py-0.5 font-mono text-[11px] font-semibold text-[var(--env-demo-fg)]">
            {meta.id} {meta.version}
          </span>
          <EvalStateBadge
            state={evaluation.state}
            label={`state: ${evaluation.state}`}
          />
          {overview.isIllustrative && (
            <span className="rounded border border-warn-border bg-warn-bg px-1.5 py-0.5 font-mono text-[10px] font-bold text-[var(--warn-text)]">
              DỮ LIỆU MINH HỌA
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 font-mono text-xs text-text-secondary tabular-nums">
            <Clock size={13} className="text-text-muted" aria-hidden="true" />
            <span>
              Đóng nến {timeframe} kế: <strong className="text-text-primary">{countdown.remainingText}</strong>
            </span>
          </span>
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            aria-expanded={expanded}
            className="inline-flex min-h-[32px] items-center gap-1 rounded-md border border-border-base bg-surface-2 px-2.5 text-xs font-semibold text-text-primary hover:bg-surface-3"
          >
            {expanded ? (
              <>
                <ChevronUp size={14} aria-hidden="true" />
                <span>Thu gọn</span>
              </>
            ) : (
              <>
                <ChevronDown size={14} aria-hidden="true" />
                <span>Mở rộng</span>
              </>
            )}
          </button>
        </div>
      </div>

      {expanded && (
        <div className="mt-3.5 flex flex-col gap-3.5">
          {/* 5-step pipeline */}
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-5">
            <div
              className={`rounded-lg border p-2.5 ${
                isStep1Ok
                  ? 'border-bull-border bg-bull-bg/45'
                  : 'border-bear-border bg-bear-bg/45'
              }`}
            >
              <div className="flex items-center justify-between gap-2 text-xs font-semibold text-text-primary">
                <span>1. Nến đóng</span>
                <span className="font-mono text-[11px]">{timeframe} UTC</span>
              </div>
              <div className="mt-1 font-mono text-[11px] text-text-muted">
                As-of {countdown.lastClosedUtcIso}
              </div>
            </div>

            <div
              className={`rounded-lg border p-2.5 ${
                isStep2Ok
                  ? 'border-bull-border bg-bull-bg/45'
                  : 'border-bear-border bg-bear-bg/45'
              }`}
            >
              <div className="flex items-center justify-between gap-2 text-xs font-semibold text-text-primary">
                <span>2. evaluate()</span>
                <span className="font-mono text-[11px]">Pure fn</span>
              </div>
              <div className="mt-1 text-[11px] text-text-muted">
                4 chiến thuật độc lập
              </div>
            </div>

            <div
              className={`rounded-lg border p-2.5 ${
                isStep3Ready
                  ? 'border-bull-border bg-bull-bg/45'
                  : evaluation.state === 'no_signal'
                    ? 'border-border-base bg-surface-2'
                    : 'border-bear-border bg-bear-bg/45'
              }`}
            >
              <div className="flex items-center justify-between gap-2 text-xs font-semibold text-text-primary">
                <span>3. Checklist</span>
                <span className="font-mono text-[11px]">
                  {evaluation.checklist.length} khối
                </span>
              </div>
              <div className="mt-1 font-mono text-[11px] text-text-muted">
                {evaluation.state}
              </div>
            </div>

            <div
              className={`rounded-lg border p-2.5 ${
                isStep4Ok
                  ? 'border-bull-border bg-bull-bg/45'
                  : 'border-warn-border bg-warn-bg/45'
              }`}
            >
              <div className="flex items-center justify-between gap-2 text-xs font-semibold text-text-primary">
                <span>4. Risk Gate</span>
                <span className="font-mono text-[11px] tabular-nums">
                  {overview.riskUsedPct !== null
                    ? `${overview.riskUsedPct.toFixed(1)}% / ${overview.riskCapPct.toFixed(1)}%`
                    : `— / ${overview.riskCapPct.toFixed(1)}%`}
                </span>
              </div>
              <div className="mt-1 text-[11px] text-text-muted">
                {overview.orderRiskPct}%/lệnh · trần {overview.riskCapPct}%
              </div>
            </div>

            <div
              className={`rounded-lg border p-2.5 ${
                isStep3Ready
                  ? 'border-bull-border bg-bull-bg/45'
                  : 'border-border-base bg-surface-2'
              }`}
            >
              <div className="flex items-center justify-between gap-2 text-xs font-semibold text-text-primary">
                <span>5. {pair.envLabel}</span>
                <span className="font-mono text-[11px]">
                  {pair.env === 'shadow'
                    ? 'Chỉ Trace'
                    : overview.pendingOrderId
                      ? `#${overview.pendingOrderId}`
                      : 'Chờ tín hiệu'}
                </span>
              </div>
              <div className="mt-1 font-mono text-[11px] text-text-muted">
                {evaluation.size !== null
                  ? `${evaluation.size} ${evaluation.sizeUnit}`
                  : 'Không mở lệnh'}
              </div>
            </div>
          </div>

          {/* 4-strategy selector tabs */}
          <div className="flex flex-wrap items-center gap-2" role="tablist" aria-label="Chọn chiến thuật đánh giá">
            {STRATEGY_ORDER.map((id) => {
              const sMeta = STRATEGIES[id];
              const sEval = overview.evaluations[id];
              const active = id === selectedStrategyId;
              return (
                <button
                  key={id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => onSelectStrategy(id)}
                  className={`inline-flex min-h-[34px] items-center gap-2 rounded-lg border px-3 py-1.5 text-xs font-semibold transition-colors ${
                    active
                      ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-text-primary'
                      : 'border-border-base bg-surface-2 text-text-secondary hover:bg-surface-3 hover:text-text-primary'
                  }`}
                >
                  <span>
                    {sMeta.name} ({sEval.timeframe})
                  </span>
                  <EvalStateBadge state={sEval.state} label={sEval.state} />
                </button>
              );
            })}
          </div>

          {/* Strategy summary + link to 21-pair Brain overview */}
          <div
            className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border px-3.5 py-2.5 text-xs ${
              evaluation.state === 'ready'
                ? 'border-bull-border bg-bull-bg/60 text-bull'
                : evaluation.state === 'unavailable' || evaluation.state === 'invalid'
                  ? 'border-bear-border bg-bear-bg/60 text-[var(--bear-text)]'
                  : 'border-border-base bg-surface-2 text-text-secondary'
            }`}
          >
            <div className="flex min-w-0 items-center gap-2 font-mono">
              {evaluation.state === 'ready' ? (
                <CheckCircle2 size={15} className="shrink-0" aria-hidden="true" />
              ) : evaluation.state === 'unavailable' || evaluation.state === 'invalid' ? (
                <XCircle size={15} className="shrink-0" aria-hidden="true" />
              ) : (
                <Minus size={15} className="shrink-0" aria-hidden="true" />
              )}
              <span className="truncate sm:whitespace-normal">
                {evaluation.state === 'ready' ? (
                  <>
                    <strong>
                      {meta.name} ({meta.configHash}):
                    </strong>{' '}
                    Entry {formatPairPrice(evaluation.entry, pair.decimals)} · SL{' '}
                    {formatPairPrice(evaluation.stop, pair.decimals)} · TP{' '}
                    {evaluation.target !== null
                      ? formatPairPrice(evaluation.target, pair.decimals)
                      : 'null (Thoát kênh 10 nến)'}{' '}
                    · Size {evaluation.size} {evaluation.sizeUnit}
                  </>
                ) : (
                  <>
                    <strong>
                      {meta.name} ({meta.configHash}):
                    </strong>{' '}
                    {evaluation.summary}
                  </>
                )}
              </span>
            </div>

            <button
              type="button"
              onClick={onNavigateBrainOverview}
              className="inline-flex min-h-[32px] shrink-0 items-center rounded-md border border-border-base bg-surface-1 px-3 text-xs font-semibold text-text-primary hover:bg-surface-3"
            >
              Tổng quan 21 cặp
            </button>
          </div>

          {/* Checklist + evaluation_trace + LLM/ML placeholders */}
          <div className="grid grid-cols-1 gap-3.5 xl:grid-cols-12">
            {/* Checklist table */}
            <div className="overflow-x-auto rounded-lg border border-border-base bg-surface-2/40 xl:col-span-7">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-border-base bg-surface-2 text-[11px] font-semibold text-text-muted">
                    <th className="px-3 py-2">Block ID (id)</th>
                    <th className="px-3 py-2">Observed vs Expected</th>
                    <th className="px-3 py-2">Reason &amp; as_of</th>
                    <th className="px-3 py-2 text-right">passed</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-subtle">
                  {evaluation.checklist.map((block) => (
                    <tr key={block.id} className="align-top">
                      <td className="px-3 py-2.5 font-mono text-[11px] font-semibold text-text-primary">
                        {block.id}
                      </td>
                      <td className="px-3 py-2.5">
                        <div className="font-mono text-[11px] font-semibold text-text-primary">
                          {block.observed}
                        </div>
                        <div className="mt-0.5 text-[11px] text-text-muted">
                          Kỳ vọng: {block.expected}
                        </div>
                      </td>
                      <td className="px-3 py-2.5">
                        <div className="text-[11px] text-text-secondary">{block.reason}</div>
                        <div className="mt-0.5 font-mono text-[10px] text-text-muted">
                          {block.as_of}
                        </div>
                      </td>
                      <td className="px-3 py-2.5 text-right">
                        {block.passed === true ? (
                          <span className="inline-flex items-center gap-1 rounded border border-bull-border bg-bull-bg px-1.5 py-0.5 font-mono text-[11px] font-semibold text-bull">
                            ✓ true
                          </span>
                        ) : block.passed === false ? (
                          <span className="inline-flex items-center gap-1 rounded border border-bear-border bg-bear-bg px-1.5 py-0.5 font-mono text-[11px] font-semibold text-[var(--bear-text)]">
                            ✕ false
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1 rounded border border-border-base bg-surface-2 px-1.5 py-0.5 font-mono text-[11px] text-text-muted">
                            — null
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* Right column: evaluation_trace + LLM/ML placeholders */}
            <div className="flex flex-col gap-3 xl:col-span-5">
              <div className="overflow-x-auto rounded-lg border border-border-base bg-surface-2/40">
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-border-base bg-surface-2 text-[11px] font-semibold text-text-muted">
                      <th className="px-3 py-2">evaluation_trace</th>
                      <th className="px-3 py-2">Strategy / Hash</th>
                      <th className="px-3 py-2">Trạng thái &amp; Lý do</th>
                      <th className="px-3 py-2 text-right">order_id</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border-subtle">
                    {evaluation.traces.length === 0 ? (
                      <tr>
                        <td
                          colSpan={4}
                          className="px-3 py-4 text-center text-[11px] text-text-muted"
                        >
                          Chưa có bản ghi evaluation_trace cho {pair.display}.
                        </td>
                      </tr>
                    ) : (
                      evaluation.traces.map((tr) => (
                        <tr key={tr.evaluation_id} className="align-top">
                          <td className="px-3 py-2 font-mono text-[11px]">
                            <div className="font-semibold text-text-primary">
                              {tr.evaluation_id}
                            </div>
                            <div className="text-[10px] text-text-muted">{tr.as_of}</div>
                          </td>
                          <td className="px-3 py-2 font-mono text-[11px]">
                            <div className="text-text-primary">
                              {tr.strategy} {tr.strategy_version}
                            </div>
                            <div className="text-[10px] text-text-muted">
                              {tr.config_hash}
                            </div>
                          </td>
                          <td className="px-3 py-2">
                            <EvalStateBadge state={tr.state} label={tr.state} />
                            <div className="mt-1 font-mono text-[10px] text-text-muted">
                              {tr.blocked_reason ?? '—'}
                            </div>
                          </td>
                          <td className="px-3 py-2 text-right font-mono text-[11px] font-semibold text-text-primary tabular-nums">
                            {tr.order_id !== null ? `#${tr.order_id}` : 'null'}
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>

              {/* Brain Sensors & Physical Guard Nấc 1 */}
              {((evaluation.features && Object.keys(evaluation.features).length > 0) ||
                (evaluation.wouldBlock && evaluation.wouldBlock.length > 0)) && (
                <div className="flex flex-wrap items-center gap-1.5 rounded-lg border border-border-base bg-surface-2/50 p-2.5 text-[11px] font-mono">
                  {evaluation.features?.atr_regime && (
                    <span className="rounded border border-border-base bg-surface-1 px-2 py-0.5 text-text-secondary">
                      Regime: <strong className="text-text-primary">{String(evaluation.features.atr_regime)}</strong>
                    </span>
                  )}
                  {typeof evaluation.features?.er_h4 === 'number' && (
                    <span className="rounded border border-border-base bg-surface-1 px-2 py-0.5 text-text-secondary">
                      ER(20): <strong className="text-text-primary">{evaluation.features.er_h4.toFixed(2)}</strong>
                    </span>
                  )}
                  {typeof evaluation.features?.cost_to_risk === 'number' && (
                    <span className="rounded border border-border-base bg-surface-1 px-2 py-0.5 text-text-secondary">
                      Cost/R: <strong className="text-text-primary">{(evaluation.features.cost_to_risk * 100).toFixed(1)}%</strong>
                    </span>
                  )}
                  {evaluation.features?.utc_session && (
                    <span className="rounded border border-border-base bg-surface-1 px-2 py-0.5 text-text-secondary">
                      Session: <strong className="text-text-primary">{String(evaluation.features.utc_session)}</strong>
                    </span>
                  )}
                  {typeof evaluation.features?.macro_safe === 'number' && (
                    <span
                      className={`rounded border px-2 py-0.5 font-semibold ${
                        evaluation.features.macro_safe === 1
                          ? 'border-bull-border bg-bull-bg text-bull'
                          : 'border-bear-border bg-bear-bg text-[var(--bear-text)]'
                      }`}
                    >
                      Macro ±4h: {evaluation.features.macro_safe === 1 ? 'SAFE' : 'BLOCK'}
                    </span>
                  )}
                  {typeof evaluation.features?.currency_strength === 'number' && (
                    <span className="rounded border border-border-base bg-surface-1 px-2 py-0.5 text-text-secondary">
                      CCY Δ: <strong className="text-text-primary">{evaluation.features.currency_strength.toFixed(4)}</strong>
                    </span>
                  )}
                  {(evaluation.wouldBlock ?? []).map((wb) => (
                    <span
                      key={wb}
                      className="rounded border border-warn-border bg-warn-bg px-2 py-0.5 font-semibold text-[var(--warn-text)]"
                    >
                      would_block: {wb}
                    </span>
                  ))}
                </div>
              )}

              {/* LLM & ML "Sắp có" placeholders */}
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                <div className="rounded-lg border border-dashed border-border-base bg-surface-2/40 p-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-text-primary">
                      <Sparkles size={13} className="shrink-0 text-text-muted" aria-hidden="true" />
                      <span>Giải thích quyết định (LLM)</span>
                    </div>
                    <span className="shrink-0 rounded border border-border-base bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-text-muted">
                      Sắp có
                    </span>
                  </div>
                  <p className="mt-1.5 text-[11px] leading-relaxed text-text-muted">
                    Chỉ đọc evaluation_trace đã lưu, không quyền đặt/sửa/hủy lệnh hoặc thay risk.
                  </p>
                </div>

                <div className="rounded-lg border border-dashed border-border-base bg-surface-2/40 p-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-text-primary">
                      <SlidersHorizontal size={13} className="shrink-0 text-text-muted" aria-hidden="true" />
                      <span>Filter tín hiệu (ML)</span>
                    </div>
                    <span className="shrink-0 rounded border border-border-base bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-text-muted">
                      Sắp có
                    </span>
                  </div>
                  <p className="mt-1.5 text-[11px] leading-relaxed text-text-muted">
                    Slot feature as-of (ATR, funding, bandwidth, phiên UTC, tương quan BTC), chưa huấn luyện.
                  </p>
                </div>
              </div>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
