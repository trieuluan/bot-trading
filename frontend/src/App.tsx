import { useCallback, useEffect, useState } from 'react';
import { AppShell } from './components/shell/AppShell';
import { TimezoneProvider } from './lib/timezone-context';
import {
  fetchRuntimeControls,
  getRuntimeControlDisplay,
  type AccountCapitalsMap,
  type ForexAccountsMap,
  type RuntimeControlItem,
} from './lib/c7-api';
import { useShellRoute } from './lib/shell-router';
import { ShellPageContent } from './pages/ShellPages';

export default function App() {
  const [route, setShellRoute] = useShellRoute();
  const [apiConnected, setApiConnected] = useState(false);
  const [haltModalOpen, setHaltModalOpen] = useState(false);
  const [haltedAll, setHaltedAll] = useState(false);
  const [controls, setControls] = useState<RuntimeControlItem[]>([]);
  const [activeForexEnv, setActiveForexEnv] = useState<'forex_demo' | 'forex_live'>('forex_demo');
  const [forexAccounts, setForexAccounts] = useState<ForexAccountsMap>({});
  const [accountCapitals, setAccountCapitals] = useState<AccountCapitalsMap>({});
  const [controlsLoading, setControlsLoading] = useState(true);
  const [controlsError, setControlsError] = useState<string | null>(null);

  const loadControls = useCallback(async () => {
    setControlsLoading(true);
    try {
      const data = await fetchRuntimeControls();
      setControls(data.controls ?? []);
      if (data.active_forex_environment) {
        setActiveForexEnv(data.active_forex_environment);
      }
      if (data.forex_accounts) {
        setForexAccounts(data.forex_accounts);
      }
      if (data.account_capitals) {
        setAccountCapitals(data.account_capitals);
      }
      setControlsError(null);
      if (typeof data.halt?.latched === 'boolean') {
        setHaltedAll(data.halt.latched);
      }
    } catch (err) {
      setControlsError(err instanceof Error ? err.message : 'Không tải được /api/controls');
    } finally {
      setControlsLoading(false);
    }
  }, []);

  // Stable identity: AppShell's /api/risk/status effect depends on this callback.
  // An inline arrow re-fires that effect every render → infinite fetch/re-render loop.
  const handleHaltedChange = useCallback(
    (nextHalted: boolean) => {
      setHaltedAll(nextHalted);
      void loadControls();
    },
    [loadControls],
  );

  useEffect(() => {
    let cancelled = false;
    fetch('/api/workspaces')
      .then((res) => {
        if (!cancelled) setApiConnected(res.ok);
      })
      .catch(() => {
        if (!cancelled) setApiConnected(false);
      });
    void loadControls();
    return () => {
      cancelled = true;
    };
  }, [loadControls]);

  const controlMap = new Map(controls.map((c) => [c.environment, c]));
  const paperDisplay = getRuntimeControlDisplay(
    controlMap.get('futures_paper'),
    haltedAll,
    controlsError,
  );
  const demoDisplay = getRuntimeControlDisplay(
    controlMap.get('forex_demo'),
    haltedAll,
    controlsError,
  );
  const liveDisplay = getRuntimeControlDisplay(
    controlMap.get('forex_live'),
    haltedAll,
    controlsError,
  );

  return (
    <TimezoneProvider>
      <AppShell
        page={route.page}
        symbol={route.symbol}
        envFilter={route.env}
        apiConnected={apiConnected}
        paperLabel={paperDisplay.shortLabel}
        paperState={paperDisplay.state}
        demoLabel={demoDisplay.shortLabel}
        demoState={demoDisplay.state}
        liveLabel={liveDisplay.shortLabel}
        liveState={liveDisplay.state}
        activeForexEnv={activeForexEnv}
        controls={controls}
        forexAccounts={forexAccounts}
        accountCapitals={accountCapitals}
        onRefreshControls={loadControls}
        haltModalOpen={haltModalOpen}
        onHaltModalOpenChange={setHaltModalOpen}
        haltedAll={haltedAll}
        onHaltedChange={handleHaltedChange}
        onNavigate={(page) => setShellRoute({ page })}
        onSelectPair={(pair) => setShellRoute({ page: 'chart', symbol: pair.symbol })}
        onChangeEnvFilter={(env) => setShellRoute({ env })}
      >
        <ShellPageContent
          page={route.page}
          symbol={route.symbol}
          envFilter={route.env}
          haltedAll={haltedAll}
          apiConnected={apiConnected}
          controls={controls}
          activeForexEnv={activeForexEnv}
          forexAccounts={forexAccounts}
          accountCapitals={accountCapitals}
          controlsLoading={controlsLoading}
          controlsError={controlsError}
          onRefreshControls={loadControls}
          onNavigate={(page) => setShellRoute({ page })}
          onNavigateOrdersEnv={(env) => setShellRoute({ page: 'orders', env })}
          onSelectPair={(pair) => setShellRoute({ page: 'chart', symbol: pair.symbol })}
          onOpenHaltModal={() => setHaltModalOpen(true)}
        />
      </AppShell>
    </TimezoneProvider>
  );
}
