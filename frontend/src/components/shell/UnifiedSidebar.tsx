import {
  Activity,
  Brain,
  CandlestickChart,
  Database,
  LayoutDashboard,
  LayoutGrid,
  ListOrdered,
  Lock,
  PanelLeftClose,
  PanelLeftOpen,
  Server,
  ShieldAlert,
  TrendingUp,
  Workflow,
  X,
} from 'lucide-react';
import {
  formatAccountMoney,
  type AccountCapitalsMap,
  type ForexAccountsMap,
  type RuntimeDisplayState,
  type RuntimeEnvId,
} from '../../lib/c7-api';
import {
  SHELL_NAV_ENTRIES,
  type ShellPageId,
} from '../../lib/shell-config';

const NAV_ICONS: Record<ShellPageId, typeof LayoutDashboard> = {
  overview: LayoutDashboard,
  chart: CandlestickChart,
  brain: Brain,
  orders: ListOrdered,
  analytics: TrendingUp,
  strategies: Workflow,
  risk: ShieldAlert,
  data: Database,
  system: Server,
  states: LayoutGrid,
  login: Lock,
};

interface UnifiedSidebarProps {
  page: ShellPageId;
  collapsed: boolean;
  mobileMenuOpen: boolean;
  haltedAll: boolean;
  paperLabel?: string;
  paperState?: RuntimeDisplayState;
  demoLabel?: string;
  demoState?: RuntimeDisplayState;
  liveLabel?: string;
  liveState?: RuntimeDisplayState;
  activeForexEnv?: 'forex_demo' | 'forex_live';
  forexAccounts?: ForexAccountsMap;
  accountCapitals?: AccountCapitalsMap;
  onToggleCollapse: () => void;
  onCloseMobileMenu: () => void;
  onNavigate: (page: ShellPageId) => void;
  onOpenControlModal?: (env: RuntimeEnvId, action: 'start' | 'stop') => void;
}

