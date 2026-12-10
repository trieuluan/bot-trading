import { Activity, Eye, Lock, Shield, ShieldAlert } from 'lucide-react';
import type { EnvMode } from '../../lib/shell-config';

export type BadgeEnv = EnvMode | 'live' | 'stopped';

interface EnvironmentBadgeProps {
  env: BadgeEnv;
  label?: string;
}

const ENV_META: Record<
  BadgeEnv,
  {
    defaultLabel: string;
    bg: string;
    border: string;
    fg: string;
    Icon: typeof Activity;
  }
> = {
  paper: {
    defaultLabel: 'PAPER',
    bg: 'bg-[var(--env-paper-bg)]',
    border: 'border-[var(--env-paper-border)]',
    fg: 'text-[var(--env-paper-fg)]',
    Icon: Activity,
  },
  demo: {
    defaultLabel: 'DEMO',
    bg: 'bg-[var(--env-demo-bg)]',
    border: 'border-[var(--env-demo-border)]',
    fg: 'text-[var(--env-demo-fg)]',
    Icon: Eye,
  },
  live: {
    defaultLabel: 'LIVE',
    bg: 'bg-bear-bg',
    border: 'border-[var(--accent-danger)]',
    fg: 'text-[var(--bear-text)]',
    Icon: ShieldAlert,
  },
  shadow: {
    defaultLabel: 'SHADOW',
    bg: 'bg-[var(--env-shadow-bg)]',
    border: 'border-[var(--env-shadow-border)]',
    fg: 'text-[var(--env-shadow-fg)]',
    Icon: Shield,
  },
  stopped: {
    defaultLabel: 'ĐÃ DỪNG',
    bg: 'bg-[var(--env-stopped-bg)]',
    border: 'border-[var(--env-stopped-border)]',
    fg: 'text-[var(--env-stopped-fg)]',
    Icon: Lock,
  },
};

export function EnvironmentBadge({ env, label }: EnvironmentBadgeProps) {
  const { defaultLabel, bg, border, fg, Icon } = ENV_META[env];
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[11px] font-bold leading-tight tracking-wide whitespace-nowrap ${bg} ${border} ${fg}`}
    >
      <Icon size={11} aria-hidden="true" />
      <span>{label ?? defaultLabel}</span>
    </span>
  );
}
