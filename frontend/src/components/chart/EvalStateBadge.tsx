import { Activity, AlertTriangle, Check, ShieldOff, X } from 'lucide-react';
import type { EvalState } from '../../types/brain';

interface EvalStateBadgeProps {
  state: EvalState;
  label?: string;
}

const EVAL_META: Record<
  EvalState,
  {
    defaultLabel: string;
    classes: string;
    Icon: typeof Check;
  }
> = {
  ready: {
    defaultLabel: 'READY',
    classes: 'border-bull-border bg-bull-bg text-bull',
    Icon: Check,
  },
  no_signal: {
    defaultLabel: 'NO_SIGNAL',
    classes: 'border-border-base bg-surface-2 text-text-secondary',
    Icon: Activity,
  },
  unavailable: {
    defaultLabel: 'UNAVAILABLE',
    classes: 'border-bear-border bg-bear-bg text-[var(--bear-text)]',
    Icon: X,
  },
  invalid: {
    defaultLabel: 'INVALID',
    classes: 'border-bear-border bg-bear-bg text-[var(--bear-text)]',
    Icon: AlertTriangle,
  },
  blocked: {
    defaultLabel: 'BLOCKED',
    classes: 'border-warn-border bg-warn-bg text-[var(--warn-text)]',
    Icon: ShieldOff,
  },
};

export function EvalStateBadge({ state, label }: EvalStateBadgeProps) {
  const { defaultLabel, classes, Icon } = EVAL_META[state];
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[11px] font-semibold leading-tight tracking-wide whitespace-nowrap ${classes}`}
    >
      <Icon size={11} aria-hidden="true" />
      <span>{label ?? defaultLabel}</span>
    </span>
  );
}
