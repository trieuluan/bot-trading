import {
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Clock,
  Copy,
  HelpCircle,
  History,
  Minus,
  RotateCcw,
  SlidersHorizontal,
  Sparkles,
  X,
  XCircle,
} from 'lucide-react';
import { useCallback, useMemo, useRef, useState } from 'react';
import { IconOrbit } from '../sen/IconOrbit';
import { ShimmerText } from '../sen/ThinkingStatus';
import { useTimezone } from '../../lib/timezone-context';
import { EvalStateBadge } from '../chart/EvalStateBadge';
import { InfoTooltip } from './InfoTooltip';
import { SetupQualityChip } from './SetupQualityChip';
import { STRATEGIES, STRATEGY_ORDER, strategyVersionLabel } from '../../lib/brain-data';
import {
  buildPipelineStepsVi,
  buildSensorChipsVi,
  formatBlockedReasonVi,
  formatChecklistBlockVi,
  formatEvalStateCompactVi,
  formatEvalStateVi,
  formatStrategyVerdictVi,
  formatTraceOrderCellVi,
  resolveBrainPositionBadge,
  sanitizeEvaluationForShadowPipeline,
  stepToneClasses,
  strategyTooltip,
  type ShadowTraceSummary,
  type StrategyVerdictView,
} from '../../lib/brain-explain';
import type {
  ChartTimeframe,
  EvaluationTraceItem,
  PairBrainOverview,
  StrategyEvaluation,
  StrategyId,
} from '../../types/brain';

export interface EmbeddedBotBrainProps {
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
    isShadow?: boolean;
    shadowSummary?: ShadowTraceSummary | null;
    loading?: boolean;
  } | null;
  activeTraceId?: string | null;
  shadowByTraceId?: Record<string, ShadowTraceSummary>;
  onSelectStrategy: (id: StrategyId) => void;
  onSelectTrace?: (trace: EvaluationTraceItem) => void;
  onResetInspection?: () => void;
  onNavigateBrainOverview: () => void;
}

const LEGEND_ITEMS = [
  {
    tone: 'ok' as const,
    dashed: false,
    title: 'Xanh lá · Đạt / Đang chạy',
    desc: 'Bước đã kiểm tra hợp lệ, hoặc vị thế đang mở thật (Trail H4 / đã chốt một phần).',
  },
  {
    tone: 'warn' as const,
    dashed: false,
    title: 'Vàng cam · Lưu ý quan sát',
    desc: 'Điều kiện chưa đẹp (vd Phí/1R > 8%), ghi nhận thống kê, chưa khóa lệnh cứng.',
  },
  {
    tone: 'info' as const,
    dashed: false,
    title: 'Xanh dương · Đang canh M15/H1',
    desc: 'Tín hiệu đã duyệt, bot đang chờ điểm vào trên khung nhỏ theo kế hoạch.',
  },
  {
    tone: 'err' as const,
    dashed: false,
    title: 'Đỏ · Chặn lệnh / Lỗi',
    desc: 'Chốt chặn dừng ngay tại bước này (vướng cản < 1.2R, thiếu nến hoặc trần rủi ro).',
  },
  {
    tone: 'idle' as const,
    dashed: true,
    title: 'Tím nét đứt · Đối chứng Shadow',
    desc: 'Kèo giả lập không vào tiền thật, chỉ dùng để đo hiệu quả bộ lọc.',
  },
];

function envBadgeClasses(envLabel: string, env: string): string {
  const upper = envLabel.toUpperCase();
  if (upper === 'LIVE' || env === 'live') {
    return 'border-[var(--env-stopped-border)] bg-[var(--env-stopped-bg)] text-[var(--env-stopped-fg)]';
  }
  if (upper === 'DEMO' || env === 'demo') {
    return 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)]';
  }
  return 'border-[var(--env-paper-border)] bg-[var(--env-paper-bg)] text-[var(--env-paper-fg)]';
}

function verdictBadgeClasses(tone: StrategyVerdictView['badgeTone']): string {
  switch (tone) {
    case 'bull':
      return 'border-bull-border bg-bull-bg text-bull';
    case 'warn':
      return 'border-warn-border bg-warn-bg text-[var(--warn-text)]';
    case 'err':
      return 'border-bear-border bg-bear-bg text-[var(--bear-text)]';
    case 'info':
      return 'border-info-border bg-info-bg text-[var(--info-text)]';
    case 'shadow':
      return 'border-dashed border-[var(--env-shadow-border)] bg-[var(--env-shadow-bg)] text-[var(--env-shadow-fg)]';
    default:
      return 'border-border-base bg-surface-2 text-text-secondary';
  }
}

