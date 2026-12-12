import { useEffect, useState, type ReactNode } from 'react';
import { flushSync } from 'react-dom';
import { toggleThemeWithCircleReveal } from '../../lib/theme-reveal';
import type {
  AccountCapitalsMap,
  ForexAccountsMap,
  RuntimeControlItem,
  RuntimeDisplayState,
  RuntimeEnvId,
} from '../../lib/c7-api';
import type { EnvFilter, ShellPageId, UnifiedPair } from '../../lib/shell-config';
import { CommandPaletteModal } from './CommandPaletteModal';
import { EnvironmentControlModal } from './EnvironmentControlModal';
import { GlobalTopbar } from './GlobalTopbar';
import { HaltConfirmModal } from './HaltConfirmModal';
import { MobileBottomNav } from './MobileBottomNav';
import { UnifiedSidebar } from './UnifiedSidebar';

interface AppShellProps {
  page: ShellPageId;
  symbol: string;
  envFilter: EnvFilter;
  apiConnected: boolean;
  paperLabel?: string;
  paperState?: RuntimeDisplayState;
  demoLabel?: string;
  demoState?: RuntimeDisplayState;
  liveLabel?: string;
  liveState?: RuntimeDisplayState;
  activeForexEnv?: 'forex_demo' | 'forex_live';
  controls?: RuntimeControlItem[];
  forexAccounts?: ForexAccountsMap;
  accountCapitals?: AccountCapitalsMap;
  onRefreshControls?: () => Promise<void> | void;
  onNavigate: (page: ShellPageId) => void;
  onSelectPair: (pair: UnifiedPair) => void;
  onChangeEnvFilter: (env: EnvFilter) => void;
  haltModalOpen?: boolean;
  onHaltModalOpenChange?: (open: boolean) => void;
  haltedAll?: boolean;
  onHaltedChange?: (halted: boolean) => void;
  children: ReactNode;
}

const PAGE_SHORTCUTS: Record<string, ShellPageId> = {
  '1': 'overview',
  '2': 'chart',
  '3': 'brain',
  '4': 'orders',
  '5': 'analytics',
  '6': 'strategies',
  '7': 'risk',
  '8': 'data',
  '9': 'system',
  u: 'states',
  '0': 'login',
};

