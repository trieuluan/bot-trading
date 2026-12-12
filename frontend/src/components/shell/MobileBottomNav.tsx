import {
  Brain,
  CandlestickChart,
  LayoutDashboard,
  ListOrdered,
  ShieldAlert,
} from 'lucide-react';
import { MOBILE_NAV_ITEMS, type ShellPageId } from '../../lib/shell-config';

const MOBILE_ICONS: Record<string, typeof LayoutDashboard> = {
  overview: LayoutDashboard,
  chart: CandlestickChart,
  brain: Brain,
  orders: ListOrdered,
  risk: ShieldAlert,
};

interface MobileBottomNavProps {
  page: ShellPageId;
  onNavigate: (page: ShellPageId) => void;
}

export function MobileBottomNav({ page, onNavigate }: MobileBottomNavProps) {
  return (
    <nav
      aria-label="Điều hướng nhanh mobile"
      className="fixed inset-x-0 bottom-0 z-30 grid h-[calc(var(--mobile-nav-h)+env(safe-area-inset-bottom))] grid-cols-5 border-t border-border-base bg-surface-1 p-1 pb-[calc(4px+env(safe-area-inset-bottom))] md:hidden"
    >
      {MOBILE_NAV_ITEMS.map((item) => {
        const Icon = MOBILE_ICONS[item.id] ?? LayoutDashboard;
        const active = page === item.id;
        return (
          <button
            key={item.id}
            type="button"
            aria-current={active ? 'page' : undefined}
            onClick={() => onNavigate(item.id)}
            className={`flex min-h-[44px] flex-col items-center justify-center gap-0.5 rounded-md text-[10px] font-semibold transition-colors ${
              active
                ? 'bg-bull-bg text-bull'
                : 'bg-transparent text-text-muted hover:text-text-primary'
            }`}
          >
            <Icon size={17} aria-hidden="true" />
            <span>{item.label}</span>
          </button>
        );
      })}
    </nav>
  );
}
