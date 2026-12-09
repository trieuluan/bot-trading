import { UNIFIED_PAIRS, type UnifiedPair } from './shell-config';
import type { Candle } from '../types/trading';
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
    version: 'v1.2.0',
    configHash: 'sha256:9f4c21a8',
    timeframes: ['H4', 'D1'],
    paramsSummary: 'entry=20 · exit=10 · atr=14 · stop=2 ATR',
    requires: ['candles_h4_d1', 'atr_14', 'funding_asof'],
    exitRuleLabel: 'Thoát theo kênh 10 nến (TP: null)',
  },
  ema_pullback: {
    id: 'ema_pullback',
    name: 'EMA 50/200 Pullback',
    shortName: 'EMA Pullback',
    version: 'v1.1.0',
    configHash: 'sha256:4a8d10e2',
    timeframes: ['H4'],
    paramsSummary: 'fast=50 · slow=200 · atr=14 · stop=2 ATR · TP=2R',
    requires: ['candles_h4', 'ema_50_200', 'atr_14'],
    exitRuleLabel: 'TP cố định 2R',
  },
  bb_squeeze_breakout: {
    id: 'bb_squeeze_breakout',
    name: 'Bollinger Squeeze Breakout',
    shortName: 'BB Squeeze',
    version: 'v1.0.4',
    configHash: 'sha256:7c2b88f1',
    timeframes: ['H4'],
    paramsSummary: 'bb=20,2 · squeeze=100 · stop=2 ATR · TP=2R',
    requires: ['candles_h4', 'bb_20_2', 'atr_14'],
    exitRuleLabel: 'TP cố định 2R',
  },
  rsi2_mean_reversion: {
    id: 'rsi2_mean_reversion',
    name: 'RSI-2 Mean Reversion',
    shortName: 'RSI-2 MR',
    version: 'v1.0.0',
    configHash: 'sha256:rsi2d1v1',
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
    isIllustrative: false,
  };
}

interface SeedSpec {
  price: number;
  changePct: number;
  spread: number;
  fundingRate: number | null;
  primaryStrategyId: StrategyId;
  primaryTimeframe: BrainTimeframe;
  evalState: EvalState;
  side: 'long' | 'short' | null;
  signalLabel: string;
  summaryText: string;
  entry?: number | null;
  stop?: number | null;
  target?: number | null;
  exitChannelLevel?: number | null;
  size?: number | null;
  orderId?: number | string | null;
  blockedReason?: string | null;
}