export function AppShell({
  page,
  symbol,
  envFilter,
  apiConnected,
  paperLabel,
  paperState,
  demoLabel,
  demoState,
  liveLabel,
  liveState,
  activeForexEnv,
  controls,
  forexAccounts,
  accountCapitals,
  onRefreshControls,
  onNavigate,
  onSelectPair,
  onChangeEnvFilter,
  haltModalOpen: controlledHaltOpen,
  onHaltModalOpenChange,
  haltedAll: controlledHalted,
  onHaltedChange,
  children,
}: AppShellProps) {
  const [collapsed, setCollapsed] = useState<boolean>(() => {
    try {
      return localStorage.getItem('sd_sidebar_collapsed') === 'true';
    } catch {
      return false;
    }
  });

  const [theme, setTheme] = useState<'dark' | 'light'>(() => {
    try {
      const saved = localStorage.getItem('sd_theme');
      return saved === 'light' ? 'light' : 'dark';
    } catch {
      return 'dark';
    }
  });

  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [cmdkOpen, setCmdkOpen] = useState(false);
  const [controlModalEnv, setControlModalEnv] = useState<RuntimeEnvId | null>(null);
  const [controlModalAction, setControlModalAction] = useState<'start' | 'stop'>('start');
  const [internalHaltOpen, setInternalHaltOpen] = useState(false);
  const [internalHalted, setInternalHalted] = useState(false);

  const haltOpen = controlledHaltOpen ?? internalHaltOpen;
  const setHaltOpen = onHaltModalOpenChange ?? setInternalHaltOpen;
  const haltedAll = controlledHalted ?? internalHalted;
  const setHaltedAll = onHaltedChange ?? setInternalHalted;

  useEffect(() => {
    document.documentElement.dataset.sidebar = collapsed ? 'collapsed' : 'open';
    try {
      localStorage.setItem('sd_sidebar_collapsed', collapsed ? 'true' : 'false');
    } catch {
      // ignore storage errors
    }
  }, [collapsed]);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem('sd_theme', theme);
    } catch {
      // ignore storage errors
    }
  }, [theme]);

  useEffect(() => {
    let cancelled = false;
    fetch('/api/risk/status')
      .then(async (res) => {
        if (!res.ok) return;
        const data = (await res.json()) as {
          halted_all?: boolean;
          halted?: boolean;
          halt_latch?: { value?: unknown };
        };
        if (!cancelled) {
          const latchHalted =
            typeof data.halt_latch?.value === 'boolean' ? data.halt_latch.value : false;
          setHaltedAll(Boolean(data.halted_all ?? data.halted ?? latchHalted));
        }
      })
      .catch(() => {
        // C3 not deployed yet: keep haltedAll false (never show false HALT badge)
      });
    return () => {
      cancelled = true;
    };
  }, [setHaltedAll]);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setCmdkOpen((prev) => !prev);
        return;
      }

      if (e.key === 'Escape') {
        setCmdkOpen(false);
        setHaltOpen(false);
        setMobileMenuOpen(false);
        return;
      }

      if (cmdkOpen || haltOpen || controlModalEnv !== null) return;

      const target = e.target as HTMLElement | null;
      const tag = target?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target?.isContentEditable) {
        return;
      }

      const key = e.key.toLowerCase();
      if (key === 't' && !e.metaKey && !e.ctrlKey && !e.altKey) {
        setTheme((prev) => (prev === 'dark' ? 'light' : 'dark'));
        return;
      }

      const nextPage = PAGE_SHORTCUTS[key];
      if (nextPage && !e.metaKey && !e.ctrlKey && !e.altKey) {
        onNavigate(nextPage);
      }
    }

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [cmdkOpen, haltOpen, onNavigate, setHaltOpen]);

  function handleOpenControlModal(env: RuntimeEnvId, action: 'start' | 'stop') {
    setMobileMenuOpen(false);
    setControlModalEnv(env);
    setControlModalAction(action);
  }

  function handleNavigate(nextPage: ShellPageId) {
    setMobileMenuOpen(false);
    onNavigate(nextPage);
  }

  return (
    <div className="flex min-h-dvh bg-canvas text-text-primary">
      <UnifiedSidebar
        page={page}
        collapsed={collapsed}
        mobileMenuOpen={mobileMenuOpen}
        haltedAll={haltedAll}
        paperLabel={paperLabel}
        paperState={paperState}
        demoLabel={demoLabel}
        demoState={demoState}
        liveLabel={liveLabel}
        liveState={liveState}
        activeForexEnv={activeForexEnv}
        forexAccounts={forexAccounts}
        accountCapitals={accountCapitals}
        onToggleCollapse={() => setCollapsed((prev) => !prev)}
        onCloseMobileMenu={() => setMobileMenuOpen(false)}
        onNavigate={handleNavigate}
        onOpenControlModal={handleOpenControlModal}
      />

      <div className="flex min-w-0 flex-1 flex-col pb-[calc(var(--mobile-nav-h)+max(12px,env(safe-area-inset-bottom)))] md:pb-0">
        <GlobalTopbar
          page={page}
          symbol={symbol}
          envFilter={envFilter}
          theme={theme}
          haltedAll={haltedAll}
          apiConnected={apiConnected}
          activeForexEnv={activeForexEnv}
          paperLabel={paperLabel}
          paperState={paperState}
          demoLabel={demoLabel}
          demoState={demoState}
          liveLabel={liveLabel}
          liveState={liveState}
          accountCapitals={accountCapitals}
          onOpenMobileMenu={() => setMobileMenuOpen(true)}
          onOpenCmdk={() => setCmdkOpen(true)}
          onChangeEnvFilter={onChangeEnvFilter}
          onToggleTheme={(triggerEl) =>
            toggleThemeWithCircleReveal(triggerEl, () => {
              flushSync(() => {
                setTheme((prev) => (prev === 'dark' ? 'light' : 'dark'));
              });
            })
          }
          onOpenHaltModal={() => setHaltOpen(true)}
          onOpenRiskPage={() => handleNavigate('risk')}
          onOpenControlModal={handleOpenControlModal}
        />

        <main
          id="main-content"
          className="mx-auto flex w-full max-w-[1600px] min-w-0 flex-1 flex-col gap-4 p-3 sm:p-4 lg:p-5"
        >
          {children}
        </main>
      </div>

      <MobileBottomNav page={page} onNavigate={handleNavigate} />

      <CommandPaletteModal
        open={cmdkOpen}
        onClose={() => setCmdkOpen(false)}
        onSelectPair={(pair) => {
          setCmdkOpen(false);
          onSelectPair(pair);
        }}
      />

      <HaltConfirmModal
        open={haltOpen}
        haltedAll={haltedAll}
        onClose={() => setHaltOpen(false)}
        onHalted={(nextHalted) => setHaltedAll(nextHalted)}
      />

      <EnvironmentControlModal
        open={controlModalEnv !== null}
        environment={controlModalEnv}
        action={controlModalAction}
        haltedAll={haltedAll}
        controls={controls}
        forexAccounts={forexAccounts}
        onClose={() => setControlModalEnv(null)}
        onCompleted={async () => {
          await onRefreshControls?.();
        }}
      />
    </div>
  );
}