function tabTopAccentClass(
  isSelected: boolean,
  state: StrategyEvaluation['state'],
  hasRealBadge: boolean,
): string {
  if (!isSelected) return '';
  if (hasRealBadge) return 'border-info-border shadow-[inset_0_2px_0_0_var(--info)]';
  switch (state) {
    case 'ready':
      return 'border-bull-border shadow-[inset_0_2px_0_0_var(--bull)]';
    case 'blocked':
      return 'border-warn-border shadow-[inset_0_2px_0_0_var(--warn)]';
    case 'unavailable':
    case 'invalid':
      return 'border-bear-border shadow-[inset_0_2px_0_0_var(--bear)]';
    default:
      return 'border-border-active shadow-[inset_0_2px_0_0_var(--text-muted)]';
  }
}

interface CopyUuidButtonProps {
  value: string;
  label?: string;
}

function CopyUuidButton({ value, label = 'Sao chép UUID' }: CopyUuidButtonProps) {
  const [copied, setCopied] = useState(false);

  const handleCopy = useCallback(
    async (e: React.MouseEvent<HTMLButtonElement>) => {
      e.stopPropagation();
      try {
        await navigator.clipboard.writeText(value);
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1600);
      } catch {
        // fallback for restricted clipboard environments
        try {
          const ta = document.createElement('textarea');
          ta.value = value;
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          document.body.appendChild(ta);
          ta.select();
          document.execCommand('copy');
          document.body.removeChild(ta);
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1600);
        } catch {
          // ignore
        }
      }
    },
    [value],
  );

  return (
    <button
      type="button"
      onClick={(e) => void handleCopy(e)}
      className="inline-flex h-7 items-center gap-1 rounded border border-border-base bg-surface-2 px-2 font-mono text-[11px] font-semibold text-text-primary transition-colors hover:border-border-active hover:bg-surface-3"
    >
      {copied ? (
        <>
          <Check size={11} className="text-bull" aria-hidden="true" />
          <span className="text-bull">Đã sao chép</span>
        </>
      ) : (
        <>
          <Copy size={11} aria-hidden="true" />
          <span>{label}</span>
        </>
      )}
    </button>
  );
}

function compactTraceTime(fullLabel: string): string {
  // Turn "2026-12-20 04:00 UTC" or "2026-12-20 11:00 UTC+7" into "20/12 04:00"
  const m = fullLabel.match(/^\d{4}-(\d{2})-(\d{2})\s+(\d{2}:\d{2})/);
  if (m) return `${m[2]}/${m[1]} ${m[3]}`;
  return fullLabel.replace(/\s*UTC([+-]\d+)?$/i, '').trim();
}

const EMPTY_SHADOW_MAP: Record<string, ShadowTraceSummary> = {};