const ILLUSTRATIVE_SEEDS: Record<string, SeedSpec> = {
  NEAR_USDT: {
    price: 2.996,
    changePct: -2.72,
    spread: 0.001,
    fundingRate: 0.0001,
    primaryStrategyId: 'donchian_ts_momentum',
    primaryTimeframe: 'H4',
    evalState: 'ready',
    side: 'short',
    signalLabel: 'READY · Donchian SHORT',
    summaryText:
      'Đạt toàn bộ checklist khối & Risk Gate (1.5% + 0.5% <= 4.0%). Lệnh Paper #134 đã sẵn sàng ở open kế tiếp.',
    entry: 2.996,
    stop: 3.058,
    target: null,
    exitChannelLevel: 2.742,
    size: 458,
    orderId: 134,
  },
  EURUSD: {
    price: 1.08468,
    changePct: -0.41,
    spread: 0.00008,
    fundingRate: null,
    primaryStrategyId: 'ema_pullback',
    primaryTimeframe: 'H4',
    evalState: 'ready',
    side: 'short',
    signalLabel: 'READY · EMA Pullback SHORT',
    summaryText:
      'Đã phát hiện pullback H4 đạt chuẩn: EMA50 < EMA200, nến trước chạm EMA50 (1.0868), nến signal đóng 1.08468. Sẵn sàng gửi Demo.',
    entry: 1.08468,
    stop: 1.0884,
    target: 1.07724,
    size: 0.14,
    orderId: 300142,
  },
  USDCHF: {
    price: 0.85563,
    changePct: 0.52,
    spread: 0.0001,
    fundingRate: null,
    primaryStrategyId: 'bb_squeeze_breakout',
    primaryTimeframe: 'H4',
    evalState: 'ready',
    side: 'long',
    signalLabel: 'READY · BB Squeeze LONG',
    summaryText:
      'Nến H4 vừa đóng vượt Upper Band sau squeeze 100 nến. SL 2 ATR (0.85320), TP 2R (0.86049).',
    entry: 0.85563,
    stop: 0.8532,
    target: 0.86049,
    size: 0.18,
    orderId: 300143,
  },
  DOGE_USDT: {
    price: 0.04896,
    changePct: -1.14,
    spread: 0.00004,
    fundingRate: null,
    primaryStrategyId: 'donchian_ts_momentum',
    primaryTimeframe: 'H4',
    evalState: 'unavailable',
    side: null,
    signalLabel: 'unavailable · Thiếu funding',
    summaryText:
      'Chờ feed khôi phục capability funding_asof cho DOGE_USDT trước khi đánh giá lại nến H4 kế tiếp.',
    blockedReason: 'missing_capability:funding_asof',
  },
  XAUUSD: {
    price: 3778.818,
    changePct: 0.34,
    spread: 0.18,
    fundingRate: null,
    primaryStrategyId: 'donchian_ts_momentum',
    primaryTimeframe: 'H4',
    evalState: 'unavailable',
    side: null,
    signalLabel: 'unavailable · Thiếu swap',
    summaryText:
      'Chỉ ghi nhận quan sát Shadow; thiếu chuỗi swap lịch sử & feed 1m stale. Không gửi lệnh Live (đã dừng).',
    blockedReason: 'missing_capability:historical_swap',
  },
  BNB_USDT: {
    price: 449.26,
    changePct: 0.18,
    spread: 0.05,
    fundingRate: 0.00008,
    primaryStrategyId: 'ema_pullback',
    primaryTimeframe: 'H4',
    evalState: 'invalid',
    side: null,
    signalLabel: 'invalid · Thiếu warmup',
    summaryText: 'Chờ backfill đủ 200 nến H4 liên tục trước khi đánh giá lại.',
    blockedReason: 'insufficient_warmup:186/200',
  },
  BTC_USDT: {
    price: 47480.2,
    changePct: 0.65,
    spread: 1.5,
    fundingRate: 0.00012,
    primaryStrategyId: 'donchian_ts_momentum',
    primaryTimeframe: 'H4',
    evalState: 'no_signal',
    side: null,
    signalLabel: 'no_signal (H4/D1)',
    summaryText: 'Chờ đóng nến H4 (12:00 UTC) vượt kênh Donchian 20 hoặc chạm EMA50.',
  },
  ETH_USDT: {
    price: 1441.91,
    changePct: -0.45,
    spread: 0.25,
    fundingRate: 0.00009,
    primaryStrategyId: 'donchian_ts_momentum',
    primaryTimeframe: 'H4',
    evalState: 'no_signal',
    side: null,
    signalLabel: 'no_signal (H4)',
    summaryText: 'Chờ nến H4 đóng ngoài biên kênh 20 nến.',
  },
  SOL_USDT: {
    price: 59.95,
    changePct: 1.05,
    spread: 0.02,
    fundingRate: 0.0001,
    primaryStrategyId: 'ema_pullback',
    primaryTimeframe: 'H4',
    evalState: 'no_signal',
    side: null,
    signalLabel: 'no_signal (H4)',
    summaryText: 'Chờ nến H4 chạm EMA50 trong xu hướng tăng.',
  },
  XRP_USDT: {
    price: 0.792,
    changePct: -0.32,
    spread: 0.0004,
    fundingRate: 0.0001,
    primaryStrategyId: 'donchian_ts_momentum',
    primaryTimeframe: 'H4',
    evalState: 'no_signal',
    side: null,
    signalLabel: 'no_signal (H4)',
    summaryText: 'Chờ đóng nến H4/D1 vượt kênh Donchian 20.',
  },
};

function defaultSeedForPair(pair: UnifiedPair): SeedSpec {
  const existing = ILLUSTRATIVE_SEEDS[pair.symbol];
  if (existing) return existing;

  const fallbackPrices: Record<string, number> = {
    AVAX_USDT: 24.38,
    SUI_USDT: 1.842,
    LINK_USDT: 14.92,
    GBPUSD: 1.2684,
    USDJPY: 149.62,
    AUDUSD: 0.6542,
    NZDUSD: 0.5984,
    USDCAD: 1.3845,
    EURJPY: 162.18,
    GBPJPY: 189.74,
    EURGBP: 0.8548,
  };
  const price = fallbackPrices[pair.symbol] ?? 100;
  return {
    price,
    changePct: 0.24,
    spread: Number((price * 0.0002).toFixed(pair.decimals)),
    fundingRate: pair.market === 'futures' ? 0.0001 : null,
    primaryStrategyId: 'donchian_ts_momentum',
    primaryTimeframe: 'H4',
    evalState: 'no_signal',
    side: null,
    signalLabel: 'no_signal (H4)',
    summaryText: `Đã đạt warmup 240 nến H4; đang chờ tín hiệu đóng nến H4/D1 tiếp theo cho ${pair.display}.`,
  };
}

