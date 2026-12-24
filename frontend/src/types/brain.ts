import type { EnvMode, UnifiedPair } from '../lib/shell-config';

export type EvalState = 'ready' | 'no_signal' | 'unavailable' | 'invalid' | 'blocked';

export type StrategyId =
  'donchian_ts_momentum' | 'ema_pullback' | 'bb_squeeze_breakout' | 'rsi2_mean_reversion';

export interface BrainSensorSnapshot {
  atr?: number | null;
  atr_regime?: string | null;
  er_h4?: number | null;
  bandwidth?: number | null;
  cost_to_risk?: number | null;
  funding?: number | null;
  currency_strength?: number | null;
  utc_session?: string | null;
  btc_correlation?: number | null;
  macro_safe?: number | null;
  candle_quality?: number | null;
  structure_quality?: number | null;
  confluence_quality?: number | null;
  setup_quality_q?: number | null;
}

export type BrainTimeframe = 'H4' | 'D1';
export type ChartTimeframe = 'M15' | 'H1' | 'H4' | 'D1';

export type DiagnosticUiState = 'normal' | 'loading' | 'empty' | 'error' | 'unavailable' | 'stale';

export interface StrategyMeta {
  id: StrategyId;
  name: string;
  shortName: string;
  timeframes: BrainTimeframe[];
  paramsSummary: string;
  requires: string[];
}

export interface ExecutionPlanView {
  take_profits?: { name: string; label: string; price: number | null; fraction: number; r: number | null; done: boolean; not_opened: boolean }[];
  strategy?: string;
  stage?: string;
  position_status?: string;
  position_id?: string | null;
  order_ticket?: string | null;
  position_side?: string | null;
  blocked_reason?: string | null;
  entry_timeframe?: number;
  max_wait_bars?: number;
  bars_waited?: number;
  signal_entry?: number | null;
  fill_entry?: number | null;
  fill_reason?: string | null;
  initial_stop?: number | null;
  current_stop?: number | null;
  risk_dist?: number | null;
  atr_htf?: number | null;
  tp1?: number | null;
  tp2?: number | null;
  tp_source?: string | null;
  partial_enabled?: boolean;
  partial_fraction?: number | null;
  tp1_done?: boolean;
  split_legs?: boolean;
  single_leg_fallback?: boolean;
  trail_enabled?: boolean;
  trail_activate_r?: number | null;
  trail_swing_only?: boolean;
  be_activate_r?: number | null;
  trail_activated?: boolean;
  nearest_obstacle?: number | null;
  room_to_run_r?: number | null;
}

export interface Baseline2ROutcome {
  r_multiple: number;
  exit_price: number;
  reason: string;
  resolved_at: number;
}

export interface ExecutionPolicySummary {
  take_profits?: { fraction: number; r: number | null; stop_r: number | null }[];
  enabled: boolean;
  entry_timeframe: number;
  max_wait_bars: number;
  room_to_run_min_r: number | null;
  structure_tp_enabled: boolean;
  partial_tp_enabled: boolean;
  partial_tp_r: number;
  partial_fraction: number;
  trail_enabled: boolean;
  trail_activate_r: number;
  trail_swing_only: boolean;
  be_activate_r: number | null;
}

export interface Baseline2RComparison {
  samples: number;
  dynamic_mean_r: number | null;
  baseline_mean_r: number | null;
  delta_r: number | null;
}

export interface ChecklistBlock {
  id: string;
  passed: boolean | null;
  observed: string;
  expected: string;
  reason: string;
  as_of: string;
  observed_raw?: Record<string, number | string | null> | number | string | null;
  expected_raw?: number | string | null;
  not_applicable?: boolean;
}

export interface EvaluationTraceItem {
  evaluation_id: string;
  trace_id?: string;
  as_of: string;
  as_of_ts?: number | null;
  strategy: StrategyId;
  strategy_version: string;
  config_hash: string;
  state: EvalState;
  blocked_reason: string | null;
  order_id: number | string | null;
  would_block?: string[];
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
  wouldBlock?: string[];
  features?: BrainSensorSnapshot;
  execution?: ExecutionPlanView | null;
  executionPolicy?: ExecutionPolicySummary | null;
  baseline2rOutcome?: Baseline2ROutcome | null;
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
  executionBadge?: string | null;
  signalLabel: string;
  summaryText: string;
  riskUsedPct: number | null;
  riskCapPct: number;
  orderRiskPct: number;
  pendingOrderId: number | string | null;
  evaluations: Record<StrategyId, StrategyEvaluation>;
}

