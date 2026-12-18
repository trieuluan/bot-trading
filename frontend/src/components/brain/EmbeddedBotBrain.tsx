import {
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  HelpCircle,
  History,
  Minus,
  RotateCcw,
  SlidersHorizontal,
  Sparkles,
  X,
  XCircle,
} from 'lucide-react';
import { useState } from 'react';
import { IconOrbit } from '../sen/IconOrbit';
import { StretchyTabs } from '../sen/StretchyTabs';
import { ShimmerText } from '../sen/ThinkingStatus';
import { useTimezone } from '../../lib/timezone-context';
import { EvalStateBadge } from '../chart/EvalStateBadge';
import { InfoTooltip } from './InfoTooltip';
import { SetupQualityChip } from './SetupQualityChip';
import {
  STRATEGIES,
  STRATEGY_ORDER,
  formatPairPrice,
  strategyVersionLabel,
} from '../../lib/brain-data';
import {
  buildPipelineStepsVi,
  buildSensorChipsVi,
  formatBlockedReasonVi,
  formatChecklistBlockVi,
  formatEvalStateVi,
  formatOrderSizeVi,
  formatShortOrderId,
  resolveBrainPositionBadge,
  stepToneClasses,
  strategyTooltip,
} from '../../lib/brain-explain';
import type {
  ChartTimeframe,
  EvaluationTraceItem,
  PairBrainOverview,
  StrategyEvaluation,
  StrategyId,
} from '../../types/brain';

interface EmbeddedBotBrainProps {
  overview: PairBrainOverview;
  selectedStrategyId: StrategyId;
  timeframe: ChartTimeframe;
  countdown: {
    remainingText: string;
    lastClosedUtcIso: string;
  };
  evaluationOverride?: StrategyEvaluation | null;
  inspectionNotice?: {
    label: string;
    isClosed?: boolean;
    loading?: boolean;
  } | null;
  activeTraceId?: string | null;
  onSelectStrategy: (id: StrategyId) => void;
  onSelectTrace?: (trace: EvaluationTraceItem) => void;
  onResetInspection?: () => void;
  onNavigateBrainOverview: () => void;
}

const LEGEND_ITEMS = [
  {
    tone: 'ok' as const,
    title: 'Xanh lá · Đạt / Đang chạy',
    desc: 'Bước đã kiểm tra hợp lệ, hoặc vị thế đang mở thật (Trail H4 / đã chốt 50%).',
  },
  {
    tone: 'warn' as const,
    title: 'Vàng cam · Lưu ý quan sát',
    desc: 'Điều kiện chưa đẹp (ví dụ spread > 8%), ghi nhận để thống kê, chưa khóa lệnh cứng.',
  },
  {
    tone: 'info' as const,
    title: 'Xanh dương · Đang canh M15/H1',
    desc: 'Tín hiệu đã duyệt, bot đang chờ điểm vào trên khung nhỏ theo kế hoạch.',
  },
  {
    tone: 'err' as const,
    title: 'Đỏ · Chặn lệnh / Lỗi',
    desc: 'Chốt chặn dừng ngay tại bước này (vướng cản < 1.2R, thiếu nến hoặc trần rủi ro).',
  },
  {
    tone: 'idle' as const,
    title: 'Xám · Chưa kích hoạt',
    desc: 'Chưa có tín hiệu READY hoặc đã dừng ở bước trước đó.',
  },
];