function buildStrategyChecklist(
  pair: UnifiedPair,
  strategyId: StrategyId,
  seed: SeedSpec,
  isPrimary: boolean,
): ChecklistBlock[] {
  const asOf = 'as_of 2026-12-08 08:00 UTC';
  const warmupFailed = seed.evalState === 'invalid';
  const fundingMissing =
    pair.market === 'futures' &&
    strategyId === 'donchian_ts_momentum' &&
    seed.fundingRate === null;
  const swapMissing =
    pair.env === 'shadow' &&
    seed.evalState === 'unavailable';

  const blocks: ChecklistBlock[] = [
    {
      id: 'input_candles_warmup',
      passed: !warmupFailed,
      observed: warmupFailed ? '186 nến H4 (thiếu đoạn)' : '240 nến H4 UTC (0 gap)',
      expected: '>= 200 nến đóng',
      reason: warmupFailed
        ? 'Thiếu 14 nến warmup sau khoảng nến lỗi/trùng'
        : 'Dữ liệu nến H4 hợp lệ, không thiếu/trùng',
      as_of: asOf,
    },
  ];

  if (pair.market === 'futures') {
    blocks.push({
      id: 'capability_funding_asof',
      passed: !fundingMissing,
      observed: fundingMissing
        ? 'unavailable'
        : `${((seed.fundingRate ?? 0.0001) * 100).toFixed(4)}% (MEXC)`,
      expected: 'Có funding as-of',
      reason: fundingMissing
        ? 'Thiếu capability funding_asof tại 08:00 UTC (fail-closed)'
        : 'Capability funding đầy đủ tại 08:00 UTC',
      as_of: asOf,
    });
  } else {
    blocks.push({
      id: 'capability_swap_spread',
      passed: !swapMissing,
      observed: swapMissing
        ? 'unavailable (Shadow)'
        : `Spread ${seed.spread.toFixed(pair.decimals)} (bid/ask)`,
      expected: 'Bid/Ask + Specs Exness hợp lệ',
      reason: swapMissing
        ? 'Thiếu chuỗi swap lịch sử & feed stale; chỉ ghi nhận Shadow'
        : 'Quote bid/ask và contract specs hợp lệ tại 08:00 UTC',
      as_of: asOf,
    });
  }

  if (strategyId === 'donchian_ts_momentum') {
    const passed = isPrimary && seed.evalState === 'ready';
    blocks.push({
      id: 'donchian_channel_20',
      passed: warmupFailed || fundingMissing || swapMissing ? null : passed,
      observed: passed
        ? `Close ${formatPairPrice(seed.price, pair.decimals)} vượt biên kênh 20 nến`
        : `Close ${formatPairPrice(seed.price, pair.decimals)} nằm trong kênh 20 nến`,
      expected: 'Close vượt High/Low 20 nến trước (không lookahead)',
      reason: passed
        ? 'Breakout hợp lệ trên nến H4 đã đóng'
        : 'Chưa phá vỡ biên kênh Donchian 20',
      as_of: asOf,
    });
  } else if (strategyId === 'ema_pullback') {
    const passed = isPrimary && seed.evalState === 'ready';
    blocks.push({
      id: 'ema_50_200_trend_pullback',
      passed: warmupFailed ? null : passed,
      observed: passed
        ? `EMA50/200 phân tách rõ, nến trước chạm EMA50`
        : `Chưa có pullback chạm EMA50 hợp lệ`,
      expected: 'Trend tồn tại tại nến trước + chạm EMA50 + đóng xác nhận',
      reason: passed
        ? 'Pullback EMA50 đạt chuẩn trên nến đóng'
        : 'Điều kiện pullback chưa kích hoạt',
      as_of: asOf,
    });
  } else if (strategyId === 'bb_squeeze_breakout') {
    const passed = isPrimary && seed.evalState === 'ready';
    blocks.push({
      id: 'bb_squeeze_100_breakout',
      passed: warmupFailed ? null : passed,
      observed: passed
        ? `Bandwidth thấp nhất 100 nến, Close vượt dải BB(20,2)`
        : `Bandwidth chưa đạt đáy 100 nến hoặc chưa vượt dải`,
      expected: 'Nến trước squeeze thấp nhất 100 nến + Close vượt dải',
      reason: passed
        ? 'Squeeze breakout hợp lệ trên nến H4 đóng'
        : 'Chưa xuất hiện breakout sau squeeze',
      as_of: asOf,
    });
  } else {
    const passed = isPrimary && seed.evalState === 'ready';
    blocks.push({
      id: 'rsi2_mean_reversion_d1',
      passed: warmupFailed ? null : passed,
      observed: passed ? 'RSI(2) < 10 trên xu hướng SMA200 D1' : 'RSI(2) chưa chạm ngưỡng quá bán/quá mua',
      expected: 'Trend SMA200 cùng chiều + RSI(2) cực trị + đóng D1',
      reason: passed ? 'Tín hiệu hồi quy D1 hợp lệ' : 'Chưa kích hoạt ở nến D1 gần nhất',
      as_of: asOf,
    });
  }

  blocks.push({
    id: 'risk_gate_portfolio_4pct',
    passed: warmupFailed || fundingMissing || swapMissing ? null : true,
    observed: '1.5% + 0.5% = 2.0% / 4.0% trần',
    expected: 'Tổng risk mở + chờ + mới <= 4.0% equity',
    reason: 'Trong trần danh mục 4.0%, cụm BTC-beta & giới hạn 1 vị thế/cặp đạt',
    as_of: asOf,
  });

  blocks.push({
    id: 'execution_mode_guard',
    passed: pair.env === 'shadow' ? true : !warmupFailed && !fundingMissing,
    observed:
      pair.env === 'paper'
        ? 'PAPER (MEXC Futures)'
        : pair.env === 'demo'
          ? 'DEMO (Exness #30000149831)'
          : 'SHADOW (Read-only · Live đã dừng)',
    expected: 'Chỉ Paper / Demo / Shadow (chặn Live)',
    reason:
      pair.env === 'shadow'
        ? 'Chế độ Shadow chỉ ghi evaluation_trace, không gửi lệnh'
        : 'Guard thực thi hợp lệ, không bật Live',
    as_of: asOf,
  });

  return blocks;
}

