import { useCallback, useEffect, useState } from 'react';
import { AppShell } from './components/shell/AppShell';
import {
  fetchRuntimeControls,
  getRuntimeControlDisplay,
  type RuntimeControlItem,
} from './lib/c7-api';
import { useShellRoute } from './lib/shell-router';
import { ShellPageContent } from './pages/ShellPages';
import type { ObservationChartSnapshot } from './components/MtfObservationChart';
import type { ForexMarketSession } from './lib/forex-labels';

interface Workspace {
  id: string;
  name: string;
  venue: string;
  symbol: string;
  execution_enabled: boolean;
}

interface FrameSummary {
  timeframe: string;
  bars_per_side: number;
  first_candle: number | null;
  last_candle: number | null;
  last_sync: string | null;
  remaining_intervals: number | null;
  worker_online: boolean;
  error: string | null;
  retry_at?: string | null;
}

export interface ForexDashboard {
  workspace: Workspace;
  account_mode?: 'real' | 'demo';
  execution_enabled?: boolean;
  market_session?: ForexMarketSession;
  instrument?: {
    profile: {
      contract_size: string;
      point_digits: number;
      quote_to_account_loss: string;
      quote_to_account_gain: string;
      account_leverage?: string;
      margin_percent?: string;
      calc_mode?: string;
    } | null;
  };
  market: {
    status: string;
    message: string;
    bars?: number;
    last_sync?: string | null;
    worker_online?: boolean;
  };
  observation: {
    status: string;
    message: string;
    catch_up?: {
      pending_bars: number;
      last_processed_candle: number | null;
      latest_closed_candle: number | null;
    };
    snapshot?:
      | (Partial<ObservationChartSnapshot> & {
          available_at: number;
        })
      | null;
    recent?: (Partial<ObservationChartSnapshot> & {
      candle_time: number;
      status: string;
      reason: string;
    })[];
    quality?: {
      status: string;
      message: string;
      frames: {
        timeframe: string;
        paired_bars: number;
        gap_count: number;
        invalid_bars: number;
        unpaired_bars: number;
        crossed_bars: number;
        close_spread_mean: number | null;
        close_spread_max: number | null;
      }[];
    };
  };
  frames?: FrameSummary[];
}

export default function App() {
  const [route, setShellRoute] = useShellRoute();
  const [apiConnected, setApiConnected] = useState(false);
  const [haltModalOpen, setHaltModalOpen] = useState(false);
  const [haltedAll, setHaltedAll] = useState(false);
  const [controls, setControls] = useState<RuntimeControlItem[]>([]);
  const [controlsLoading, setControlsLoading] = useState(true);
  const [controlsError, setControlsError] = useState<string | null>(null);

  const loadControls = useCallback(async () => {
    setControlsLoading(true);
    try {
      const data = await fetchRuntimeControls();
      setControls(data.controls ?? []);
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
    <AppShell
      page={route.page}
      symbol={route.symbol}
      envFilter={route.env}
      apiConnected={apiConnected}
      paperLabel={paperDisplay.shortLabel}
      demoLabel={demoDisplay.shortLabel}
      liveLabel={liveDisplay.shortLabel}
      liveState={liveDisplay.state}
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
        controlsLoading={controlsLoading}
        controlsError={controlsError}
        onRefreshControls={loadControls}
        onNavigate={(page) => setShellRoute({ page })}
        onSelectPair={(pair) => setShellRoute({ page: 'chart', symbol: pair.symbol })}
        onOpenHaltModal={() => setHaltModalOpen(true)}
      />
    </AppShell>
  );
}
