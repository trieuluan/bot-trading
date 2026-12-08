import { useEffect, useState } from 'react';
import { AppShell } from './components/shell/AppShell';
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

  useEffect(() => {
    let cancelled = false;
    fetch('/api/workspaces')
      .then((res) => {
        if (!cancelled) setApiConnected(res.ok);
      })
      .catch(() => {
        if (!cancelled) setApiConnected(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <AppShell
      page={route.page}
      symbol={route.symbol}
      envFilter={route.env}
      apiConnected={apiConnected}
      paperLabel={apiConnected ? 'Đã kết nối' : 'Chờ API'}
      demoLabel={apiConnected ? 'Đã kết nối' : 'Chờ API'}
      haltModalOpen={haltModalOpen}
      onHaltModalOpenChange={setHaltModalOpen}
      haltedAll={haltedAll}
      onHaltedChange={setHaltedAll}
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
        onNavigate={(page) => setShellRoute({ page })}
        onSelectPair={(pair) => setShellRoute({ page: 'chart', symbol: pair.symbol })}
        onOpenHaltModal={() => setHaltModalOpen(true)}
      />
    </AppShell>
  );
}