export function buildIllustrativePairOverview(pair: UnifiedPair): PairBrainOverview {
  const seed = defaultSeedForPair(pair);
  const evaluations = {} as Record<StrategyId, StrategyEvaluation>;
  const unit = pair.market === 'futures' ? pair.symbol.split('_')[0] : 'lot';

  for (const strategyId of STRATEGY_ORDER) {
    const isPrimary = strategyId === seed.primaryStrategyId;
    const meta = STRATEGIES[strategyId];
    const state: EvalState = isPrimary
      ? seed.evalState
      : seed.evalState === 'invalid' || seed.evalState === 'unavailable'
        ? seed.evalState
        : 'no_signal';

    const entry = isPrimary && state === 'ready' ? (seed.entry ?? seed.price) : null;
    const stop = isPrimary && state === 'ready' ? (seed.stop ?? null) : null;
    const target = isPrimary && state === 'ready' ? (seed.target ?? null) : null;
    const exitChannelLevel =
      isPrimary && state === 'ready' && strategyId === 'donchian_ts_momentum'
        ? (seed.exitChannelLevel ?? Number((seed.price * 0.915).toFixed(pair.decimals)))
        : null;

    const checklist = buildStrategyChecklist(pair, strategyId, seed, isPrimary);
    const traceReason =
      state === 'ready'
        ? 'passed_risk_gate'
        : seed.blockedReason ?? (state === 'no_signal' ? 'no_setup_at_close' : state);

    const traces: EvaluationTraceItem[] = [
      {
        evaluation_id: `eval-20261208-0800-${pair.symbol.slice(0, 4).toLowerCase()}`,
        as_of: '2026-12-08 08:00 UTC',
        strategy: strategyId,
        strategy_version: meta.version,
        config_hash: meta.configHash,
        state,
        blocked_reason: traceReason,
        order_id: isPrimary && state === 'ready' ? (seed.orderId ?? null) : null,
      },
      {
        evaluation_id: `eval-20261208-0400-${pair.symbol.slice(0, 4).toLowerCase()}`,
        as_of: '2026-12-08 04:00 UTC',
        strategy: strategyId,
        strategy_version: meta.version,
        config_hash: meta.configHash,
        state: state === 'invalid' || state === 'unavailable' ? state : 'no_signal',
        blocked_reason:
          state === 'invalid' || state === 'unavailable'
            ? traceReason
            : 'no_setup_at_close',
        order_id: null,
      },
    ];

    evaluations[strategyId] = {
      strategyId,
      timeframe: isPrimary ? seed.primaryTimeframe : strategyId === 'rsi2_mean_reversion' ? 'D1' : 'H4',
      state,
      side: isPrimary && state === 'ready' ? seed.side : null,
      signalLabel: isPrimary ? seed.signalLabel : `${state} (H4)`,
      entry,
      stop,
      target,
      exitChannelLevel,
      exitChannelLabel:
        strategyId === 'donchian_ts_momentum'
          ? 'THOÁT THEO KÊNH 10 NẾN (TP: null)'
          : target !== null
            ? `TP ${formatPairPrice(target, pair.decimals)} (2R)`
            : null,
      size: isPrimary && state === 'ready' ? (seed.size ?? null) : null,
      sizeUnit: unit,
      checklist,
      traces,
      summary: isPrimary
        ? seed.summaryText
        : `${meta.name} (${meta.version}): ${state === 'no_signal' ? 'chưa có tín hiệu ở nến H4 đóng gần nhất.' : seed.summaryText}`,
      blockedReason: state === 'ready' ? null : traceReason,
    };
  }

  return {
    pair,
    price: seed.price,
    change24hPct: seed.changePct,
    spread: seed.spread,
    fundingRate: seed.fundingRate,
    primaryStrategyId: seed.primaryStrategyId,
    primaryTimeframe: seed.primaryTimeframe,
    evalState: seed.evalState,
    signalLabel: seed.signalLabel,
    summaryText: seed.summaryText,
    riskUsedPct: 1.5,
    riskCapPct: 4.0,
    orderRiskPct: 0.5,
    pendingOrderId: seed.orderId ?? null,
    evaluations,
    isIllustrative: true,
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
      isIllustrative: false,
    };
  });
}

