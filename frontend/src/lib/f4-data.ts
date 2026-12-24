import { formatAccountMoney } from './c7-api';
import { formatDateTime, type TimezoneMode } from './timezone';
import type {
  AnalyticsSummaryResponse,
  PortfolioAccountSummary,
  UnifiedOrderRow,
  ValidationBacktestReport,
} from '../types/brain';
import type { Candle } from '../types/trading';

export interface OrdersFilterState {
  market: 'all' | 'futures' | 'forex';
  environment: 'all' | 'paper' | 'demo' | 'shadow' | 'live';
  status: 'all' | 'open' | 'pending' | 'closed';
  query: string;
}

export function isReadOnlyLiveOrder(order: Pick<UnifiedOrderRow, 'environment'>): boolean {
  return order.environment === 'live';
}

export function normalizeOrderStatusGroup(
  status: string | null | undefined,
  order?: Pick<UnifiedOrderRow, 'environment' | 'closed_at'>,
): 'open' | 'pending' | 'closed' | 'other' {
  const s = (status ?? '').toLowerCase();
  if (order?.environment === 'shadow') {
    return order.closed_at ? 'closed' : 'open';
  }
  if (s === 'closed' || s === 'resolved' || s === 'cancelled' || s === 'canceled') {
    return 'closed';
  }
  if (s === 'pending' || s === 'staging' || s === 'waiting' || s === 'queued') {
    return 'pending';
  }
  if (s === 'open' || s === 'active' || s === 'closing') {
    return 'open';
  }
  return 'other';
}

export function filterUnifiedOrders(
  orders: UnifiedOrderRow[],
  filter: OrdersFilterState,
): UnifiedOrderRow[] {
  const q = filter.query.trim().toLowerCase();
  return orders.filter((o) => {
    if (filter.market !== 'all' && o.market !== filter.market) return false;
    if (filter.environment !== 'all' && o.environment !== filter.environment) return false;
    if (filter.status !== 'all') {
      const group = normalizeOrderStatusGroup(o.status, o);
      if (filter.status === 'closed' && group !== 'closed') return false;
      if (filter.status === 'pending' && group !== 'pending') return false;
      if (filter.status === 'open' && group !== 'open') return false;
    }
    if (q) {
      const sym = (o.symbol ?? '').toLowerCase();
      const strat = (o.strategy ?? '').toLowerCase();
      const ticket = (o.ticket ?? '').toLowerCase();
      if (!sym.includes(q) && !strat.includes(q) && !ticket.includes(q)) {
        return false;
      }
    }
    return true;
  });
}

export function summarizeFilteredOrders(orders: UnifiedOrderRow[]): {
  totalNet: number | null;
  totalFee: number | null;
  knownNetCount: number;
  knownFeeCount: number;
} {
  let netSum = 0;
  let knownNetCount = 0;
  let feeSum = 0;
  let knownFeeCount = 0;

  for (const o of orders) {
    if (typeof o.net_pnl === 'number' && Number.isFinite(o.net_pnl)) {
      netSum += o.net_pnl;
      knownNetCount += 1;
    }
    const fee = typeof o.fee === 'number' && Number.isFinite(o.fee) ? o.fee : null;
    const funding =
      typeof o.funding === 'number' && Number.isFinite(o.funding) ? Math.abs(o.funding) : 0;
    if (fee !== null) {
      feeSum += fee + funding;
      knownFeeCount += 1;
    }
  }

  return {
    totalNet: knownNetCount > 0 ? netSum : null,
    totalFee: knownFeeCount > 0 ? feeSum : null,
    knownNetCount,
    knownFeeCount,
  };
}

export function formatOrderTimestamp(
  unixSec: number | null | undefined,
  mode: TimezoneMode = 'utc',
  timeZone?: string,
): string {
  return formatDateTime(unixSec, mode, { timeZone });
}

