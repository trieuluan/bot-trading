import { UNIFIED_PAIRS, type UnifiedPair } from './shell-config';
import type {
  BrainTimeframe,
  ChecklistBlock,
  EvalState,
  EvaluationTraceItem,
  PairBrainOverview,
  StrategyEvaluation,
  StrategyId,
  StrategyMeta,
} from '../types/brain';

export const STRATEGIES: Record<StrategyId, StrategyMeta> = {
  donchian_ts_momentum: {
    id: 'donchian_ts_momentum',
    name: 'Donchian TS Momentum',
    shortName: 'Donchian',
    timeframes: ['H4', 'D1'],
    paramsSummary: 'entry=20 · exit=10 · atr=14 · stop=2 ATR',
    requires: ['candles_h4_d1', 'atr_14', 'funding_asof'],
    exitRuleLabel: 'Thoát theo kênh 10 nến (TP: null)',
  },
  ema_pullback: {
    id: 'ema_pullback',
    name: 'EMA 50/200 Pullback',
    shortName: 'EMA Pullback',
    timeframes: ['H4'],
    paramsSummary: 'fast=50 · slow=200 · atr=14 · stop=2 ATR · TP=2R',
    requires: ['candles_h4', 'ema_50_200', 'atr_14'],
    exitRuleLabel: 'TP cố định 2R',
  },
  bb_squeeze_breakout: {
    id: 'bb_squeeze_breakout',
    name: 'Bollinger Squeeze Breakout',
    shortName: 'BB Squeeze',
    timeframes: ['H4'],
    paramsSummary: 'bb=20,2 · squeeze=100 · stop=2 ATR · TP=2R',
    requires: ['candles_h4', 'bb_20_2', 'atr_14'],
    exitRuleLabel: 'TP cố định 2R',
  },
  rsi2_mean_reversion: {
    id: 'rsi2_mean_reversion',
    name: 'RSI-2 Mean Reversion',
    shortName: 'RSI-2 MR',
    timeframes: ['D1'],
    paramsSummary: 'rsi=2 · low=10 · trend=SMA200 · exit=SMA5 · max_hold=5 · stop=2 ATR',
    requires: ['candles_d1', 'sma_200', 'atr_14'],
    exitRuleLabel: 'Thoát theo SMA5 / max 5 ngày D1 (TP: null)',
  },
};

export const STRATEGY_ORDER: StrategyId[] = [
  'donchian_ts_momentum',
  'ema_pullback',
  'bb_squeeze_breakout',
  'rsi2_mean_reversion',
];

/** Version/hash come from the latest real evaluation_trace; never hardcoded. */
export function strategyVersionLabel(ev: StrategyEvaluation | undefined): string {
  const tr = ev?.traces?.[0];
  return tr ? `${tr.strategy_version} · ${tr.config_hash}` : 'chưa có trace';
}

export function formatPairPrice(price: number | null, decimals: number): string {
  if (price === null || !Number.isFinite(price)) return '—';
  return price.toFixed(decimals);
}

export function evalStateLabel(state: EvalState): string {
  switch (state) {
    case 'ready':
      return 'READY';
    case 'no_signal':
      return 'NO_SIGNAL';
    case 'unavailable':
      return 'UNAVAILABLE';
    case 'invalid':
      return 'INVALID';
    case 'blocked':
      return 'BLOCKED';
  }
}

export function buildUnavailableChecklist(
  strategyId: StrategyId,
  reason: string,
  asOf = 'unavailable',
): ChecklistBlock[] {
  const meta = STRATEGIES[strategyId];
  return [
    {
      id: 'input_candles_warmup',
      passed: null,
      observed: 'Chưa có dữ liệu',
      expected: '>= 200 nến đóng H4/D1 UTC',
      reason,
      as_of: asOf,
    },
    {
      id: meta.requires.includes('funding_asof')
        ? 'capability_funding_asof'
        : 'capability_market_specs',
      passed: null,
      observed: 'unavailable',
      expected: 'Dữ liệu capability hợp lệ tại thời điểm đóng nến',
      reason,
      as_of: asOf,
    },
    {
      id: 'risk_gate_4pct',
      passed: null,
      observed: 'Chưa xác minh',
      expected: 'Tổng rủi ro <= 4.0% equity (0.5%/lệnh)',
      reason: 'Fail-closed khi thiếu trạng thái rủi ro C3/C7',
      as_of: asOf,
    },
  ];
}