export interface UnifiedOrderRow {
  id: string;
  source: string;
  provenance?: Record<string, string>;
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
  current_price?: number | null;
  floating_r?: number | null;
  floating_pnl?: number | null;
  mark_updated_at?: number | null;
  size_unit?: 'lot' | 'units' | 'coin' | null;
  runner_position_id?: string | null;
  split_parts?: {
    name: string;
    label?: string;
    ticket: string | null;
    size: number | null;
    unit: string;
    status: string;
    floating_pnl?: number | null;
  }[];
  manual_close?: {
    requested_at: number | null;
    closing_since: number | null;
    submitted_at: number | null;
    retry_pending: boolean;
    missing_close_costs?: string[] | null;
    recheck: {
      state: string | null;
      checked_at: number | null;
      token: string | null;
      open_lots: number | null;
      unresolved?: string[] | null;
    };
  };
  risk_amount?: number | null;
  usd_per_price_unit?: number | null;
  commission?: number | null;
  swap?: number | null;
  cost_to_risk_r?: number | null;
  is_shadow_tracking?: boolean;
  trace_id?: string | null;
}

export interface GhostOrderLine {
  id: string;
  price: number;
  side: 'long' | 'short' | null;
  environment: string;
  label: string;
  markerLabel: string;
  rText: string | null;
  openedAt: number | null;
}

export interface PortfolioEquityPoint {
  time: number | null;
  equity: number;
}

export interface PortfolioAccountSummary {
  environment: EnvMode | 'live';
  account: string;
  account_id?: string | null;
  is_active_account?: boolean;
  currency: string | null;
  cost_basis?: string;
  balance: number | null;
  equity: number | null;
  initial_balance?: number | null;
  unrealized_pnl?: number | null;
  used_margin?: number | null;
  free_margin?: number | null;
  open_positions?: number;
  synced_at?: number | null;
  risk_per_trade_pct?: number;
  risk_cap_pct?: number;
  closed_trades: number;
  low_sample?: boolean;
  independent_sample_count?: number | null;
  expectancy_r?: number | null;
  r_sample_count?: number;
  realized_pnl: number | null;
  fee_drag?: number | null;
  fee_sample_count?: number;
  equity_curve?: PortfolioEquityPoint[] | null;
  max_drawdown: number | null;
  provenance?: Record<string, string>;
}

export interface AnalyticsSummaryResponse {
  environment: string;
  accounts: PortfolioAccountSummary[];
  low_sample_threshold: number;
  aggregation: string;
}

export type ValidationGateStatus = 'pass' | 'fail' | 'insufficient' | 'unavailable';

export interface ValidationGateRow {
  id: string;
  title: string;
  observed: string;
  expected: string;
  status: ValidationGateStatus;
  statusLabel: string;
  progressPct?: number;
}

export interface ValidationFoldRow {
  fold: string;
  trainRange: string;
  testRange: string;
  purgeEmbargo: string;
  trades: number;
  returnPct: number;
  maxDdPct: number;
  sharpe: number;
}

export interface ValidationStressRow {
  level: string;
  slippage: string;
  returnPct: number | null;
  sharpe: number | null;
  status: 'ok' | 'warn' | 'unavailable';
}

export interface ValidationEquityPoint {
  label: string;
  equity: number;
  drawdownPct: number;
}

export interface ValidationBacktestReport {
  isIllustrative: boolean;
  holdoutStatus: string;
  universe: string;
  costProfile: string;
  totalTrials: number;
  summary: {
    equityStart: number;
    equityEnd: number;
    returnPct: number;
    maxDrawdownPct: number;
    sharpeOos: number;
    totalTrades: number;
    dsr: number;
    pboPct: number;
    turnoverAnnual: string;
    avgExposurePct: number;
  };
  gates: ValidationGateRow[];
  equityCurve: ValidationEquityPoint[];
  folds: ValidationFoldRow[];
  stressTests: ValidationStressRow[];
}

export interface UnavailableField {
  value: unknown;
  status: 'unavailable' | 'observed';
  source: string;
  reason: string;
  as_of?: number;
}