export function formatUsdSigned(value: number | null | undefined, signed = false): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  const abs = Math.abs(value).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  if (value < 0) return `-$${abs}`;
  if (signed && value > 0) return `+$${abs}`;
  return `$${abs}`;
}

export function formatPriceValue(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return 'Chưa có dữ liệu';
  if (Math.abs(value) >= 1000) return value.toFixed(1);
  if (Math.abs(value) >= 10) return value.toFixed(2);
  if (Math.abs(value) >= 2) return value.toFixed(3);
  return value.toFixed(5);
}

export function isLowSampleAccount(
  account: Pick<
    PortfolioAccountSummary,
    'low_sample' | 'independent_sample_count' | 'closed_trades'
  >,
  threshold = 100,
): boolean {
  if (account.low_sample === true) return true;
  const count = account.independent_sample_count ?? account.closed_trades;
  return count < threshold;
}

export function sampleWarning(
  account: Pick<PortfolioAccountSummary, 'independent_sample_count' | 'closed_trades'>,
  threshold: number,
): string {
  const count = account.independent_sample_count;
  if (count != null && count < threshold)
    return `Cảnh báo mẫu thấp: ${count} sự kiện độc lập < ${threshold} — chưa đủ kết luận thống kê.`;
  if (count == null && account.closed_trades < threshold)
    return `${account.closed_trades} lệnh đóng < ${threshold} · Chưa xác minh số sự kiện độc lập (yêu cầu ≥ ${threshold} mẫu độc lập).`;
  return count == null
    ? `${account.closed_trades} lệnh đóng · Chưa xác minh số sự kiện độc lập (yêu cầu ≥ ${threshold} mẫu độc lập).`
    : `Số sự kiện độc lập: ${count} · Trạng thái mẫu cần xác minh thêm.`;
}

export function formatExpectancyR(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return 'unavailable';
  const sign = value > 0 ? '+' : '';
  return `${sign}${value.toFixed(2)}R`;
}

export function formatFeeDrag(
  feeDrag: number | null | undefined,
  sampleCount: number | undefined,
  totalTrades: number,
  currency?: string | null,
): string {
  if (typeof feeDrag !== 'number' || !Number.isFinite(feeDrag)) {
    return 'unavailable';
  }
  const formatted = formatAccountMoney(feeDrag, currency ?? 'USD');
  if (typeof sampleCount === 'number' && totalTrades > 0 && sampleCount < totalTrades) {
    return `${formatted} (${sampleCount}/${totalTrades} lệnh)`;
  }
  return formatted;
}

