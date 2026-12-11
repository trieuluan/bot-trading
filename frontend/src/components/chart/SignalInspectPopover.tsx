import { X } from 'lucide-react';
import { useEffect, useRef } from 'react';
import { extractSetupQuality } from '../../lib/setup-quality';
import type { BrainSensorSnapshot } from '../../types/brain';
import { LAYER_META_BY_KEY, type ChartLayerKey } from './ChartLayerPanel';

export interface SignalInspectTarget {
  badgeLabel: string;
  side: 'long' | 'short' | null;
  entryPrice: string | null;
  features?: BrainSensorSnapshot | null;
  autoEnabledLayers: ChartLayerKey[];
  anchorX?: number | null;
  anchorY?: number | null;
}

interface SignalInspectPopoverProps {
  target: SignalInspectTarget;
  onClose: () => void;
}

export function SignalInspectPopover({ target, onClose }: SignalInspectPopoverProps) {
  const popoverRef = useRef<HTMLDivElement>(null);
  const summary = extractSetupQuality(target.features);
  const { q, style, pillars, penalty, summaryText } = summary;

  useEffect(() => {
    const onPointerDown = (e: MouseEvent) => {
      const el = e.target as HTMLElement | null;
      if (popoverRef.current && popoverRef.current.contains(el)) return;
      if (el?.closest('[data-signal-inspect-trigger]')) return;
      onClose();
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [onClose]);

  const sideText =
    target.side === 'long' ? 'LONG' : target.side === 'short' ? 'SHORT' : 'SIGNAL';

  return (
    <div
      ref={popoverRef}
      role="dialog"
      aria-label={`Chi tiết Q Score ${target.badgeLabel}`}
      className="absolute left-3 top-3 z-40 flex w-[356px] max-w-[calc(100%-1.5rem)] flex-col gap-2.5 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface-1)]/98 p-3 shadow-2xl backdrop-blur-sm"
    >
      {/* Header */}
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1.5">
          <span className="rounded border border-[var(--info-border)] bg-[var(--info-bg)] px-1.5 py-0.5 font-mono text-[10px] font-bold text-[var(--info-text)]">
            {target.badgeLabel}
          </span>
          <span className="truncate font-mono text-[11px] font-bold text-[var(--text-primary)]">
            {sideText}
            {target.entryPrice ? ` @ ${target.entryPrice}` : ''}
          </span>
        </div>
        <button
          type="button"
          onClick={onClose}
          title="Đóng"
          aria-label="Đóng chi tiết Q Score"
          className="inline-flex size-6 shrink-0 items-center justify-center rounded-md text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-surface-2)] hover:text-[var(--text-primary)]"
        >
          <X size={14} aria-hidden="true" />
        </button>
      </div>

      {/* Total Q Score */}
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-[12.5px] font-bold text-[var(--text-primary)]">
          <span>Điểm chất lượng Q:</span>
          <span className={`rounded border px-1.5 py-0.5 font-mono text-[11px] font-bold ${style.badgeClass}`}>
            {q !== null ? `${q.toFixed(2)} · ${style.gradeLabel}` : '—'}
          </span>
        </div>
        <span className="shrink-0 rounded border border-[var(--info-border)] bg-[var(--info-bg)] px-1.5 py-0.5 text-[10px] font-semibold text-[var(--info-text)]">
          Chỉ quan sát
        </span>
      </div>

      <p className="text-[11px] leading-relaxed text-[var(--text-secondary)]">
        {summaryText}
      </p>

      {/* 4 Pillars (matching SetupQualityChip) */}
      <div className="flex flex-col gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface-2)] p-2.5">
        {pillars.map((pillar) => (
          <div key={pillar.id} className="flex flex-col gap-1">
            <div className="flex items-baseline justify-between gap-2 text-[11px]">
              <span className="min-w-0 text-[var(--text-secondary)]">
                <strong className="font-semibold text-[var(--text-primary)]">
                  {pillar.label}
                </strong>
                {' · '}
                <span className="text-[var(--text-muted)]">{pillar.description}</span>
              </span>
              <span className="shrink-0 font-mono font-bold tabular-nums text-[var(--text-primary)]">
                {pillar.score !== null ? pillar.score.toFixed(2) : '—'}
              </span>
            </div>
            <div className="h-[6px] w-full overflow-hidden rounded-full bg-[var(--bg-surface-3)]">
              <div
                className="h-full rounded-full transition-all"
                style={{
                  width: `${pillar.score !== null ? Math.round(pillar.score * 100) : 0}%`,
                  backgroundColor: pillar.style.barColor,
                }}
              />
            </div>
          </div>
        ))}
      </div>

      {/* Cost penalty warning */}
      {penalty && (
        <div className="rounded-md border border-[var(--warn-border)] bg-[var(--warn-bg)] px-2.5 py-1.5 text-[11px] leading-snug text-[var(--warn-text)]">
          ! {penalty.bannerText}
        </div>
      )}

      {/* Auto-enabled layers */}
      {target.autoEnabledLayers.length > 0 && (
        <div className="flex flex-col gap-1.5 rounded-md border border-[var(--info-border)] bg-[var(--info-bg)]/80 px-2.5 py-2 text-[10.5px] text-[var(--info-text)]">
          <span className="font-bold">✦ Tự bật layer liên quan:</span>
          <div className="flex flex-wrap gap-1">
            {target.autoEnabledLayers.map((key) => {
              const meta = LAYER_META_BY_KEY[key];
              return (
                <span
                  key={key}
                  className="inline-flex items-center gap-1 rounded border border-[var(--border-base)] bg-[var(--bg-surface-1)] px-1.5 py-0.5 text-[10px] font-semibold text-[var(--text-secondary)]"
                >
                  <span
                    className="size-2 shrink-0 rounded-[2px]"
                    style={{ backgroundColor: meta.swatch }}
                    aria-hidden="true"
                  />
                  <span>{meta.shortLabel}</span>
                </span>
              );
            })}
          </div>
        </div>
      )}

      {/* Footer thresholds */}
      <div className="border-t border-[var(--border-subtle)] pt-1.5 font-mono text-[10px] text-[var(--text-muted)]">
        Ngưỡng: &gt;= 0.68 A+ · 0.45–0.67 Trung bình · &lt; 0.45 Yếu
      </div>
    </div>
  );
}
