import type { EnvMode, UnifiedPair } from '../lib/shell-config';

export type EvalState = 'ready' | 'no_signal' | 'unavailable' | 'invalid' | 'blocked';

export type StrategyId =
  | 'donchian_ts_momentum'
  | 'ema_pullback'
  | 'bb_squeeze_breakout';

export type BrainTimeframe = 'H4' | 'D1';

export type BrainDataMode = 'live' | 'demo_preview';

export type DiagnosticUiState =
  | 'normal'
  | 'loading'
  | 'empty'
  | 'error'
  | 'unavailable'
  | 'stale';

export interface StrategyMeta {
  id: StrategyId;
  name: string;
  shortName: string;
  version: string;
  configHash: string;
  timeframes: BrainTimeframe[];
  paramsSummary: string;
  requires: string[];
  exitRuleLabel: string;
}

export interface ChecklistBlock {
  id: string;
  passed: boolean | null;
  observed: string;
  expected: string;
  reason: string;
  as_of: string;
}

export interface EvaluationTraceItem {
  evaluation_id: string;
  as_of: string;
  strategy: StrategyId;
  strategy_version: string;
  config_hash: string;
  state: EvalState;
  blocked_reason: string | null;
  order_id: number | string | null;
}

export interface StrategyEvaluation {
  strategyId: StrategyId;
  timeframe: BrainTimeframe;
  state: EvalState;
  side: 'long' | 'short' | null;
  signalLabel: string;
  entry: number | null;
  stop: number | null;
  target: number | null;
  exitChannelLevel: number | null;
  exitChannelLabel: string | null;
  size: number | null;
  sizeUnit: string;
  checklist: ChecklistBlock[];
  traces: EvaluationTraceItem[];
  summary: string;
  blockedReason: string | null;
}

export interface PairBrainOverview {
  pair: UnifiedPair;
  price: number | null;
  change24hPct: number | null;
  spread: number | null;
  fundingRate: number | null;
  primaryStrategyId: StrategyId;
  primaryTimeframe: BrainTimeframe;
  evalState: EvalState;
  signalLabel: string;
  summaryText: string;
  riskUsedPct: number | null;
  riskCapPct: number;
  orderRiskPct: number;
  pendingOrderId: number | string | null;
  evaluations: Record<StrategyId, StrategyEvaluation>;
  isIllustrative: boolean;
}

export interface UnifiedOrderRow {
  id: string;
  source: string;
  ticket: string | null;
  symbol: string | null;
  market: 'futures' | 'forex' | string | null;
  environment: EnvMode | 'live' | string | null;
  side: 'long' | 'short' | string | null;
  status: string | null;
  strategy: string | null;
  entry: number | null;
  exit: number | null;
  stop: number | null;
  target: number | null;
  size: number | null;
  fee: number | null;
  funding: number | null;
  slippage: number | null;
  net_pnl: number | null;
  r_multiple: number | null;
  opened_at: number | null;
  closed_at: number | null;
  reason: string | null;
}

export interface PortfolioAccountSummary {
  environment: EnvMode | 'live';
  account: string;
  currency: string | null;
  balance: number | null;
  equity: number | null;
  closed_trades: number;
  realized_pnl: number | null;
  max_drawdown: number | null;
}

export interface UnavailableField {
  value: unknown;
  status: 'unavailable' | 'observed';
  source: string;
  reason: string;
  as_of?: number;
}
