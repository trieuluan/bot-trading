import type { ReactNode } from 'react';

interface ShimmerTextProps {
  children: ReactNode;
  active?: boolean;
  className?: string;
}

/**
 * SenUI Free: Shimmer Text (https://senui.app/components/shiny-text)
 * Sweeps a subtle light band across waiting labels; falls back to static text when inactive or reduced-motion.
 */
export function ShimmerText({ children, active = true, className = '' }: ShimmerTextProps) {
  return (
    <span className={`${active ? 'sen-shimmer-text' : 'text-text-secondary'} ${className}`}>
      {children}
    </span>
  );
}

interface ThinkingStatusProps {
  active: boolean;
  activeText: string;
  doneText?: string;
  className?: string;
}

/**
 * SenUI Free: Thinking Status (https://senui.app/components/thinking-indicator)
 * Displays an animated status dot + shimmer while evaluating, then folds cleanly into a static summary.
 */
export function ThinkingStatus({
  active,
  activeText,
  doneText,
  className = '',
}: ThinkingStatusProps) {
  if (!active && !doneText) return null;

  return (
    <span className={`inline-flex items-center gap-2 text-xs font-semibold ${className}`}>
      {active ? (
        <>
          <span
            className="sen-thinking-dot size-[7px] shrink-0 rounded-full bg-[var(--info)]"
            aria-hidden="true"
          />
          <ShimmerText active>{activeText}</ShimmerText>
        </>
      ) : (
        <span className="text-bull">{doneText}</span>
      )}
    </span>
  );
}
