import { Brain, CandlestickChart, Check, ShieldCheck } from 'lucide-react';

interface IconOrbitProps {
  /** Only orbits while actively evaluating/loading; pauses and folds cleanly when false. */
  active: boolean;
  /** Compact 34px variant for EmbeddedBotBrain header; default 64px for BotBrainPage. */
  compact?: boolean;
  className?: string;
}

/**
 * SenUI Free: Icon Orbit (https://senui.app/components/orbit)
 * Concentric counter-rotating rings with upright satellite icons around the Brain core.
 */
export function IconOrbit({ active, compact = false, className = '' }: IconOrbitProps) {
  return (
    <div
      aria-hidden="true"
      className={`relative grid shrink-0 place-items-center ${
        compact ? 'size-[34px]' : 'size-16'
      } ${active ? '' : 'sen-orbit-paused'} ${className}`}
    >
      {/* Outer ring */}
      <div
        className={`sen-orbit-ring absolute rounded-full border border-dashed border-border-active transition-opacity duration-200 ${
          compact ? 'inset-0.5' : 'inset-1'
        } ${active ? 'opacity-100' : 'border-solid opacity-25'}`}
      >
        <span
          className={`sen-orbit-sat absolute left-1/2 grid -translate-x-1/2 place-items-center rounded-full border border-border-active bg-surface-1 text-[var(--info)] transition-opacity duration-200 ${
            compact ? '-top-1 size-[9px]' : '-top-1.5 size-3.5'
          } ${active ? 'opacity-100' : 'opacity-0'}`}
        >
          <CandlestickChart size={compact ? 6 : 8} strokeWidth={2.4} />
        </span>
        <span
          className={`sen-orbit-sat absolute left-1/2 grid -translate-x-1/2 place-items-center rounded-full border border-border-active bg-surface-1 text-bull transition-opacity duration-200 ${
            compact ? '-bottom-1 size-[9px]' : '-bottom-1.5 size-3.5'
          } ${active ? 'opacity-100' : 'opacity-0'}`}
        >
          <ShieldCheck size={compact ? 6 : 8} strokeWidth={2.4} />
        </span>
      </div>

      {/* Inner ring */}
      <div
        className={`sen-orbit-ring-inner absolute rounded-full border border-[var(--info-border)] transition-opacity duration-200 ${
          compact ? 'inset-[7px]' : 'inset-3.5'
        } ${active ? 'opacity-100' : 'opacity-25'}`}
      >
        <span
          className={`sen-orbit-sat-inner absolute left-1/2 grid -translate-x-1/2 place-items-center rounded-full border border-border-active bg-surface-1 text-[var(--warn)] transition-opacity duration-200 ${
            compact ? '-top-1 size-2' : '-top-1.5 size-3'
          } ${active ? 'opacity-100' : 'opacity-0'}`}
        >
          <Check size={compact ? 5 : 7} strokeWidth={2.6} />
        </span>
      </div>

      {/* Core */}
      <div
        className={`relative z-10 grid place-items-center rounded-full border border-[var(--info-border)] bg-[var(--info-bg)] text-[var(--info)] ${
          compact ? 'size-[18px]' : 'size-[26px]'
        }`}
      >
        <Brain size={compact ? 11 : 14} />
      </div>
    </div>
  );
}