export function getAllIllustrativePairs(): PairBrainOverview[] {
  return UNIFIED_PAIRS.map(buildIllustrativePairOverview);
}

/**
 * Deterministic reference candles for Demo Preview mode only (clearly labeled DỮ LIỆU MINH HỌA).
 */
export function buildReferenceCandles(
  pair: UnifiedPair,
  timeframe: BrainTimeframe,
  anchorPrice: number,
  count = 48,
): Candle[] {
  const step = timeframe === 'D1' ? 86400 : 14400;
  const nowSec = Math.floor(Date.UTC(2026, 11, 8, 8, 0, 0) / 1000);
  const start = nowSec - (count - 1) * step;

  let seedHash = 0;
  for (let i = 0; i < pair.symbol.length; i++) {
    seedHash = (seedHash * 31 + pair.symbol.charCodeAt(i)) % 997;
  }

  const candles: Candle[] = [];
  let price = anchorPrice * 0.96;
  const vol = anchorPrice * (pair.market === 'futures' ? 0.014 : 0.0032);

  for (let i = 0; i < count; i++) {
    const t = start + i * step;
    const wave = Math.sin((i + seedHash) * 0.42) * vol + Math.cos((i + seedHash) * 0.19) * vol * 0.6;
    const isLast = i === count - 1;
    const open = price;
    const close = isLast
      ? anchorPrice
      : Number((open + wave * 0.65).toFixed(pair.decimals));
    const high = Number(
      (Math.max(open, close) + Math.abs(Math.sin(i * 1.7 + seedHash)) * vol * 0.7).toFixed(pair.decimals),
    );
    const low = Number(
      (Math.min(open, close) - Math.abs(Math.cos(i * 1.3 + seedHash)) * vol * 0.7).toFixed(pair.decimals),
    );
    candles.push({
      time: t,
      open: Number(open.toFixed(pair.decimals)),
      high,
      low,
      close,
      volume: Math.round(1200 + Math.abs(wave) * 100),
    });
    price = close;
  }

  return candles;
}