export const DEMO_UNIFIED_ORDERS: UnifiedOrderRow[] = [
  {
    id: 'futures_paper:134',
    source: 'futures_paper',
    ticket: '#134',
    symbol: 'NEAR_USDT',
    market: 'futures',
    environment: 'paper',
    side: 'short',
    status: 'pending',
    strategy: 'donchian_ts_momentum v1.2.0',
    entry: 2.996,
    exit: null,
    stop: 3.058,
    target: null,
    size: 458,
    fee: 0,
    funding: 0,
    slippage: 2,
    net_pnl: null,
    r_multiple: null,
    opened_at: 1765180800,
    closed_at: null,
    reason:
      'Donchian H4 phá Low20 (3.004). SL 2×ATR = 3.058, TP = null (thoát theo kênh 10 nến). Size 458 NEAR theo risk 0.5% ($28.46).',
  },
  {
    id: 'forex_broker:30000149831:EX-DEMO-88',
    source: 'forex_broker',
    ticket: 'EX-DEMO-88',
    symbol: 'EURUSD',
    market: 'forex',
    environment: 'demo',
    side: 'short',
    status: 'open',
    strategy: 'ema_pullback v1.1.0',
    entry: 1.08468,
    exit: 1.07904,
    stop: 1.0882,
    target: 1.07764,
    size: 0.18,
    fee: 1.54,
    funding: 0,
    slippage: 0.4,
    net_pnl: 12.4,
    r_multiple: 0.19,
    opened_at: 1765180800,
    closed_at: null,
    reason:
      'EMA50 < EMA200 trên H4, pullback chạm EMA50 và đóng nến dưới EMA50. SL 2×ATR, TP cố định 2R.',
  },
  {
    id: 'futures_paper:131',
    source: 'futures_paper',
    ticket: '#131',
    symbol: 'AVAX_USDT',
    market: 'futures',
    environment: 'paper',
    side: 'short',
    status: 'open',
    strategy: 'donchian_ts_momentum v1.2.0',
    entry: 5.84,
    exit: null,
    stop: 6.08,
    target: null,
    size: 118,
    fee: 0.85,
    funding: -0.24,
    slippage: 2,
    net_pnl: 16.85,
    r_multiple: 0.59,
    opened_at: 1765137600,
    closed_at: null,
    reason: 'Breakout kênh Low20 khung H4 UTC. Đang giữ vị thế và theo dõi kênh exit 10 nến.',
  },
  {
    id: 'forex_broker:30000149831:EX-DEMO-81',
    source: 'forex_broker',
    ticket: 'EX-DEMO-81',
    symbol: 'EURJPY',
    market: 'forex',
    environment: 'demo',
    side: 'long',
    status: 'closed',
    strategy: 'ema_pullback v1.1.0',
    entry: 173.85,
    exit: 174.788,
    stop: 173.38,
    target: 174.788,
    size: 0.14,
    fee: 1.87,
    funding: 0,
    slippage: 0.3,
    net_pnl: 126.4,
    r_multiple: 2.0,
    opened_at: 1764849600,
    closed_at: 1764936000,
    reason:
      'Chốt TP 2R theo quy tắc EMA Pullback H4. Chi phí swap lịch sử chưa có provenance đầy đủ.',
  },
  {
    id: 'forex_shadow:exness_forex:donchian:1764921600',
    source: 'forex_shadow',
    ticket: 'SH-019',
    symbol: 'XAUUSD',
    market: 'forex',
    environment: 'shadow',
    side: 'short',
    status: 'resolved',
    strategy: 'donchian_ts_momentum v1.2.0',
    entry: 3791.4,
    exit: 3774.2,
    stop: 3808.5,
    target: null,
    size: 0.02,
    fee: 0.16,
    funding: 0,
    slippage: 0.5,
    net_pnl: 17.2,
    r_multiple: 1.18,
    opened_at: 1764921600,
    closed_at: 1764979200,
    reason:
      'Shadow Channel Exit: đóng nến H4 vượt kênh 10 nến ngược chiều. Chỉ ghi trace, không gửi lệnh.',
  },
  {
    id: 'forex_broker:28000110257:EX-LIVE-402',
    source: 'forex_broker',
    ticket: 'EX-LIVE-402',
    symbol: 'GBPUSD',
    market: 'forex',
    environment: 'live',
    side: 'long',
    status: 'closed',
    strategy: 'legacy_htf_archive',
    entry: 1.2642,
    exit: 1.2618,
    stop: 1.2618,
    target: 1.269,
    size: 0.1,
    fee: null,
    funding: null,
    slippage: null,
    net_pnl: -24.0,
    r_multiple: -1.0,
    opened_at: 1764705600,
    closed_at: 1764748800,
    reason:
      'Lịch sử Exness Live chỉ đọc (tài khoản đã dừng mở mới). Phí/swap broker chưa xác minh.',
  },
  {
    id: 'futures_paper:128',
    source: 'futures_paper',
    ticket: '#128',
    symbol: 'BTC_USDT',
    market: 'futures',
    environment: 'paper',
    side: 'long',
    status: 'closed',
    strategy: 'ema_pullback v1.1.0',
    entry: 47920,
    exit: 47380,
    stop: 47380,
    target: 49000,
    size: 0.052,
    fee: 2.05,
    funding: -0.4,
    slippage: 2,
    net_pnl: -30.53,
    r_multiple: -1.07,
    opened_at: 1764777600,
    closed_at: 1764820800,
    reason: 'Chạm SL 2 ATR trên nến H4 UTC (gap stop tính theo open nếu vượt mức dừng).',
  },
];

