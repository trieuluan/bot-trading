import { extractSetupQuality } from '../../lib/setup-quality';
import type { BrainSensorSnapshot } from '../../types/brain';
import { InfoTooltip } from './InfoTooltip';

interface SetupQualityChipProps {
  features?: BrainSensorSnapshot | null;
}

export function SetupQualityChip({ features }: SetupQualityChipProps) {
  const summary = extractSetupQuality(features);
  const { q, style, pillars, penalty, summaryText } = summary;

  const chipLabel =
    q !== null
      ? `Chất lượng Q: ${q.toFixed(2)} · ${style.gradeLabel}`
      : 'Chất lượng Q: —';

  const popoverContent = (
    <div className="flex flex-col gap-2.5">
      <div className="flex items-start justify-between gap-2">
        <span className="font-semibold text-text-primary">
          {q !== null
            ? `Điểm chất lượng setup Q: ${q.toFixed(2)} · ${style.gradeLabel}`
            : 'Điểm chất lượng setup Q: —'}
        </span>
        <span className="shrink-0 rounded border border-[var(--info-border)] bg-[var(--info-bg)] px-1.5 py-0.5 text-[10px] font-semibold text-[var(--info-text)]">
          Chỉ quan sát
        </span>
      </div>

      <p className="text-[11px] leading-relaxed text-text-secondary">
        {summaryText}
      </p>

      <div className="flex flex-col gap-2 rounded-lg border border-border-subtle bg-surface-2 p-2.5">
        {pillars.map((pillar) => (
          <div key={pillar.id} className="flex flex-col gap-1">
            <div className="flex items-baseline justify-between gap-2 text-[11px]">
              <span className="min-w-0 text-text-secondary">
                <strong className="font-semibold text-text-primary">{pillar.label}</strong>
                {' · '}
                <span className="text-text-muted">{pillar.description}</span>
              </span>
              <span className="shrink-0 font-mono font-bold text-text-primary tabular-nums">
                {pillar.score !== null ? pillar.score.toFixed(2) : '—'}
              </span>
            </div>
            <div className="h-[6px] w-full overflow-hidden rounded-full bg-surface-3">
              <div
                className="h-full rounded-full transition-all"
                style={{
                  width: `${pillar.score !== null ? Math.round(pillar.score * 100) : 0}%`,
                  background: pillar.style.barColor,
                }}
              />
            </div>
          </div>
        ))}
      </div>

      {penalty && (
        <div className="rounded-md border border-warn-border bg-warn-bg px-2.5 py-1.5 text-[11px] leading-snug text-[var(--warn-text)]">
          ! {penalty.bannerText}
        </div>
      )}

      <div className="border-t border-border-subtle pt-2 text-[11px] leading-snug">
        <div className="font-medium text-[var(--info-text)]">
          Chế độ Quan sát (Observe-only): Không chặn lệnh, không tự giảm khối lượng.
        </div>
        <div className="mt-1 font-mono text-[10px] text-text-muted">
          Ngưỡng: &gt;= 0.68 A+ · 0.45–0.67 Trung bình · &lt; 0.45 Yếu
        </div>
      </div>
    </div>
  );

  return (
    <InfoTooltip
      customContent={popoverContent}
      popoverWidth={380}
      popoverEstHeight={320}
    >
      <button
        type="button"
        className={`inline-flex cursor-help items-center gap-1.5 rounded border px-2 py-0.5 text-xs font-medium transition-colors hover:border-border-active ${style.badgeClass}`}
      >
        <span>{chipLabel}</span>
        {q !== null && (
          <span
            className="inline-block h-[5px] w-[34px] overflow-hidden rounded-full bg-white/12"
            aria-hidden="true"
          >
            <span
              className="block h-full rounded-full"
              style={{
                width: `${Math.round(q * 100)}%`,
                background: style.barColor,
              }}
            />
          </span>
        )}
        <span className="rounded bg-white/10 px-1.5 py-0.5 font-sans text-[10px] font-semibold text-text-secondary">
          Quan sát
        </span>
      </button>
    </InfoTooltip>
  );
}
