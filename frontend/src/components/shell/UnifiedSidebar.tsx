import {
  Activity,
  Brain,
  CandlestickChart,
  ChevronDown,
  ChevronRight,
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
import { useState } from 'react';
import {
  formatAccountMoney,
  type AccountCapitalsMap,
  type ForexAccountsMap,
  type RuntimeDisplayState,
  type RuntimeEnvId,
} from '../../lib/c7-api';
import { SHELL_NAV_ENTRIES, type ShellPageId } from '../../lib/shell-config';
import { useTimezone } from '../../lib/timezone-context';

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
  const [expandedWallet, setExpandedWallet] = useState<RuntimeEnvId | null>(null);
  const { mode: tzMode, setMode: setTzMode, browserIanaTimeZone, localOffsetLabel } = useTimezone();
  const paperCap = accountCapitals?.futures_paper;
  const demoCap = accountCapitals?.forex_demo;
  const liveCap = accountCapitals?.forex_live;

  const formatCompactDelta = (val: number, ccy: string): string => {
    const sign = val > 0 ? '+' : val < 0 ? '-' : '';
    const abs = Math.abs(val).toLocaleString('en-US', {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
    return ccy.toUpperCase() === 'USD' ? `${sign}$${abs}` : `${sign}${abs}`;
  };

  const formatPnlSubline = (
    cap: typeof paperCap,
    ccy: string,
  ): { text: string; fullTitle: string; toneClass: string; details: string | null } => {
    const pnl =
      typeof cap?.unrealized_pnl === 'number' && Number.isFinite(cap.unrealized_pnl)
        ? cap.unrealized_pnl
        : null;
    const base =
      typeof cap?.balance === 'number' && cap.balance > 0
        ? cap.balance
        : typeof cap?.equity === 'number' && cap.equity > 0
          ? cap.equity
          : null;
    const pct = pnl !== null && base !== null ? (pnl / base) * 100 : null;
    const openCnt = cap?.open_positions ?? 0;

    let text = `${ccy.toUpperCase() === 'USD' ? '$0.00' : '0.00'} · 0 lệnh`;
    let fullTitle = `PnL toàn ví: ${formatAccountMoney(0, ccy)} · 0 lệnh mở`;
    let toneClass = 'text-text-muted';
    if (pnl !== null && (openCnt > 0 || Math.abs(pnl) >= 0.005)) {
      const compactPct = pct !== null ? ` (${pct > 0 ? '+' : ''}${pct.toFixed(1)}%)` : '';
      const fullPct = pct !== null ? ` (${pct > 0 ? '+' : ''}${pct.toFixed(2)}%)` : '';
      text = `${formatCompactDelta(pnl, ccy)}${compactPct}`;
      fullTitle = `PnL toàn ví: ${formatAccountMoney(pnl, ccy, { signed: true })}${fullPct}`;
      toneClass = pnl >= 0 ? 'text-bull' : 'text-[var(--bear-text)]';
    } else if (openCnt > 0) {
      text = `${openCnt} lệnh mở`;
      fullTitle = `${openCnt} lệnh đang mở`;
      toneClass = 'text-text-secondary';
    }

    const balTxt = formatAccountMoney(cap?.balance, ccy);
    const marginTxt = formatAccountMoney(cap?.used_margin, ccy);
    const freeTxt = formatAccountMoney(cap?.free_margin, ccy);
    const details =
      cap && (cap.balance !== null || cap.used_margin !== null || cap.free_margin !== null)
        ? `Số dư ${balTxt} · Ký quỹ ${marginTxt} · Khả dụng ${freeTxt}`
        : null;
    return { text, fullTitle, toneClass, details };
  };

  const paperSub = formatPnlSubline(paperCap, paperCap?.currency ?? 'USDT');
  const demoSub = formatPnlSubline(demoCap, demoCap?.currency ?? 'USD');
  const liveSub = formatPnlSubline(liveCap, liveCap?.currency ?? 'USD');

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

          {/* Mobile Drawer Timezone Selector */}
          <div className="mb-2 rounded-lg border border-border-base bg-surface-2 p-2.5 md:hidden">
            <div className="mb-1.5 text-[11px] font-semibold text-text-primary">
              Múi giờ hiển thị toàn web
            </div>
            <div role="radiogroup" aria-label="Múi giờ hiển thị trên di động" className="grid grid-cols-2 gap-1">
              <button
                type="button"
                role="radio"
                aria-checked={tzMode === 'utc'}
                onClick={() => setTzMode('utc')}
                className={`min-h-[36px] rounded border px-2 font-mono text-[11px] font-semibold transition-colors ${
                  tzMode === 'utc'
                    ? 'border-border-active bg-surface-3 text-text-primary'
                    : 'border-transparent bg-surface-1 text-text-muted hover:text-text-primary'
                }`}
              >
                UTC
              </button>
              <button
                type="button"
                role="radio"
                aria-checked={tzMode === 'local'}
                onClick={() => setTzMode('local')}
                className={`min-h-[36px] rounded border px-2 font-mono text-[11px] font-semibold transition-colors ${
                  tzMode === 'local'
                    ? 'border-[var(--info-border)] bg-[var(--info-bg)] text-[var(--info-text)]'
                    : 'border-transparent bg-surface-1 text-text-muted hover:text-text-primary'
                }`}
              >
                Giờ máy ({localOffsetLabel})
              </button>
            </div>
            <div className="mt-1.5 font-mono text-[10px] text-text-muted">
              IANA: {browserIanaTimeZone} · {localOffsetLabel}
            </div>
          </div>

          {/* Environment Summary Footer — Live reflects real /api/controls state & capital */}
          <div className="border-t border-border-subtle pt-3 md:hidden lg:block lg:in-[[data-sidebar=collapsed]]:hidden">
            <div className="flex flex-col gap-1.5">
              {[
                {
                  id: 'futures_paper' as RuntimeEnvId,
                  name: 'Futures Paper',
                  state: paperState,
                  label: paperLabel,
                  equityText: paperEquityText,
                  sub: paperSub,
                  activeHighlight: false,
                  liveBorder: false,
                  title: 'Bấm để Bật / Dừng Futures Paper',
                  dot: '● ',
                },
                {
                  id: 'forex_demo' as RuntimeEnvId,
                  name: 'Forex Demo',
                  state: demoState,
                  label: demoLabel,
                  equityText: demoEquityText,
                  sub: demoSub,
                  activeHighlight: activeForexEnv === 'forex_demo',
                  liveBorder: false,
                  title: demoAccountTag
                    ? `Forex Demo (#${demoAccountTag}) · Bấm để Bật / Dừng (tự động tắt Live)`
                    : 'Bấm để Bật / Dừng Forex Demo (tự động tắt Live)',
                  dot: demoState === 'running' ? '● ' : '○ ',
                },
                {
                  id: 'forex_live' as RuntimeEnvId,
                  name: 'Forex Live',
                  state: liveState,
                  label: liveLabel,
                  equityText: liveEquityText,
                  sub: liveSub,
                  activeHighlight: activeForexEnv === 'forex_live',
                  liveBorder: true,
                  title: liveAccountTag
                    ? `Forex Live (#${liveAccountTag}) · Bấm để Bật / Dừng (tự động tắt Demo)`
                    : 'Bấm để Bật / Dừng Forex Live (tự động tắt Demo)',
                  dot: '● ',
                },
              ].map((item) => {
                const isDetailsOpen = expandedWallet === item.id;
                const statusColor =
                  item.id === 'forex_live'
                    ? item.state === 'running'
                      ? 'text-[var(--bear-text)]'
                      : item.state === 'manage_only'
                        ? 'text-[var(--warn-text)]'
                        : 'text-text-muted'
                    : item.state === 'running'
                      ? 'text-bull'
                      : item.state === 'manage_only'
                        ? 'text-[var(--warn-text)]'
                        : item.id === 'forex_demo'
                          ? 'text-[var(--env-demo-fg)]'
                          : 'text-text-muted';

                return (
                  <div
                    key={item.id}
                    className={`rounded border px-2 py-1.5 transition-colors ${
                      item.activeHighlight
                        ? item.liveBorder
                          ? 'border-bear-border bg-surface-3'
                          : 'border-[var(--env-demo-border)] bg-surface-3'
                        : 'border-border-subtle bg-surface-2 hover:border-border-base'
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => {
                        if (onOpenControlModal) {
                          onOpenControlModal(item.id, item.state === 'running' ? 'stop' : 'start');
                        } else {
                          onNavigate('risk');
                        }
                      }}
                      title={`${item.title} · ${item.sub.fullTitle}`}
                      className="flex w-full flex-col gap-0.5 text-left text-xs"
                    >
                      <div className="flex w-full items-center justify-between gap-2">
                        <span className="whitespace-nowrap font-medium text-text-primary">
                          {item.name}
                        </span>
                        <span className="shrink-0 font-mono text-xs font-semibold text-text-primary tabular-nums">
                          {item.equityText}
                        </span>
                      </div>
                      <div className="flex w-full items-center justify-between gap-1.5">
                        <span className={`truncate text-xs ${statusColor}`}>
                          {item.dot}
                          {item.label}
                        </span>
                        <span
                          className={`shrink-0 font-mono text-xs tabular-nums ${item.sub.toneClass}`}
                        >
                          {item.sub.text}
                        </span>
                      </div>
                    </button>

                    {item.sub.details && (
                      <div className="mt-1 border-t border-border-subtle/70 pt-1">
                        <button
                          type="button"
                          onClick={() =>
                            setExpandedWallet((cur) => (cur === item.id ? null : item.id))
                          }
                          className="flex w-full items-center justify-between gap-1 text-left font-mono text-xs text-text-muted hover:text-text-primary"
                        >
                          <span className="truncate">
                            {isDetailsOpen ? item.sub.details : 'Số dư · Ký quỹ · Khả dụng'}
                          </span>
                          {isDetailsOpen ? (
                            <ChevronDown size={12} className="shrink-0" />
                          ) : (
                            <ChevronRight size={12} className="shrink-0" />
                          )}
                        </button>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </aside>
    </>
  );
}