export function getDemoReplayCandles(order: UnifiedOrderRow): Candle[] {
  const baseTime = (order.opened_at ?? 1765180800) - 24 * 900;
  const entry = order.entry ?? 100;
  const stop = order.stop ?? entry * (order.side === 'short' ? 1.02 : 0.98);
  const exitPrice = order.exit ?? order.target ?? entry * (order.side === 'short' ? 0.985 : 1.015);
  const span = Math.max(Math.abs(stop - entry), Math.abs(exitPrice - entry), entry * 0.005);
  const count = 36;
  const candles: Candle[] = [];

  for (let i = 0; i < count; i += 1) {
    const t = baseTime + i * 900;
    const progress = i <= 24 ? 0 : (i - 24) / Math.max(1, count - 25);
    const wave = Math.sin(i * 0.7) * span * 0.12;
    const mid = entry + (exitPrice - entry) * progress + wave;
    const open = i === 0 ? entry : candles[i - 1].close;
    const close = i === 24 ? entry : mid;
    const high = Math.max(open, close) + span * 0.14;
    const low = Math.min(open, close) - span * 0.14;
    candles.push({
      time: t,
      open: Number(open.toFixed(5)),
      high: Number(high.toFixed(5)),
      low: Number(low.toFixed(5)),
      close: Number(close.toFixed(5)),
      volume: 120 + (i % 5) * 30,
    });
  }
  return candles;
}

export const DEMO_ANALYTICS_SUMMARY: AnalyticsSummaryResponse = {
  environment: 'all',
  low_sample_threshold: 100,
  aggregation: 'independent_accounts_not_combined',
  accounts: [
    {
      environment: 'paper',
      account: 'mexc_futures',
      currency: 'USDT',
      cost_basis: 'modeled_exchange_fees_excludes_funding_and_slippage',
      balance: 5691.02,
      equity: 5691.02,
      closed_trades: 78,
      low_sample: true,
      independent_sample_count: 42,
      expectancy_r: 0.18,
      r_sample_count: 78,
      realized_pnl: 148.6,
      fee_drag: 127.2,
      fee_sample_count: 78,
      max_drawdown: 214.5,
      equity_curve: [
        { time: 1763856000, equity: 5542.42 },
        { time: 1764028800, equity: 5518.1 },
        { time: 1764201600, equity: 5589.4 },
        { time: 1764374400, equity: 5564.2 },
        { time: 1764547200, equity: 5638.9 },
        { time: 1764720000, equity: 5612.3 },
        { time: 1764892800, equity: 5691.02 },
      ],
      provenance: {
        equity: 'unavailable_without_fresh_marks',
        equity_curve: 'closed_trade_balance_only',
        fee_drag: 'recorded_costs',
        expectancy_r: 'closed_trade_recorded_net_r_not_trace',
        low_sample: 'independence_unverified',
      },
    },
    {
      environment: 'demo',
      account: '9831',
      currency: 'USD',
      cost_basis: 'broker_costs_unavailable',
      balance: 12768.49,
      equity: 12768.49,
      closed_trades: 68,
      low_sample: true,
      independent_sample_count: 39,
      expectancy_r: 0.24,
      r_sample_count: 68,
      realized_pnl: 1333.8,
      fee_drag: null,
      fee_sample_count: 0,
      max_drawdown: 740.2,
      equity_curve: [
        { time: 1763856000, equity: 11434.69 },
        { time: 1764028800, equity: 11680.2 },
        { time: 1764201600, equity: 11520.5 },
        { time: 1764374400, equity: 12015.0 },
        { time: 1764547200, equity: 12390.4 },
        { time: 1764720000, equity: 12285.1 },
        { time: 1764892800, equity: 12768.49 },
      ],
      provenance: {
        equity: 'unavailable_without_fresh_marks',
        equity_curve: 'closed_trade_balance_only',
        fee_drag: 'incomplete_costs',
        expectancy_r: 'closed_trade_recorded_net_r_not_trace',
        low_sample: 'independence_unverified',
      },
    },
    {
      environment: 'shadow',
      account: 'exness_forex:donchian',
      currency: 'USD',
      cost_basis: 'verified_commission_only_excludes_slippage_and_swap',
      balance: 10184.2,
      equity: null,
      closed_trades: 24,
      low_sample: true,
      independent_sample_count: 19,
      expectancy_r: 0.14,
      r_sample_count: 24,
      realized_pnl: 184.2,
      fee_drag: 18.4,
      fee_sample_count: 24,
      max_drawdown: 96.0,
      equity_curve: null,
      provenance: {
        equity: 'unavailable_without_fresh_marks',
        equity_curve: 'unavailable',
        fee_drag: 'recorded_costs',
        expectancy_r: 'closed_trade_recorded_net_r_not_trace',
        low_sample: 'independence_unverified',
      },
    },
    {
      environment: 'live',
      account: '0257',
      currency: 'USD',
      cost_basis: 'broker_costs_unavailable',
      balance: null,
      equity: null,
      closed_trades: 14,
      low_sample: true,
      independent_sample_count: null,
      expectancy_r: null,
      r_sample_count: 0,
      realized_pnl: -142.5,
      fee_drag: null,
      fee_sample_count: 0,
      max_drawdown: null,
      equity_curve: null,
      provenance: {
        equity: 'unavailable_without_fresh_marks',
        equity_curve: 'unavailable',
        fee_drag: 'incomplete_costs',
        expectancy_r: 'unavailable',
        low_sample: 'independence_unverified',
      },
    },
  ],
};