export function EmbeddedBotBrain({
  overview,
  selectedStrategyId,
  timeframe,
  countdown,
  evaluationOverride = null,
  inspectionNotice = null,
  activeTraceId = null,
  shadowByTraceId = EMPTY_SHADOW_MAP,
  onSelectStrategy,
  onSelectTrace,
  onResetInspection,
  onNavigateBrainOverview,
}: EmbeddedBotBrainProps) {
  const { formatDateTime: fmtDateTime } = useTimezone();
  const [expanded, setExpanded] = useState(true);
  const [legendOpen, setLegendOpen] = useState(false);
  const tabRefs = useRef<Partial<Record<StrategyId, HTMLButtonElement | null>>>({});

  const { pair } = overview;
  const evaluation = evaluationOverride ?? overview.evaluations[selectedStrategyId];
  const meta = STRATEGIES[selectedStrategyId];
  const isShadowInspection = Boolean(inspectionNotice?.isShadow);
  const isClosedInspection = Boolean(inspectionNotice?.isClosed);

  const positionBadge = resolveBrainPositionBadge(
    evaluation,
    isClosedInspection,
    isShadowInspection,
  );
  const hasActivePosition =
    !isShadowInspection &&
    !isClosedInspection &&
    (evaluation.execution?.position_status === 'open' ||
      evaluation.execution?.position_status === 'staging');
  const isDraftSize = !hasActivePosition;

  const localizedLastClosed = fmtDateTime(countdown.lastClosedUtcIso, {
    fallback: countdown.lastClosedUtcIso,
  });
  const localizedTraceAsOf = fmtDateTime(
    evaluation.traces[0]?.as_of_ts ?? evaluation.traces[0]?.as_of ?? countdown.lastClosedUtcIso,
    { fallback: localizedLastClosed },
  );

  // Sanitize execution status when inspecting Shadow so steps 4-6 never render as an open real position
  const pipelineEvaluation = useMemo<StrategyEvaluation>(
    () => sanitizeEvaluationForShadowPipeline(evaluation, isShadowInspection),
    [evaluation, isShadowInspection],
  );

  const pipelineSteps = buildPipelineStepsVi(overview, pipelineEvaluation, localizedLastClosed).map(
    (step) =>
      step.id === 'step-1' && evaluation.state !== 'unavailable'
        ? {
            ...step,
            sub: `As-of ${localizedTraceAsOf}`,
          }
        : step,
  );

  const sensorChips = buildSensorChipsVi(pair.display, evaluation);
  const verdict = formatStrategyVerdictVi({
    evaluation,
    pairDecimals: pair.decimals,
    strategyName: meta.name,
    isDraftSize,
    positionBadge,
    inspectionNotice,
  });

  const latestTrace = evaluation.traces[0] ?? null;
  const techUuid =
    inspectionNotice?.shadowSummary?.orderId ??
    latestTrace?.evaluation_id ??
    latestTrace?.trace_id ??
    null;

  const handleTabKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLButtonElement>, currentIndex: number) => {
      let nextIndex = -1;
      if (e.key === 'ArrowRight') {
        nextIndex = (currentIndex + 1) % STRATEGY_ORDER.length;
      } else if (e.key === 'ArrowLeft') {
        nextIndex = (currentIndex - 1 + STRATEGY_ORDER.length) % STRATEGY_ORDER.length;
      } else if (e.key === 'Home') {
        nextIndex = 0;
      } else if (e.key === 'End') {
        nextIndex = STRATEGY_ORDER.length - 1;
      }
      if (nextIndex >= 0) {
        e.preventDefault();
        const nextId = STRATEGY_ORDER[nextIndex];
        onSelectStrategy(nextId);
        tabRefs.current[nextId]?.focus();
      }
    },
    [onSelectStrategy],
  );

  const lookupShadowForTrace = useCallback(
    (tr: EvaluationTraceItem): ShadowTraceSummary | null => {
      if (tr.trace_id && shadowByTraceId[tr.trace_id]) {
        return shadowByTraceId[tr.trace_id];
      }
      if (tr.trace_id && shadowByTraceId[tr.trace_id.slice(0, 12)]) {
        return shadowByTraceId[tr.trace_id.slice(0, 12)];
      }
      if (shadowByTraceId[tr.evaluation_id]) {
        return shadowByTraceId[tr.evaluation_id];
      }
      if (shadowByTraceId[tr.evaluation_id.slice(0, 12)]) {
        return shadowByTraceId[tr.evaluation_id.slice(0, 12)];
      }
      return null;
    },
    [shadowByTraceId],
  );

  return (
    <section
      aria-label={`Bot Brain cho ${pair.display}`}
      className="scroll-mt-44 scroll-mb-24 rounded-xl border border-border-base bg-surface-1 p-3.5 md:scroll-mt-20 md:scroll-mb-4 [&_button]:scroll-mt-44 [&_button]:scroll-mb-24 [&_tr]:scroll-mt-44 [&_tr]:scroll-mb-24 md:[&_button]:scroll-mt-20 md:[&_button]:scroll-mb-4 md:[&_tr]:scroll-mt-20 md:[&_tr]:scroll-mb-4"
    >
      {/* TIER 1A: Compact Single-Row Header (unified h-8 controls) */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <IconOrbit active={Boolean(inspectionNotice?.loading)} compact />
          <h2 className="font-display text-sm font-bold tracking-tight text-text-primary">
            Bot Brain · {pair.display}
          </h2>
          <span
            className={`inline-flex h-6 items-center rounded border px-1.5 font-mono text-[11px] font-bold tracking-wide ${envBadgeClasses(
              pair.envLabel,
              pair.env,
            )}`}
          >
            {pair.envLabel}
          </span>
          {inspectionNotice && (
            <span
              className={`inline-flex min-h-[26px] items-center gap-1.5 rounded border px-2 py-0.5 text-xs font-semibold ${
                isShadowInspection
                  ? 'border-dashed border-[var(--env-shadow-border)] bg-[var(--env-shadow-bg)] text-[var(--env-shadow-fg)]'
                  : isClosedInspection
                    ? 'border-border-active bg-surface-2 text-text-primary'
                    : 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
              }`}
            >
              <History size={12} className="shrink-0" aria-hidden="true" />
              <span>
                {inspectionNotice.loading ? (
                  <ShimmerText active>Đang tải bản ghi…</ShimmerText>
                ) : (
                  inspectionNotice.label
                )}
              </span>
            </span>
          )}
          {inspectionNotice && onResetInspection && (
            <button
              type="button"
              onClick={onResetInspection}
              className="inline-flex h-8 min-h-[32px] items-center gap-1.5 rounded-md border border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] px-2.5 text-xs font-semibold text-[var(--env-demo-fg)] transition-colors hover:opacity-90"
            >
              <RotateCcw size={12} aria-hidden="true" />
              <span>Về nến mới nhất</span>
            </button>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <span className="inline-flex h-8 min-h-[32px] items-center gap-1.5 rounded-md border border-border-subtle bg-surface-2 px-2.5 font-mono text-xs text-text-secondary tabular-nums">
            <Clock size={12} className="text-text-muted" aria-hidden="true" />
            <span>
              Đóng nến {timeframe}:{' '}
              <strong className="text-text-primary">{countdown.remainingText}</strong>
            </span>
          </span>
          <button
            type="button"
            onClick={onNavigateBrainOverview}
            className="inline-flex h-8 min-h-[32px] shrink-0 items-center rounded-md border border-border-base bg-surface-2 px-2.5 text-xs font-semibold text-text-primary transition-colors hover:border-border-active hover:bg-surface-3"
          >
            Tổng quan 21 cặp
          </button>
          <button
            type="button"
            onClick={() => setLegendOpen((v) => !v)}
            aria-expanded={legendOpen}
            className={`inline-flex h-8 min-h-[32px] items-center gap-1 rounded-md border px-2.5 text-xs font-semibold transition-colors ${
              legendOpen
                ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-text-primary'
                : 'border-border-base bg-surface-2 text-text-secondary hover:border-border-active hover:bg-surface-3 hover:text-text-primary'
            }`}
          >
            <HelpCircle size={13} aria-hidden="true" />
            <span>Chú giải</span>
          </button>
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            aria-expanded={expanded}
            className="inline-flex h-8 min-h-[32px] items-center gap-1 rounded-md border border-border-base bg-surface-2 px-2.5 text-xs font-semibold text-text-primary transition-colors hover:border-border-active hover:bg-surface-3"
          >
            {expanded ? (
              <>
                <ChevronUp size={13} aria-hidden="true" />
                <span>Thu gọn</span>
              </>
            ) : (
              <>
                <ChevronDown size={13} aria-hidden="true" />
                <span>Mở rộng</span>
              </>
            )}
          </button>
        </div>
      </div>

      {/* Collapsible 5-Color Quick Legend */}
      {legendOpen && (
        <div className="mt-2.5 rounded-lg border border-border-base bg-surface-2/60 p-2.5">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-semibold text-text-primary">
              Quy ước màu &amp; đường nét (Lệnh thật viền liền · Shadow viền nét đứt)
            </span>
            <span className="text-text-muted">
              Đọc từ trái sang phải · Rê hoặc chạm vào từng ô để xem chi tiết
            </span>
          </div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-5">
            {LEGEND_ITEMS.map((item) => (
              <div
                key={item.title}
                className={`rounded-lg border p-2 ${
                  item.dashed
                    ? 'border-dashed border-[var(--env-shadow-border)] bg-[var(--env-shadow-bg)]/55'
                    : stepToneClasses(item.tone)
                }`}
              >
                <div className="text-xs font-semibold text-text-primary">{item.title}</div>
                <p className="mt-0.5 text-[11.5px] leading-relaxed text-text-secondary">
                  {item.desc}
                </p>
              </div>
            ))}
          </div>
        </div>
      )}

      {expanded && (
        <div className="mt-3 flex flex-col gap-3">
          {/* TIER 1B: 4-Strategy Selector Grid (Rule 1: only real positions get ▣ Đang giữ) */}
          <div
            role="tablist"
            aria-label="Chọn chiến thuật đánh giá"
            className="grid grid-cols-2 gap-2 lg:grid-cols-4"
          >
            {STRATEGY_ORDER.map((id, idx) => {
              const sMeta = STRATEGIES[id];
              const isSel = id === selectedStrategyId;
              const sEval =
                isSel && evaluationOverride ? evaluationOverride : overview.evaluations[id];
              const badge = resolveBrainPositionBadge(
                sEval,
                isSel && isClosedInspection,
                isSel && isShadowInspection,
              );
              const compactLabel = formatEvalStateCompactVi(sEval.state, sEval.side);
              return (
                <button
                  key={id}
                  ref={(el) => {
                    tabRefs.current[id] = el;
                  }}
                  type="button"
                  role="tab"
                  aria-selected={isSel}
                  tabIndex={isSel ? 0 : -1}
                  onClick={() => onSelectStrategy(id)}
                  onKeyDown={(e) => handleTabKeyDown(e, idx)}
                  className={`flex min-w-0 flex-col items-start gap-1.5 rounded-lg border px-3 py-2 text-left transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-border-active ${
                    isSel
                      ? `bg-surface-3 ${tabTopAccentClass(true, sEval.state, Boolean(badge))}`
                      : 'border-border-base bg-surface-2/60 hover:border-border-active hover:bg-surface-2'
                  }`}
                >
                  <div className="flex w-full min-w-0 items-center justify-between gap-2">
                    <span className="truncate text-xs font-semibold text-text-primary">
                      {sMeta.name}
                    </span>
                    <span className="shrink-0 rounded border border-border-subtle bg-surface-1 px-1.5 py-0.5 font-mono text-[10.5px] font-semibold text-text-muted">
                      {sEval.timeframe}
                    </span>
                  </div>
                  {badge ? (
                    <span className="inline-flex max-w-full items-center gap-1 truncate rounded border border-info-border bg-info-bg px-1.5 py-0.5 font-mono text-[11px] font-semibold text-[var(--info-text)]">
                      <span className="hidden sm:inline">▣ {badge.label}</span>
                      <span className="sm:hidden">
                        ▣{' '}
                        {badge.label
                          .replace('Đang giữ lệnh', 'Giữ')
                          .replace('Đang canh vào', 'Canh')}
                      </span>
                    </span>
                  ) : (
                    <EvalStateBadge state={sEval.state} label={compactLabel} />
                  )}
                </button>
              );
            })}
          </div>

          {/* TIER 2: Focused Strategy Stage (Verdict + 6-Step Pipeline + Sensors) */}
          <div
            className={`flex flex-col gap-2.5 rounded-xl border p-3 ${
              isShadowInspection
                ? 'border-dashed border-[var(--env-shadow-border)] bg-[var(--env-shadow-bg)]/20'
                : 'border-border-base bg-surface-2/45'
            }`}
          >
            {/* Verdict Row */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-2.5">
              <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2 text-xs">
                <span
                  className={`inline-flex shrink-0 items-center gap-1 rounded border px-2 py-0.5 font-mono text-[11px] font-bold ${verdictBadgeClasses(
                    verdict.badgeTone,
                  )}`}
                >
                  {verdict.badgeTone === 'bull' ? (
                    <CheckCircle2 size={12} aria-hidden="true" />
                  ) : verdict.badgeTone === 'err' ? (
                    <XCircle size={12} aria-hidden="true" />
                  ) : verdict.badgeTone === 'idle' ? (
                    <Minus size={12} aria-hidden="true" />
                  ) : null}
                  <span>{verdict.badgeText}</span>
                </span>
                <div className="min-w-0 break-words">
                  <span className="font-semibold text-text-primary">{verdict.title}</span>
                  <span className="font-mono text-text-secondary"> · {verdict.detail}</span>
                </div>
              </div>

              <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                <InfoTooltip spec={strategyTooltip(selectedStrategyId, evaluation.timeframe)}>
                  <button
                    type="button"
                    className="inline-flex h-7 min-h-[28px] items-center rounded-md border border-border-base bg-surface-1 px-2.5 text-[11.5px] font-semibold text-text-secondary transition-colors hover:border-border-active hover:text-text-primary"
                  >
                    ⓘ Thông số
                  </button>
                </InfoTooltip>
                <InfoTooltip
                  interactive
                  popoverWidth={356}
                  popoverEstHeight={200}
                  customContent={
                    <div className="space-y-2">
                      <div className="font-semibold text-text-primary">
                        Thông tin kỹ thuật &amp; Debug
                      </div>
                      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 font-mono text-[11px]">
                        <dt className="text-text-muted">strategy:</dt>
                        <dd className="break-all text-text-primary">{meta.id}</dd>
                        <dt className="text-text-muted">version:</dt>
                        <dd className="text-text-primary">{strategyVersionLabel(evaluation)}</dd>
                        {latestTrace?.config_hash && (
                          <>
                            <dt className="text-text-muted">config_hash:</dt>
                            <dd className="break-all text-text-primary">
                              {latestTrace.config_hash}
                            </dd>
                          </>
                        )}
                        {latestTrace?.evaluation_id && (
                          <>
                            <dt className="text-text-muted">evaluation_id:</dt>
                            <dd className="break-all text-text-primary">
                              {latestTrace.evaluation_id}
                            </dd>
                          </>
                        )}
                        {latestTrace?.trace_id && (
                          <>
                            <dt className="text-text-muted">trace_id:</dt>
                            <dd className="break-all text-text-primary">{latestTrace.trace_id}</dd>
                          </>
                        )}
                        {inspectionNotice?.shadowSummary?.orderId && (
                          <>
                            <dt className="text-text-muted">shadow_id:</dt>
                            <dd className="break-all text-[var(--env-shadow-fg)]">
                              {inspectionNotice.shadowSummary.orderId}
                            </dd>
                          </>
                        )}
                        {evaluation.blockedReason && (
                          <>
                            <dt className="text-text-muted">raw_reason:</dt>
                            <dd className="break-all text-[var(--warn-text)]">
                              {evaluation.blockedReason}
                            </dd>
                          </>
                        )}
                      </dl>
                      {techUuid && (
                        <div className="border-t border-border-subtle pt-2">
                          <CopyUuidButton value={techUuid} />
                        </div>
                      )}
                    </div>
                  }
                >
                  <button
                    type="button"
                    className="inline-flex h-7 min-h-[28px] items-center rounded-md border border-border-base bg-surface-1 px-2.5 text-[11.5px] font-semibold text-text-secondary transition-colors hover:border-border-active hover:text-text-primary"
                  >
                    ⓘ Kỹ thuật
                  </button>
                </InfoTooltip>
              </div>
            </div>

            {/* 6-Step Causal Pipeline */}
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6 lg:gap-3.5">
              {pipelineSteps.map((step, idx) => (
                <div key={step.id} className="relative min-w-0">
                  <InfoTooltip spec={step.tooltip} className="h-full min-w-0">
                    <div
                      tabIndex={0}
                      className={`flex h-full min-w-0 cursor-help flex-col justify-between gap-1 overflow-hidden rounded-lg border px-2.5 py-2 transition-colors hover:border-border-active focus:outline-none focus-visible:ring-2 focus-visible:ring-border-active ${stepToneClasses(
                        step.tone,
                      )}`}
                    >
                      <div className="flex min-w-0 items-center justify-between gap-1.5 text-[11px] font-semibold text-text-secondary">
                        <span className="truncate">{step.title}</span>
                      </div>
                      <div
                        className="truncate font-mono text-[11.5px] font-bold text-text-primary"
                        title={step.badge}
                      >
                        {step.badge}
                      </div>
                      <div
                        className="truncate font-mono text-[10.5px] text-text-muted"
                        title={step.sub}
                      >
                        {step.sub}
                      </div>
                    </div>
                  </InfoTooltip>
                  {idx < pipelineSteps.length - 1 && (
                    <span
                      aria-hidden="true"
                      className="pointer-events-none absolute -right-3 top-1/2 hidden -translate-y-1/2 items-center justify-center text-text-muted opacity-65 lg:flex"
                    >
                      <ChevronRight size={13} />
                    </span>
                  )}
                </div>
              ))}
            </div>

            {/* Integrated Sensors Strip */}
            <div className="flex flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2 font-mono text-xs">
              <span className="mr-0.5 font-sans text-[11px] font-semibold text-text-muted">
                Cảm biến lúc đóng nến ({localizedTraceAsOf}):
              </span>
              <SetupQualityChip features={evaluation.features} />
              {sensorChips.map((chip) => (
                <InfoTooltip key={chip.id} spec={chip.tooltip}>
                  <button
                    type="button"
                    className={`cursor-help rounded border px-2 py-0.5 text-[11px] font-medium text-text-primary transition-colors hover:border-border-active ${stepToneClasses(
                      chip.tone,
                    )}`}
                  >
                    {chip.label}
                  </button>
                </InfoTooltip>
              ))}
            </div>
          </div>

          {/* TIER 3: Balanced 2-Column Details */}
          <div className="grid grid-cols-1 items-start gap-3 lg:grid-cols-12">
            {/* Left (6/12): Checklist */}
            <div className="min-w-0 overflow-hidden rounded-lg border border-border-base bg-surface-2/40 lg:col-span-6">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-base bg-surface-2 px-3 py-2 text-xs">
                <span className="font-semibold text-text-primary">
                  Điều kiện kiểm tra ({evaluation.checklist.length})
                </span>
                <span className="font-mono text-[11px] text-text-muted">
                  Nến đóng {localizedTraceAsOf}
                </span>
              </div>

              {evaluation.checklist.length === 0 ? (
                <div className="px-3 py-5 text-center text-xs text-text-muted">
                  Chưa có dữ liệu kiểm tra ({formatEvalStateVi(evaluation.state)}).
                </div>
              ) : (
                <div className="divide-y divide-border-subtle">
                  {evaluation.checklist.map((block) => {
                    const fmt = formatChecklistBlockVi(block, pair.decimals, hasActivePosition);
                    return (
                      <div
                        key={block.id}
                        className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-x-3 gap-y-2 px-3 py-2.5 text-xs transition-colors hover:bg-surface-2/60 sm:grid-cols-[minmax(0,1.25fr)_minmax(0,1.35fr)_auto]"
                      >
                        <div className="min-w-0">
                          <div className="flex items-center gap-1.5">
                            <span className="font-semibold text-text-primary">{fmt.title}</span>
                            <InfoTooltip spec={fmt.tooltip} className="inline-flex shrink-0">
                              <button
                                type="button"
                                aria-label={`Chi tiết điều kiện ${fmt.title}`}
                                className="inline-flex size-4 items-center justify-center rounded-full border border-border-base bg-surface-1 text-[10px] font-bold text-text-muted transition-colors hover:border-border-active hover:text-text-primary"
                              >
                                i
                              </button>
                            </InfoTooltip>
                          </div>
                          <div className="mt-0.5 text-[11.5px] leading-snug text-text-muted">
                            {fmt.expectedText}
                          </div>
                        </div>

                        <div className="col-span-2 min-w-0 sm:col-span-1">
                          <div className="flex flex-wrap gap-1">
                            {fmt.chips.map((chip) => (
                              <span
                                key={chip}
                                className="inline-block rounded border border-border-base bg-surface-1 px-1.5 py-0.5 font-mono text-[11px] text-text-primary tabular-nums"
                              >
                                {chip}
                              </span>
                            ))}
                          </div>
                          <div className="mt-1 text-[11.5px] leading-snug text-text-secondary">
                            {fmt.reasonText}
                          </div>
                        </div>

                        <div className="col-start-2 row-start-1 whitespace-nowrap text-right sm:col-start-auto sm:row-start-auto">
                          {fmt.notApplicable ? (
                            <span className="inline-flex items-center gap-1 rounded border border-border-base bg-surface-2 px-2 py-0.5 font-mono text-[11px] text-text-muted">
                              <Minus size={11} aria-hidden="true" />
                              <span>Không áp dụng</span>
                            </span>
                          ) : block.passed === true ? (
                            <span className="inline-flex items-center gap-1 rounded border border-bull-border bg-bull-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-bull">
                              <Check size={11} aria-hidden="true" />
                              <span>Đạt</span>
                            </span>
                          ) : block.passed === false ? (
                            <span className="inline-flex items-center gap-1 rounded border border-bear-border bg-bear-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-[var(--bear-text)]">
                              <X size={11} aria-hidden="true" />
                              <span>Chưa đạt</span>
                            </span>
                          ) : (
                            <span className="inline-flex items-center gap-1 rounded border border-border-base bg-surface-2 px-2 py-0.5 font-mono text-[11px] text-text-muted">
                              <Minus size={11} aria-hidden="true" />
                              <span>Chờ</span>
                            </span>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Right (6/12): Trace History (3-state Lệnh column) */}
            <div className="min-w-0 overflow-hidden rounded-lg border border-border-base bg-surface-2/40 lg:col-span-6">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-base bg-surface-2 px-3 py-2 text-xs">
                <span className="font-semibold text-text-primary">
                  Lịch sử chấm{onSelectTrace ? ' · Bấm để soi nến' : ''}
                </span>
                <span className="font-mono text-[11px] text-text-muted">
                  {evaluation.traces.length} kỳ gần nhất
                </span>
              </div>

              <div className="max-h-[222px] overflow-x-auto overflow-y-auto">
                <table className="w-full border-collapse text-left text-xs">
                  <thead className="sticky top-0 z-[2] bg-surface-2">
                    <tr className="border-b border-border-base text-[11px] font-semibold text-text-muted">
                      <th className="whitespace-nowrap px-2.5 py-1.5">Đóng nến</th>
                      <th className="px-2 py-1.5">Kết quả &amp; Lý do</th>
                      <th className="whitespace-nowrap px-2 py-1.5 text-right">Lệnh</th>
                      <th className="w-8 px-1.5 py-1.5" aria-label="Debug" />
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border-subtle">
                    {evaluation.traces.length === 0 ? (
                      <tr>
                        <td colSpan={4} className="px-3 py-5 text-center text-xs text-text-muted">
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
                        const shadowMatch = lookupShadowForTrace(tr);
                        const orderCell = formatTraceOrderCellVi(tr.order_id, shadowMatch);
                        const isShadowActiveRow =
                          isTraceActive && (isShadowInspection || orderCell.kind === 'shadow');
                        const traceTimeLabel = fmtDateTime(tr.as_of_ts ?? tr.as_of, {
                          fallback: tr.as_of,
                        });
                        const reasonText = tr.blocked_reason
                          ? formatBlockedReasonVi(tr.blocked_reason)
                          : null;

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
                            className={`align-middle transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-border-active ${
                              onSelectTrace ? 'cursor-pointer hover:bg-surface-2/80' : ''
                            } ${
                              isShadowActiveRow
                                ? 'bg-[var(--env-shadow-bg)]/60 shadow-[inset_2px_0_0_0_var(--env-shadow-fg)]'
                                : isTraceActive
                                  ? 'bg-[var(--env-demo-bg)]/55 shadow-[inset_2px_0_0_0_var(--info)]'
                                  : ''
                            }`}
                          >
                            <td
                              className="whitespace-nowrap px-2.5 py-2 font-mono text-[11px] font-semibold text-text-primary tabular-nums"
                              title={traceTimeLabel}
                            >
                              <span className="inline-flex items-center gap-1">
                                {isTraceActive && (
                                  <span
                                    aria-hidden="true"
                                    className={
                                      isShadowActiveRow
                                        ? 'text-[var(--env-shadow-fg)]'
                                        : 'text-[var(--env-demo-fg)]'
                                    }
                                  >
                                    ▶
                                  </span>
                                )}
                                <span>{compactTraceTime(traceTimeLabel)}</span>
                              </span>
                            </td>
                            <td className="min-w-0 px-2 py-2">
                              <div className="flex flex-col items-start gap-0.5">
                                <EvalStateBadge
                                  state={tr.state}
                                  label={formatEvalStateCompactVi(tr.state)}
                                />
                                {reasonText && (
                                  <span
                                    className="max-w-[165px] truncate text-[11px] text-text-secondary"
                                    title={reasonText}
                                  >
                                    {reasonText}
                                  </span>
                                )}
                              </div>
                            </td>
                            <td className="whitespace-nowrap px-2 py-2 text-right font-mono text-[11px] tabular-nums">
                              {orderCell.kind === 'real' ? (
                                <span
                                  className="inline-flex items-center rounded border border-info-border bg-info-bg px-1.5 py-0.5 font-semibold text-[var(--info-text)]"
                                  title={`Lệnh thật ${orderCell.label}`}
                                >
                                  {orderCell.label}
                                </span>
                              ) : orderCell.kind === 'shadow' ? (
                                <span
                                  className="inline-flex items-center rounded border border-dashed border-[var(--env-shadow-border)] bg-[var(--env-shadow-bg)] px-1.5 py-0.5 font-semibold text-[var(--env-shadow-fg)]"
                                  title="Kèo giả lập đối chứng (không vào tiền thật) · Bấm dòng để soi"
                                >
                                  {orderCell.label}
                                </span>
                              ) : (
                                <span
                                  className="text-text-muted opacity-60"
                                  title="Không phát sinh lệnh hay kèo đối chứng"
                                >
                                  —
                                </span>
                              )}
                            </td>
                            <td className="px-1.5 py-2 text-right">
                              <InfoTooltip
                                interactive
                                popoverWidth={340}
                                popoverEstHeight={190}
                                customContent={
                                  <div className="space-y-2">
                                    <div className="font-semibold text-text-primary">
                                      Chi tiết Trace kỹ thuật
                                    </div>
                                    <dl className="grid grid-cols-[auto_1fr] gap-x-2.5 gap-y-1 font-mono text-[11px]">
                                      <dt className="text-text-muted">evaluation_id:</dt>
                                      <dd className="break-all text-text-primary">
                                        {tr.evaluation_id}
                                      </dd>
                                      {tr.trace_id && (
                                        <>
                                          <dt className="text-text-muted">trace_id:</dt>
                                          <dd className="break-all text-text-primary">
                                            {tr.trace_id}
                                          </dd>
                                        </>
                                      )}
                                      <dt className="text-text-muted">strategy:</dt>
                                      <dd className="text-text-primary">
                                        {tr.strategy} {tr.strategy_version}
                                      </dd>
                                      <dt className="text-text-muted">config_hash:</dt>
                                      <dd className="break-all text-text-primary">
                                        {tr.config_hash}
                                      </dd>
                                      {tr.blocked_reason && (
                                        <>
                                          <dt className="text-text-muted">raw_reason:</dt>
                                          <dd className="break-all text-[var(--warn-text)]">
                                            {tr.blocked_reason}
                                          </dd>
                                        </>
                                      )}
                                      {shadowMatch && (
                                        <>
                                          <dt className="text-text-muted">shadow_id:</dt>
                                          <dd className="break-all text-[var(--env-shadow-fg)]">
                                            {shadowMatch.orderId}
                                          </dd>
                                        </>
                                      )}
                                    </dl>
                                    <div className="border-t border-border-subtle pt-2">
                                      <CopyUuidButton value={tr.trace_id ?? tr.evaluation_id} />
                                    </div>
                                  </div>
                                }
                              >
                                <button
                                  type="button"
                                  aria-label={`Xem mã kỹ thuật dòng ${traceTimeLabel}`}
                                  onKeyDown={(e) => {
                                    if (e.key === 'Enter' || e.key === ' ') {
                                      e.stopPropagation();
                                    }
                                  }}
                                  className="inline-flex size-5 items-center justify-center rounded-full border border-border-base bg-surface-1 text-[10px] font-bold text-text-muted transition-colors hover:border-border-active hover:text-text-primary"
                                >
                                  i
                                </button>
                              </InfoTooltip>
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>

          {/* Compact Single-Row Footer (replaces 2 tall dashed boxes) */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-2 text-[11px] text-text-muted">
            <div className="flex flex-wrap items-center gap-1.5">
              <span>Mở rộng sắp tới:</span>
              <InfoTooltip
                spec={{
                  title: 'Giải thích quyết định (LLM)',
                  description:
                    'Chỉ đọc evaluation_trace đã lưu, không quyền đặt/sửa/hủy lệnh hoặc thay risk.',
                  rawCode: 'roadmap=llm_explainer',
                }}
              >
                <button
                  type="button"
                  className="inline-flex h-6 items-center gap-1 rounded border border-dashed border-border-base bg-surface-2/40 px-2 text-[11px] text-text-muted transition-colors hover:border-border-active hover:text-text-secondary"
                >
                  <Sparkles size={11} aria-hidden="true" />
                  <span>Giải thích quyết định (LLM) · Sắp có</span>
                </button>
              </InfoTooltip>
              <InfoTooltip
                spec={{
                  title: 'Filter tín hiệu (ML)',
                  description:
                    'Slot feature as-of (ATR, funding, bandwidth, phiên UTC, tương quan BTC), chưa huấn luyện.',
                  rawCode: 'roadmap=ml_signal_filter',
                }}
              >
                <button
                  type="button"
                  className="inline-flex h-6 items-center gap-1 rounded border border-dashed border-border-base bg-surface-2/40 px-2 text-[11px] text-text-muted transition-colors hover:border-border-active hover:text-text-secondary"
                >
                  <SlidersHorizontal size={11} aria-hidden="true" />
                  <span>Filter tín hiệu (ML) · Sắp có</span>
                </button>
              </InfoTooltip>
            </div>
            <div className="font-mono text-[11px]">
              {meta.name} · {strategyVersionLabel(evaluation)}
              {latestTrace?.config_hash ? ` · Config ${latestTrace.config_hash.slice(0, 8)}` : ''}
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