export function buildUnavailablePairOverview(
  pair: UnifiedPair,
  reason = 'Chưa nhận được evaluation_trace từ API C7',
): PairBrainOverview {
  const evaluations = {} as Record<StrategyId, StrategyEvaluation>;
  for (const id of STRATEGY_ORDER) {
    evaluations[id] = {
      strategyId: id,
      timeframe: id === 'rsi2_mean_reversion' ? 'D1' : 'H4',
      state: 'unavailable',
      side: null,
      signalLabel: 'unavailable',
      entry: null,
      stop: null,
      target: null,
      exitChannelLevel: null,
      exitChannelLabel: null,
      size: null,
      sizeUnit: pair.market === 'futures' ? pair.symbol.split('_')[0] : 'lot',
      checklist: buildUnavailableChecklist(id, reason),
      traces: [],
      summary: reason,
      blockedReason: reason,
      wouldBlock: [],
      features: {},
    };
  }

  return {
    pair,
    price: null,
    change24hPct: null,
    spread: null,
    fundingRate: null,
    primaryStrategyId: 'donchian_ts_momentum',
    primaryTimeframe: 'H4',
    evalState: 'unavailable',
    signalLabel: 'UNAVAILABLE',
    summaryText: reason,
    riskUsedPct: null,
    riskCapPct: 4.0,
    orderRiskPct: 0.5,
    pendingOrderId: null,
    evaluations,
  };
}

export function mapBrainOverviewResponse(
  apiPairs: Array<{
    symbol: string;
    price: number | null;
    change_24h_pct: number | null;
    spread: number | null;
    funding_rate: number | null;
    primary_strategy_id: StrategyId;
    primary_timeframe: BrainTimeframe;
    eval_state: EvalState;
    summary_text: string;
    risk_used_pct: number | null;
    risk_cap_pct: number;
    order_risk_pct: number;
    pending_order_id: string | number | null;
    evaluations: Record<
      StrategyId,
      {
        strategy_id: StrategyId;
        timeframe: BrainTimeframe;
        state: EvalState;
        side: 'long' | 'short' | null;
        entry: number | null;
        stop: number | null;
        target: number | null;
        size: number | null;
        size_unit: string;
        checklist: ChecklistBlock[];
        would_block?: string[];
        features?: Record<string, number | string | null>;
        blocked_reason: string | null;
        summary: string;
        traces: EvaluationTraceItem[];
      }
    >;
  }>,
): PairBrainOverview[] {
  const bySymbol = new Map(apiPairs.map((item) => [item.symbol, item]));
  return UNIFIED_PAIRS.map((pair) => {
    const raw = bySymbol.get(pair.symbol);
    if (!raw) {
      return buildUnavailablePairOverview(pair, 'Chưa có evaluation_trace C7 cho cặp này');
    }
    const evaluations = {} as Record<StrategyId, StrategyEvaluation>;
    for (const sid of STRATEGY_ORDER) {
      const ev = raw.evaluations?.[sid];
      if (!ev) {
        evaluations[sid] = buildUnavailablePairOverview(pair).evaluations[sid];
        continue;
      }
      evaluations[sid] = {
        strategyId: sid,
        timeframe: ev.timeframe,
        state: ev.state,
        side: ev.side,
        signalLabel:
          ev.state === 'ready' && ev.side
            ? `${ev.side.toUpperCase()} (${ev.timeframe})`
            : `${ev.state} (${ev.timeframe})`,
        entry: ev.entry,
        stop: ev.stop,
        target: ev.target,
        exitChannelLevel: null,
        exitChannelLabel:
          sid === 'donchian_ts_momentum'
            ? 'THOÁT THEO KÊNH 10 NẾN (TP: null)'
            : ev.target !== null
              ? `TP ${formatPairPrice(ev.target, pair.decimals)}`
              : null,
        size: ev.size,
        sizeUnit: ev.size_unit,
        checklist: ev.checklist ?? [],
        traces: ev.traces ?? [],
        summary: ev.summary,
        blockedReason: ev.blocked_reason,
        wouldBlock: ev.would_block ?? [],
        features: ev.features ?? {},
      };
    }
    const primaryEval = evaluations[raw.primary_strategy_id];
    return {
      pair,
      price: raw.price,
      change24hPct: raw.change_24h_pct,
      spread: raw.spread,
      fundingRate: raw.funding_rate,
      primaryStrategyId: raw.primary_strategy_id,
      primaryTimeframe: raw.primary_timeframe,
      evalState: raw.eval_state,
      signalLabel: primaryEval?.signalLabel ?? raw.eval_state.toUpperCase(),
      summaryText: raw.summary_text,
      riskUsedPct: raw.risk_used_pct,
      riskCapPct: raw.risk_cap_pct,
      orderRiskPct: raw.order_risk_pct,
      pendingOrderId: raw.pending_order_id,
      evaluations,
      };
  });
}