export const ILLUSTRATIVE_VALIDATION_REPORT: ValidationBacktestReport = {
  isIllustrative: true,
  holdoutStatus: 'Niêm phong (Chưa tiêu thụ · 2026-09-01 → 2026-12-08)',
  universe: '10 Futures (MEXC Paper) + 11 Forex (Exness Demo/Shadow)',
  costProfile: 'MEXC 8bps/2bps + funding as-of · Exness Bid/Ask thật (swap lịch sử: unavailable)',
  totalTrials: 12,
  summary: {
    equityStart: 10000,
    equityEnd: 11482.4,
    returnPct: 14.82,
    maxDrawdownPct: -6.4,
    sharpeOos: 1.04,
    totalTrades: 146,
    dsr: 0.71,
    pboPct: 21.4,
    turnoverAnnual: '18.4x',
    avgExposurePct: 16.2,
  },
  gates: [
    {
      id: 'dsr',
      title: 'DSR >= 0.90 (theo số trial thực)',
      observed: '0.74 (max trong 3 chiến thuật)',
      expected: '>= 0.90',
      status: 'fail',
      statusLabel: 'Chưa đạt',
    },
    {
      id: 'mean_r',
      title: 'Mean R > 0 sau chi phí thật có provenance',
      observed: 'Futures +0.21R · Forex thiếu swap lịch sử',
      expected: '> 0 (đủ chi phí)',
      status: 'unavailable',
      statusLabel: 'unavailable',
    },
    {
      id: 'sample_100',
      title: '>= 100 sự kiện độc lập OOS (theo cụm BTC-beta)',
      observed: '68 sự kiện độc lập',
      expected: '>= 100 sự kiện',
      status: 'insufficient',
      statusLabel: 'insufficient',
    },
    {
      id: 'forward_paper',
      title: 'Forward Paper 60–90 ngày (chốt trước: 90 ngày)',
      observed: '12 / 90 ngày (13.3%)',
      expected: '90 ngày liên tục',
      status: 'insufficient',
      statusLabel: 'insufficient',
      progressPct: 13.3,
    },
    {
      id: 'holdout_once',
      title: 'Holdout cuối dùng đúng 1 lần',
      observed: 'Chưa tiêu thụ (niêm phong)',
      expected: '1 lần sau chốt cấu hình',
      status: 'pass',
      statusLabel: 'Sẵn sàng',
    },
    {
      id: 'pbo_dd',
      title: 'PBO (CSCV) & Max Drawdown',
      observed: 'PBO 21.4% · Max DD -6.4% (Minh họa)',
      expected: 'Owner chốt ngưỡng ở C0',
      status: 'insufficient',
      statusLabel: 'Chờ chốt C0',
    },
  ],
  equityCurve: [
    { label: 'F1 Start', equity: 10000, drawdownPct: 0 },
    { label: 'F1 End', equity: 10280, drawdownPct: -1.8 },
    { label: 'F2 Mid', equity: 10190, drawdownPct: -2.9 },
    { label: 'F2 End', equity: 10540, drawdownPct: -1.2 },
    { label: 'F3 Mid', equity: 10410, drawdownPct: -4.1 },
    { label: 'F3 End', equity: 10890, drawdownPct: -1.5 },
    { label: 'F4 Mid', equity: 10720, drawdownPct: -6.4 },
    { label: 'F4 End', equity: 11140, drawdownPct: -2.1 },
    { label: 'F5 End', equity: 11482.4, drawdownPct: -1.1 },
  ],
  folds: [
    {
      fold: 'Fold 1',
      trainRange: '2024-01 → 2024-09',
      testRange: '2024-10 → 2024-12',
      purgeEmbargo: 'Purge 48h · Embargo 20 H4',
      trades: 28,
      returnPct: 2.8,
      maxDdPct: -3.1,
      sharpe: 0.96,
    },
    {
      fold: 'Fold 2',
      trainRange: '2024-01 → 2024-12',
      testRange: '2025-01 → 2025-03',
      purgeEmbargo: 'Purge 48h · Embargo 20 H4',
      trades: 31,
      returnPct: 2.53,
      maxDdPct: -2.9,
      sharpe: 1.02,
    },
    {
      fold: 'Fold 3',
      trainRange: '2024-01 → 2025-03',
      testRange: '2025-04 → 2025-06',
      purgeEmbargo: 'Purge 48h · Embargo 20 H4',
      trades: 29,
      returnPct: 3.32,
      maxDdPct: -4.1,
      sharpe: 1.12,
    },
    {
      fold: 'Fold 4',
      trainRange: '2024-01 → 2025-06',
      testRange: '2025-07 → 2025-09',
      purgeEmbargo: 'Purge 48h · Embargo 20 H4',
      trades: 30,
      returnPct: 2.3,
      maxDdPct: -6.4,
      sharpe: 0.88,
    },
    {
      fold: 'Fold 5',
      trainRange: '2024-01 → 2025-09',
      testRange: '2025-10 → 2026-08',
      purgeEmbargo: 'Purge 48h · Embargo 20 H4',
      trades: 28,
      returnPct: 3.07,
      maxDdPct: -2.2,
      sharpe: 1.19,
    },
  ],
  stressTests: [
    {
      level: 'Baseline (1x)',
      slippage: 'MEXC 2bps · Exness bid/ask',
      returnPct: 14.82,
      sharpe: 1.04,
      status: 'ok',
    },
    {
      level: 'Stress 2x Slippage',
      slippage: 'MEXC 4bps · Exness 2x spread',
      returnPct: 9.64,
      sharpe: 0.78,
      status: 'warn',
    },
    {
      level: 'Stress 3x Slippage',
      slippage: 'MEXC 6bps · Exness 3x spread',
      returnPct: 4.12,
      sharpe: 0.41,
      status: 'warn',
    },
    {
      level: 'Exness Swap Lịch Sử',
      slippage: 'Thiếu chuỗi swap/rollover theo ngày',
      returnPct: null,
      sharpe: null,
      status: 'unavailable',
    },
  ],
};