export function UnifiedSidebar({
  page,
  collapsed,
  mobileMenuOpen,
  haltedAll,
  paperLabel = 'Chờ API',
  paperState = 'unavailable',
  demoLabel = 'Chờ API',
  demoState = 'unavailable',
  liveLabel = 'Chờ API',
  liveState = 'unavailable',
  activeForexEnv = 'forex_demo',
  forexAccounts,
  accountCapitals,
  onToggleCollapse,
  onCloseMobileMenu,
  onNavigate,
  onOpenControlModal,
}: UnifiedSidebarProps) {
  const paperCap = accountCapitals?.futures_paper;
  const demoCap = accountCapitals?.forex_demo;
  const liveCap = accountCapitals?.forex_live;

  const paperEquityText = formatAccountMoney(
    paperCap?.equity ?? paperCap?.balance,
    paperCap?.currency ?? 'USDT',
  );
  const demoEquityText = formatAccountMoney(
    demoCap?.equity ?? demoCap?.balance,
    demoCap?.currency ?? 'USD',
  );
  const liveEquityText = formatAccountMoney(
    liveCap?.equity ?? liveCap?.balance,
    liveCap?.currency ?? 'USD',
  );
  const demoAccountTag = forexAccounts?.forex_demo ?? demoCap?.account_id ?? null;
  const liveAccountTag = forexAccounts?.forex_live ?? liveCap?.account_id ?? null;
  return (
    <>
      {mobileMenuOpen && (
        <button
          type="button"
          className="fixed inset-0 z-40 bg-[var(--bg-backdrop)] md:hidden"
          aria-label="Đóng menu điều hướng"
          onClick={onCloseMobileMenu}
        />
      )}
      <aside
        aria-label="Điều hướng chính"
        className={`fixed inset-y-0 left-0 z-50 flex w-[248px] flex-col border-r border-border-base bg-surface-1 transition-[transform,width] duration-200 ease-out md:sticky md:top-0 md:z-20 md:h-dvh md:w-16 md:shrink-0 md:translate-x-0 lg:w-[var(--sidebar-w)] lg:in-[[data-sidebar=collapsed]]:w-16 ${
          mobileMenuOpen ? 'translate-x-0' : '-translate-x-full'
        }`}
      >
        <div className="flex h-full flex-col gap-3 overflow-y-auto p-3 md:items-center md:px-2 lg:items-stretch lg:p-3 lg:in-[[data-sidebar=collapsed]]:items-center lg:in-[[data-sidebar=collapsed]]:px-2">
          {/* Brand + Collapse toggle */}
          <div className="flex min-h-9 items-center justify-between gap-2 px-1 md:justify-center lg:justify-between lg:in-[[data-sidebar=collapsed]]:flex-col-reverse lg:in-[[data-sidebar=collapsed]]:gap-1.5">
            <a
              href="?page=overview"
              className="flex min-w-0 items-center gap-2 font-display text-base font-bold tracking-tight text-text-primary no-underline"
              onClick={(e) => {
                e.preventDefault();
                onNavigate('overview');
              }}
            >
              <span className="inline-flex size-7 shrink-0 items-center justify-center rounded-md border border-bull-border bg-bull-bg text-bull">
                <Activity size={16} aria-hidden="true" />
              </span>
              <span className="truncate md:hidden lg:inline lg:in-[[data-sidebar=collapsed]]:hidden">
                signal<span className="font-normal text-text-muted">desk</span>
              </span>
            </a>

            <button
              type="button"
              className="hidden size-7 shrink-0 items-center justify-center rounded border border-transparent text-text-muted transition-colors hover:bg-surface-2 hover:text-text-primary lg:inline-flex"
              aria-label={collapsed ? 'Mở rộng sidebar' : 'Thu gọn sidebar'}
              aria-expanded={!collapsed}
              title={collapsed ? 'Mở rộng sidebar' : 'Thu gọn sidebar'}
              onClick={onToggleCollapse}
            >
              {collapsed ? (
                <PanelLeftOpen size={15} aria-hidden="true" />
              ) : (
                <PanelLeftClose size={15} aria-hidden="true" />
              )}
            </button>

            <button
              type="button"
              className="inline-flex size-9 shrink-0 items-center justify-center rounded-md text-text-muted hover:bg-surface-2 hover:text-text-primary md:hidden"
              aria-label="Đóng menu"
              onClick={onCloseMobileMenu}
            >
              <X size={18} aria-hidden="true" />
            </button>
          </div>

          {/* Navigation groups */}
          <nav aria-label="Danh mục trang" className="flex flex-1 flex-col gap-0.5 overflow-y-auto">
            {SHELL_NAV_ENTRIES.map((entry, idx) => {
              if (entry.type === 'group') {
                return (
                  <div
                    key={`grp-${idx}`}
                    className="px-2 pt-3 pb-1 text-[11px] font-semibold tracking-wide text-text-muted md:hidden lg:block lg:in-[[data-sidebar=collapsed]]:hidden"
                  >
                    {entry.label}
                  </div>
                );
              }

              const Icon = NAV_ICONS[entry.id];
              const isActive = page === entry.id;
              const isRisk = entry.id === 'risk';
              const riskBadgeText = isRisk ? (haltedAll ? 'HALTED' : '4% trần') : null;

              return (
                <button
                  key={entry.id}
                  type="button"
                  aria-current={isActive ? 'page' : undefined}
                  aria-label={entry.label}
                  title={`${entry.label} (Phím ${entry.shortcut})`}
                  onClick={() => onNavigate(entry.id)}
                  className={`flex min-h-[38px] w-full items-center gap-2 rounded-md border px-2.5 py-1.5 text-left text-[13px] font-medium transition-colors md:justify-center md:p-2 lg:justify-start lg:px-2.5 lg:py-1.5 lg:in-[[data-sidebar=collapsed]]:justify-center lg:in-[[data-sidebar=collapsed]]:p-2 ${
                    isActive
                      ? 'border-bull-border bg-bull-bg font-semibold text-bull'
                      : 'border-transparent bg-transparent text-text-secondary hover:bg-surface-2 hover:text-text-primary'
                  }`}
                >
                  <Icon size={16} className="shrink-0" aria-hidden="true" />
                  <span className="flex-1 truncate md:hidden lg:inline lg:in-[[data-sidebar=collapsed]]:hidden">
                    {entry.label}
                  </span>
                  {riskBadgeText && (
                    <span
                      className={`shrink-0 rounded-full border px-1.5 py-0.5 font-mono text-[11px] font-semibold md:hidden lg:inline-flex lg:in-[[data-sidebar=collapsed]]:hidden ${
                        haltedAll
                          ? 'border-bear-border bg-bear-bg text-bear'
                          : 'border-border-base bg-surface-3 text-text-secondary'
                      }`}
                    >
                      {riskBadgeText}
                    </span>
                  )}
                </button>
              );
            })}
          </nav>

          {/* Environment Summary Footer — Live reflects real /api/controls state & capital */}
          <div className="border-t border-border-subtle pt-3 md:hidden lg:block lg:in-[[data-sidebar=collapsed]]:hidden">
            <div className="flex flex-col gap-1.5">
              <button
                type="button"
                onClick={() => {
                  if (onOpenControlModal) {
                    onOpenControlModal('futures_paper', paperState === 'running' ? 'stop' : 'start');
                  } else {
                    onNavigate('risk');
                  }
                }}
                title="Bấm để Bật / Dừng Futures Paper"
                className="flex w-full items-center justify-between gap-2 rounded border border-border-subtle bg-surface-2 px-2 py-1.5 text-left text-[11px] transition-colors hover:border-border-base hover:bg-surface-3"
              >
                <div className="min-w-0">
                  <div className="truncate font-medium text-text-primary">Futures Paper</div>
                  <div
                    className={`truncate text-[10px] ${
                      paperState === 'running'
                        ? 'text-bull'
                        : paperState === 'manage_only'
                          ? 'text-[var(--warn-text)]'
                          : 'text-text-muted'
                    }`}
                  >
                    ● {paperLabel}
                  </div>
                </div>
                <strong className="shrink-0 font-mono text-[11px] font-semibold text-text-primary tabular-nums">
                  {paperEquityText}
                </strong>
              </button>

              <button
                type="button"
                onClick={() => {
                  if (onOpenControlModal) {
                    onOpenControlModal('forex_demo', demoState === 'running' ? 'stop' : 'start');
                  } else {
                    onNavigate('risk');
                  }
                }}
                title={
                  demoAccountTag
                    ? `Forex Demo (#${demoAccountTag}) · Bấm để Bật / Dừng (tự động tắt Live)`
                    : 'Bấm để Bật / Dừng Forex Demo (tự động tắt Live)'
                }
                className={`flex w-full items-center justify-between gap-2 rounded border px-2 py-1.5 text-left text-[11px] transition-colors ${
                  activeForexEnv === 'forex_demo'
                    ? 'border-[var(--env-demo-border)] bg-surface-3'
                    : 'border-border-subtle bg-surface-2 hover:border-border-base hover:bg-surface-3'
                }`}
              >
                <div className="min-w-0">
                  <div className="truncate font-medium text-text-primary">Forex Demo</div>
                  <div
                    className={`truncate text-[10px] ${
                      demoState === 'running'
                        ? 'text-bull'
                        : demoState === 'manage_only'
                          ? 'text-[var(--warn-text)]'
                          : 'text-[var(--env-demo-fg)]'
                    }`}
                  >
                    {demoState === 'running' ? '● ' : '○ '}
                    {demoLabel}
                  </div>
                </div>
                <strong className="shrink-0 font-mono text-[11px] font-semibold text-text-primary tabular-nums">
                  {demoEquityText}
                </strong>
              </button>

              <button
                type="button"
                onClick={() => {
                  if (onOpenControlModal) {
                    onOpenControlModal('forex_live', liveState === 'running' ? 'stop' : 'start');
                  } else {
                    onNavigate('risk');
                  }
                }}
                title={
                  liveAccountTag
                    ? `Forex Live (#${liveAccountTag}) · Bấm để Bật / Dừng (tự động tắt Demo)`
                    : 'Bấm để Bật / Dừng Forex Live (tự động tắt Demo)'
                }
                className={`flex w-full items-center justify-between gap-2 rounded border px-2 py-1.5 text-left text-[11px] transition-colors ${
                  activeForexEnv === 'forex_live'
                    ? 'border-bear-border bg-surface-3'
                    : 'border-border-subtle bg-surface-2 hover:border-border-base hover:bg-surface-3'
                }`}
              >
                <div className="min-w-0">
                  <div className="truncate font-medium text-text-primary">Forex Live</div>
                  <div
                    className={`truncate text-[10px] ${
                      liveState === 'running'
                        ? 'text-[var(--bear-text)]'
                        : liveState === 'manage_only'
                          ? 'text-[var(--warn-text)]'
                          : 'text-text-muted'
                    }`}
                  >
                    ● {liveLabel}
                  </div>
                </div>
                <strong className="shrink-0 font-mono text-[11px] font-semibold text-text-primary tabular-nums">
                  {liveEquityText}
                </strong>
              </button>
            </div>
          </div>
        </div>
      </aside>
    </>
  );
}