export function EmbeddedBotBrain({
  overview,
  selectedStrategyId,
  timeframe,
  countdown,
  evaluationOverride = null,
  inspectionNotice = null,
  activeTraceId = null,
  onSelectStrategy,
  onSelectTrace,
  onResetInspection,
  onNavigateBrainOverview,
}: EmbeddedBotBrainProps) {
  const { formatDateTime: fmtDateTime } = useTimezone();
  const [expanded, setExpanded] = useState(true);
  const [legendOpen, setLegendOpen] = useState(false);
  const { pair } = overview;
  const evaluation = evaluationOverride ?? overview.evaluations[selectedStrategyId];
  const meta = STRATEGIES[selectedStrategyId];
  const positionBadge = resolveBrainPositionBadge(evaluation, inspectionNotice?.isClosed);
  const hasActivePosition =
    evaluation.execution?.position_status === 'open' ||
    evaluation.execution?.position_status === 'staging';

  const localizedLastClosed = fmtDateTime(countdown.lastClosedUtcIso, {
    fallback: countdown.lastClosedUtcIso,
  });
  const localizedTraceAsOf = fmtDateTime(
    evaluation.traces[0]?.as_of_ts ?? evaluation.traces[0]?.as_of ?? countdown.lastClosedUtcIso,
    { fallback: localizedLastClosed },
  );
  const pipelineSteps = buildPipelineStepsVi(overview, evaluation, localizedLastClosed).map(
    (step) =>
      step.id === 'step-1' && evaluation.state !== 'unavailable'
        ? {
            ...step,
            sub: `As-of ${localizedTraceAsOf}`,
          }
        : step,
  );
  const sensorChips = buildSensorChipsVi(pair.display, evaluation);
  const translatedBlocked = formatBlockedReasonVi(evaluation.blockedReason);
  const isDraftSize = !hasActivePosition;

  return (
    <section
      aria-label={`Bot Brain cho ${pair.display}`}
      className="rounded-xl border border-border-base bg-surface-1 p-4"
    >
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <IconOrbit active={Boolean(inspectionNotice?.loading)} compact />
          <h2 className="font-display text-sm font-bold text-text-primary">
            Bot Brain · {pair.display}
          </h2>
          <span className="rounded border border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] px-2 py-0.5 font-mono text-xs font-semibold text-[var(--env-demo-fg)]">
            {meta.name}
          </span>
          {positionBadge ? <span className="rounded border border-info-border bg-info-bg px-2 py-0.5 font-mono text-xs font-semibold text-[var(--info-text)]">▣ {positionBadge.label}</span> : <InfoTooltip
            spec={{
              title: `Trạng thái hiện tại: ${formatEvalStateVi(evaluation.state)}`,
              description:
                evaluation.state === 'blocked'
                  ? `Tín hiệu đã xuất hiện nhưng bị chặn vì: ${translatedBlocked}.`
                  : evaluation.state === 'ready'
                    ? 'Chiến thuật đủ mọi điều kiện và đã vượt qua các lớp kiểm tra an toàn.'
                    : evaluation.state === 'unavailable'
                      ? 'Chưa đủ số nến tối thiểu để tính chỉ báo an toàn.'
                      : 'Ở cây nến đóng gần nhất, chiến thuật chưa kích hoạt điều kiện vào lệnh.',
              rawCode: `state=${evaluation.state} · ${meta.id} ${strategyVersionLabel(evaluation)}`,
            }}
          >
            <EvalStateBadge state={evaluation.state} label={formatEvalStateVi(evaluation.state)} />
          </InfoTooltip>}
          {positionBadge && <span className="text-xs text-text-secondary">{positionBadge.subtitle}</span>}
          {inspectionNotice && (
            <span
              className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-xs font-semibold ${
                inspectionNotice.isClosed
                  ? 'border-border-active bg-surface-2 text-text-primary'
                  : 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
              }`}
            >
              <History size={12} aria-hidden="true" />
              <span>
                {inspectionNotice.loading ? (
                  <ShimmerText active>Đang tải bản ghi…</ShimmerText>
                ) : (
                  inspectionNotice.label
                )}
              </span>
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {inspectionNotice && onResetInspection && (
            <button
              type="button"
              onClick={onResetInspection}
              className="inline-flex min-h-[32px] items-center gap-1 rounded-md border border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] px-2.5 text-xs font-semibold text-[var(--env-demo-fg)] transition-colors hover:opacity-90"
            >
              <RotateCcw size={12} aria-hidden="true" />
              <span>Về nến mới nhất</span>
            </button>
          )}
          <span className="inline-flex items-center gap-1.5 font-mono text-xs text-text-secondary tabular-nums">
            <Clock size={13} className="text-text-muted" aria-hidden="true" />
            <span>
              Đóng nến {timeframe} kế:{' '}
              <strong className="text-text-primary">{countdown.remainingText}</strong>
            </span>
          </span>
          <button
            type="button"
            onClick={() => setLegendOpen((v) => !v)}
            aria-expanded={legendOpen}
            className={`inline-flex min-h-[32px] items-center gap-1.5 rounded-md border px-2.5 text-xs font-semibold transition-colors ${
              legendOpen
                ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-text-primary'
                : 'border-border-base bg-surface-2 text-text-secondary hover:bg-surface-3 hover:text-text-primary'
            }`}
          >
            <HelpCircle size={14} aria-hidden="true" />
            <span>Chú giải màu &amp; thuật ngữ</span>
          </button>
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

      {/* Collapsible 5-Color Quick Legend */}
      {legendOpen && (
        <div className="mt-3 rounded-lg border border-border-base bg-surface-2/60 p-3">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-semibold text-text-primary">
              Quy ước 5 màu từ Bước 1 đến Bước 6
            </span>
            <span className="text-text-muted">
              Đọc từ trái sang phải · Rê hoặc chạm vào từng ô bên dưới để xem chi tiết
            </span>
          </div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-5">
            {LEGEND_ITEMS.map((item) => (
              <div
                key={item.title}
                className={`rounded-lg border p-2.5 ${stepToneClasses(item.tone)}`}
              >
                <div className="text-xs font-semibold text-text-primary">{item.title}</div>
                <p className="mt-1 text-xs leading-relaxed text-text-secondary">{item.desc}</p>
              </div>
            ))}
          </div>
        </div>
      )}

      {expanded && (
        <div className="mt-3.5 flex flex-col gap-3.5">
          {(positionBadge?.caption || inspectionNotice?.isClosed) && <div className="flex flex-wrap justify-between gap-2 rounded border border-info-border bg-info-bg px-3 py-2 text-xs font-semibold text-[var(--info-text)]"><span>{inspectionNotice?.isClosed ? 'Các bước 1–6 là của lệnh đã đóng' : positionBadge?.caption}</span>{!inspectionNotice?.isClosed && <span>{evaluation.execution?.position_side?.toUpperCase()}{evaluation.execution?.fill_entry != null ? ` · Entry ${formatPairPrice(evaluation.execution.fill_entry, pair.decimals)}` : ''}{evaluation.execution?.current_stop != null ? ` · SL ${formatPairPrice(evaluation.execution.current_stop, pair.decimals)}` : ''}</span>}</div>}
          {/* 6-step dynamic execution pipeline with tooltips */}
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
            {pipelineSteps.map((step) => (
              <InfoTooltip key={step.id} spec={step.tooltip} className="h-full min-w-0">
                <div
                  tabIndex={0}
                  className={`h-full min-w-0 overflow-hidden cursor-help rounded-lg border p-2.5 transition-colors hover:border-border-active focus:outline-none ${stepToneClasses(step.tone)}`}
                >
                  <div className="flex min-w-0 items-center justify-between gap-2 text-xs font-semibold text-text-primary">
                    <span className="shrink-0">{step.title}</span>
                    <span className="min-w-0 truncate font-mono text-xs" title={step.badge}>
                      {step.badge}
                    </span>
                  </div>
                  <div className="mt-1 truncate font-mono text-xs text-text-muted" title={step.sub}>
                    {step.sub}
                  </div>
                </div>
              </InfoTooltip>
            ))}
          </div>

          {/* 4-strategy selector tabs */}
          <StretchyTabs
            ariaLabel="Chọn chiến thuật đánh giá"
            tabClassName="!max-w-none"
            value={selectedStrategyId}
            onChange={onSelectStrategy}
            items={STRATEGY_ORDER.map((id) => {
              const sMeta = STRATEGIES[id];
              const sEval =
                id === selectedStrategyId && evaluationOverride
                  ? evaluationOverride
                  : overview.evaluations[id];
              const badge = resolveBrainPositionBadge(sEval, id === selectedStrategyId && Boolean(inspectionNotice?.isClosed));
              return {
                id,
                label: (
                  <span className="inline-flex items-center gap-2 whitespace-nowrap">
                    <span>
                      {sMeta.name} ({sEval.timeframe})
                    </span>
                    {badge ? <span className="rounded border border-info-border bg-info-bg px-1.5 py-0.5 font-mono text-[11px] text-[var(--info-text)]">{badge.label}</span> : <EvalStateBadge state={sEval.state} label={sEval.state === 'blocked' && sEval.blockedReason ? `Bị chặn · ${formatBlockedReasonVi(sEval.blockedReason)}` : formatEvalStateVi(sEval.state)} />}
                  </span>
                ),
              };
            })}
          />

          {/* Strategy summary + link to 21-pair Brain overview */}
          <div
            className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border px-3.5 py-2.5 text-xs ${
              evaluation.state === 'ready'
                ? 'border-bull-border bg-bull-bg/60 text-bull'
                : evaluation.state === 'unavailable' || evaluation.state === 'invalid'
                  ? 'border-bear-border bg-bear-bg/60 text-[var(--bear-text)]'
                  : evaluation.state === 'blocked'
                    ? 'border-warn-border bg-warn-bg/45 text-[var(--warn-text)]'
                    : 'border-border-base bg-surface-2 text-text-secondary'
            }`}
          >
            <div className="flex min-w-0 items-center gap-2">
              {evaluation.state === 'ready' ? (
                <CheckCircle2 size={15} className="shrink-0" aria-hidden="true" />
              ) : evaluation.state === 'unavailable' || evaluation.state === 'invalid' ? (
                <XCircle size={15} className="shrink-0" aria-hidden="true" />
              ) : (
                <Minus size={15} className="shrink-0" aria-hidden="true" />
              )}
              <span className="min-w-0 break-words font-mono">
                {evaluation.state === 'ready' ? (
                  <>
                    <strong>
                      {meta.name} ({evaluation.timeframe}):
                    </strong>{' '}
                    Entry {formatPairPrice(evaluation.entry, pair.decimals)} · SL{' '}
                    {formatPairPrice(evaluation.stop, pair.decimals)} · TP{' '}
                    {evaluation.target !== null
                      ? formatPairPrice(evaluation.target, pair.decimals)
                      : evaluation.strategyId === 'donchian_ts_momentum' ? 'null (Thoát kênh 10 nến)' : 'Chưa có TP'}{' '}
                    · {formatOrderSizeVi(evaluation.size, evaluation.sizeUnit, isDraftSize)}
                  </>
                ) : evaluation.state === 'blocked' ? (
                  <>
                    <strong>
                      {meta.name} ({evaluation.timeframe}):
                    </strong>{' '}
                    Bị chặn · {translatedBlocked}
                  </>
                ) : (
                  <>
                    <strong>
                      {meta.name} ({evaluation.timeframe}):
                    </strong>{' '}
                    {evaluation.summary}
                  </>
                )}
              </span>
            </div>

            <InfoTooltip spec={strategyTooltip(selectedStrategyId, evaluation.timeframe)}>
              <button type="button" className="min-h-[44px] rounded-md border border-border-base bg-surface-1 px-3 font-semibold text-text-primary">ⓘ Thông số chiến thuật</button>
            </InfoTooltip>
            <button
              type="button"
              onClick={onNavigateBrainOverview}
              className="inline-flex min-h-[32px] shrink-0 items-center rounded-md border border-border-base bg-surface-1 px-3 text-xs font-semibold text-text-primary hover:bg-surface-3"
            >
              Tổng quan 21 cặp
            </button>
          </div>

          {/* Checklist + evaluation_trace + Sensors + LLM/ML placeholders */}
          <div className="grid grid-cols-1 gap-3.5 xl:grid-cols-12">
            {/* Checklist table with rounded numeric chips */}
            <div className="overflow-x-auto rounded-lg border border-border-base bg-surface-2/40 xl:col-span-7">
              <table className="w-full border-collapse text-left text-xs">
                <thead className="hidden sm:table-header-group">
                  <tr className="border-b border-border-base bg-surface-2 text-xs font-semibold text-text-muted">
                    <th className="px-3 py-2">Điều kiện kiểm tra</th>
                    <th className="px-3 py-2">Số liệu thực tế vs Kỳ vọng</th>
                    <th className="px-3 py-2">Kết luận &amp; Giờ nến</th>
                    <th className="px-3 py-2 text-right">Kết quả</th>
                  </tr>
                </thead>
                <tbody className="block space-y-2 p-2 sm:table-row-group sm:space-y-0 sm:divide-y sm:divide-border-subtle sm:p-0">
                  {evaluation.checklist.length === 0 ? (
                    <tr>
                      <td colSpan={4} className="px-3 py-4 text-center text-xs text-text-muted">
                        Chưa có dữ liệu kiểm tra ({formatEvalStateVi(evaluation.state)}).
                      </td>
                    </tr>
                  ) : (
                    evaluation.checklist.map((block) => {
                      const fmt = formatChecklistBlockVi(block, pair.decimals, hasActivePosition);
                      return (
                        <tr
                          key={block.id}
                          className="flex min-w-0 flex-wrap items-start rounded-lg border border-border-base bg-surface-2 p-2.5 transition-colors sm:table-row sm:rounded-none sm:border-0 sm:bg-transparent sm:p-0 sm:align-top sm:hover:bg-surface-2/60"
                        >
                          <td className="min-w-0 flex-1 break-words sm:px-3 sm:py-2.5">
                            <InfoTooltip spec={fmt.tooltip}>
                              <div className="cursor-help font-semibold text-text-primary">
                                {fmt.title}
                              </div>
                              <div className="mt-0.5 font-mono text-xs text-text-muted">
                                {fmt.rawId}
                              </div>
                            </InfoTooltip>
                          </td>
                          <td className="order-3 mt-2 w-full min-w-0 break-words sm:order-none sm:mt-0 sm:w-auto sm:px-3 sm:py-2.5">
                            <div className="flex flex-wrap gap-1.5">
                              {fmt.chips.map((chip) => (
                                <span
                                  key={chip}
                                  className="inline-block rounded border border-border-base bg-surface-1 px-2 py-0.5 font-mono text-xs text-text-primary tabular-nums"
                                >
                                  {chip}
                                </span>
                              ))}
                            </div>
                            <div className="mt-1 text-xs text-text-muted">{fmt.expectedText}</div>
                          </td>
                          <td className="order-4 mt-1 w-full min-w-0 break-words sm:order-none sm:mt-0 sm:w-auto sm:px-3 sm:py-2.5">
                            <div className="text-xs text-text-secondary">{fmt.reasonText}</div>
                            <div className="mt-0.5 font-mono text-xs text-text-muted">
                              {fmtDateTime(block.as_of, { fallback: block.as_of })}
                            </div>
                          </td>
                          <td className="order-2 ml-2 sm:order-none sm:ml-0 sm:whitespace-nowrap sm:px-3 sm:py-2.5 sm:text-right">
                            {fmt.notApplicable ? (
                              <span className="inline-flex items-center gap-1 rounded border border-border-base bg-surface-2 px-2 py-0.5 font-mono text-xs text-text-muted">
                                <Minus size={12} aria-hidden="true" />
                                <span>Không áp dụng</span>
                              </span>
                            ) : block.passed === true ? (
                              <span className="inline-flex items-center gap-1 rounded border border-bull-border bg-bull-bg px-2 py-0.5 font-mono text-xs font-semibold text-bull">
                                <Check size={12} aria-hidden="true" />
                                <span>Đạt</span>
                              </span>
                            ) : block.passed === false ? (
                              <span className="inline-flex items-center gap-1 rounded border border-bear-border bg-bear-bg px-2 py-0.5 font-mono text-xs font-semibold text-[var(--bear-text)]">
                                <X size={12} aria-hidden="true" />
                                <span>Chưa đạt</span>
                              </span>
                            ) : (
                              <span className="inline-flex items-center gap-1 rounded border border-border-base bg-surface-2 px-2 py-0.5 font-mono text-xs text-text-muted">
                                <Minus size={12} aria-hidden="true" />
                                <span>Chờ</span>
                              </span>
                            )}
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>

            {/* Right column: evaluation_trace + Sensors + LLM/ML placeholders */}
            <div className="flex flex-col gap-3 xl:col-span-5">
              <div className="overflow-x-auto rounded-lg border border-border-base bg-surface-2/40">
                <div className="border-b border-border-base bg-surface-2 px-3 py-2 text-xs font-semibold text-text-muted sm:hidden">
                  Lịch sử chấm (Trace){onSelectTrace && <span className="ml-1 font-normal">· Bấm để soi nến</span>}
                </div>
                <table className="w-full border-collapse text-left text-xs">
                  <thead className="hidden sm:table-header-group">
                    <tr className="border-b border-border-base bg-surface-2 text-xs font-semibold text-text-muted">
                      <th className="px-3 py-2">
                        Lịch sử chấm (Trace)
                        {onSelectTrace && (
                          <span className="ml-1 font-normal text-text-muted">· Bấm để soi nến</span>
                        )}
                      </th>
                      <th className="px-3 py-2">Chiến thuật</th>
                      <th className="px-3 py-2">Trạng thái &amp; Lý do</th>
                      <th className="px-3 py-2 text-right">Mã lệnh</th>
                    </tr>
                  </thead>
                  <tbody className="block space-y-2 p-2 sm:table-row-group sm:space-y-0 sm:divide-y sm:divide-border-subtle sm:p-0">
                    {evaluation.traces.length === 0 ? (
                      <tr>
                        <td colSpan={4} className="px-3 py-4 text-center text-xs text-text-muted">
                          Chưa có bản ghi evaluation_trace cho {pair.display}.
                        </td>
                      </tr>
                    ) : (
                      evaluation.traces.map((tr) => {
                        const isTraceActive = Boolean(
                          activeTraceId &&
                          ((tr.trace_id && activeTraceId === tr.trace_id) ||
                            activeTraceId === tr.evaluation_id ||
                            activeTraceId.startsWith(tr.evaluation_id)),
                        );
                        const traceTimeLabel = fmtDateTime(tr.as_of_ts ?? tr.as_of, {
                          fallback: tr.as_of,
                        });
                        return (
                          <tr
                            key={tr.evaluation_id}
                            onClick={() => onSelectTrace?.(tr)}
                            onKeyDown={(e) => {
                              if (onSelectTrace && (e.key === 'Enter' || e.key === ' ')) {
                                e.preventDefault();
                                onSelectTrace(tr);
                              }
                            }}
                            tabIndex={onSelectTrace ? 0 : undefined}
                            title={
                              onSelectTrace
                                ? `Bấm để đưa nến ${traceTimeLabel} lên Chart và Bot Brain`
                                : undefined
                            }
                            className={`block min-w-0 rounded-lg border border-border-base bg-surface-2 p-2.5 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-border-active sm:table-row sm:rounded-none sm:border-0 sm:bg-transparent sm:p-0 sm:align-top transition-colors ${
                              onSelectTrace ? 'cursor-pointer hover:bg-surface-2/80' : ''
                            } ${isTraceActive ? 'bg-[var(--env-demo-bg)]/55' : ''}`}
                          >
                            <td className="block min-w-0 break-all font-mono text-xs sm:table-cell sm:px-3 sm:py-2">
                              <div className="flex items-center gap-1 font-semibold text-text-primary">
                                {isTraceActive && (
                                  <span aria-hidden="true" className="text-[var(--env-demo-fg)]">
                                    ▶
                                  </span>
                                )}
                                <span>{tr.evaluation_id}</span>
                              </div>
                              <div className="text-xs text-text-muted">{traceTimeLabel}</div>
                            </td>
                            <td className="block min-w-0 break-all font-mono text-xs sm:table-cell sm:px-3 sm:py-2">
                              <div className="text-text-primary">
                                {tr.strategy} {tr.strategy_version}
                              </div>
                              <div className="text-xs text-text-muted">{tr.config_hash}</div>
                            </td>
                            <td className="mt-2 block min-w-0 break-words sm:table-cell sm:mt-0 sm:px-3 sm:py-2">
                              <EvalStateBadge
                                state={tr.state}
                                label={formatEvalStateVi(tr.state)}
                              />
                              {tr.blocked_reason && (
                                <InfoTooltip
                                  spec={{
                                    title: 'Chi tiết lý do chặn',
                                    description: formatBlockedReasonVi(tr.blocked_reason),
                                    rawCode: tr.blocked_reason,
                                  }}
                                >
                                  <div className="mt-1 cursor-help text-xs text-text-secondary">
                                    {formatBlockedReasonVi(tr.blocked_reason)}
                                  </div>
                                </InfoTooltip>
                              )}
                            </td>
                            <td
                              className="mt-2 block min-w-0 break-all font-mono text-xs font-semibold text-text-primary tabular-nums sm:table-cell sm:mt-0 sm:max-w-[120px] sm:truncate sm:px-3 sm:py-2 sm:text-right"
                              title={tr.order_id !== null ? `#${tr.order_id}` : undefined}
                            >
                              <span className="font-normal text-text-muted sm:hidden">Mã lệnh: </span>
                              <span className="sm:hidden">{tr.order_id !== null ? `#${tr.order_id}` : 'null'}</span>
                              <span className="hidden sm:inline">{tr.order_id !== null ? formatShortOrderId(tr.order_id) : 'null'}</span>
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>

              {/* Brain Sensors & Physical Guard Nấc 1 + Baseline 2R comparison */}
              <div className="rounded-lg border border-border-base bg-surface-2/50 p-2.5">
                <div className="mb-1.5 flex items-center justify-between text-xs">
                  <span className="font-semibold text-text-primary">
                    Cảm biến thị trường lúc đóng nến
                  </span>
                  <span className="text-text-muted">Rê/chạm để xem ngưỡng</span>
                </div>
                <div className="flex flex-wrap items-center gap-1.5 font-mono text-xs">
                  <SetupQualityChip features={evaluation.features} />
                  {sensorChips.map((chip) => (
                    <InfoTooltip key={chip.id} spec={chip.tooltip}>
                      <button
                        type="button"
                        className={`cursor-help rounded border px-2 py-0.5 text-xs font-medium text-text-primary transition-colors hover:border-border-active ${stepToneClasses(chip.tone)}`}
                      >
                        {chip.label}
                      </button>
                    </InfoTooltip>
                  ))}
                </div>
              </div>

              {/* LLM & ML "Sắp có" placeholders */}
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                <div className="rounded-lg border border-dashed border-border-base bg-surface-2/40 p-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-text-primary">
                      <Sparkles size={13} className="shrink-0 text-text-muted" aria-hidden="true" />
                      <span>Giải thích quyết định (LLM)</span>
                    </div>
                    <span className="shrink-0 rounded border border-border-base bg-surface-2 px-1.5 py-0.5 font-mono text-xs font-semibold text-text-muted">
                      Sắp có
                    </span>
                  </div>
                  <p className="mt-1.5 text-xs leading-relaxed text-text-muted">
                    Chỉ đọc evaluation_trace đã lưu, không quyền đặt/sửa/hủy lệnh hoặc thay risk.
                  </p>
                </div>

                <div className="rounded-lg border border-dashed border-border-base bg-surface-2/40 p-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-text-primary">
                      <SlidersHorizontal
                        size={13}
                        className="shrink-0 text-text-muted"
                        aria-hidden="true"
                      />
                      <span>Filter tín hiệu (ML)</span>
                    </div>
                    <span className="shrink-0 rounded border border-border-base bg-surface-2 px-1.5 py-0.5 font-mono text-xs font-semibold text-text-muted">
                      Sắp có
                    </span>
                  </div>
                  <p className="mt-1.5 text-xs leading-relaxed text-text-muted">
                    Slot feature as-of (ATR, funding, bandwidth, phiên UTC, tương quan BTC), chưa
                    huấn luyện.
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
