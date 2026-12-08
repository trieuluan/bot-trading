export type EnvMode = 'paper' | 'demo' | 'shadow';
export type EnvFilter = 'all' | EnvMode;

export type ShellPageId =
  | 'overview'
  | 'chart'
  | 'brain'
  | 'orders'
  | 'analytics'
  | 'strategies'
  | 'risk'
  | 'data'
  | 'system'
  | 'states'
  | 'login';

export interface UnifiedPair {
  symbol: string;
  display: string;
  market: 'futures' | 'forex';
  venue: 'MEXC' | 'Exness';
  env: EnvMode;
  envLabel: 'PAPER' | 'DEMO' | 'SHADOW';
  decimals: number;
}

/** 21 cặp hợp nhất: 10 MEXC Crypto Futures (PAPER) + 11 Exness Forex (DEMO / SHADOW). */
export const UNIFIED_PAIRS: UnifiedPair[] = [
  { symbol: 'NEAR_USDT', display: 'NEAR/USDT', market: 'futures', venue: 'MEXC', env: 'paper', envLabel: 'PAPER', decimals: 3 },
  { symbol: 'BTC_USDT', display: 'BTC/USDT', market: 'futures', venue: 'MEXC', env: 'paper', envLabel: 'PAPER', decimals: 1 },
  { symbol: 'ETH_USDT', display: 'ETH/USDT', market: 'futures', venue: 'MEXC', env: 'paper', envLabel: 'PAPER', decimals: 2 },
  { symbol: 'SOL_USDT', display: 'SOL/USDT', market: 'futures', venue: 'MEXC', env: 'paper', envLabel: 'PAPER', decimals: 2 },
  { symbol: 'DOGE_USDT', display: 'DOGE/USDT', market: 'futures', venue: 'MEXC', env: 'paper', envLabel: 'PAPER', decimals: 5 },
  { symbol: 'XRP_USDT', display: 'XRP/USDT', market: 'futures', venue: 'MEXC', env: 'paper', envLabel: 'PAPER', decimals: 4 },
  { symbol: 'AVAX_USDT', display: 'AVAX/USDT', market: 'futures', venue: 'MEXC', env: 'paper', envLabel: 'PAPER', decimals: 3 },
  { symbol: 'SUI_USDT', display: 'SUI/USDT', market: 'futures', venue: 'MEXC', env: 'paper', envLabel: 'PAPER', decimals: 4 },
  { symbol: 'BNB_USDT', display: 'BNB/USDT', market: 'futures', venue: 'MEXC', env: 'paper', envLabel: 'PAPER', decimals: 2 },
  { symbol: 'LINK_USDT', display: 'LINK/USDT', market: 'futures', venue: 'MEXC', env: 'paper', envLabel: 'PAPER', decimals: 3 },
  { symbol: 'EURUSD', display: 'EUR/USD', market: 'forex', venue: 'Exness', env: 'demo', envLabel: 'DEMO', decimals: 5 },
  { symbol: 'USDCHF', display: 'USD/CHF', market: 'forex', venue: 'Exness', env: 'demo', envLabel: 'DEMO', decimals: 5 },
  { symbol: 'XAUUSD', display: 'XAU/USD', market: 'forex', venue: 'Exness', env: 'shadow', envLabel: 'SHADOW', decimals: 3 },
  { symbol: 'GBPUSD', display: 'GBP/USD', market: 'forex', venue: 'Exness', env: 'demo', envLabel: 'DEMO', decimals: 5 },
  { symbol: 'USDJPY', display: 'USD/JPY', market: 'forex', venue: 'Exness', env: 'demo', envLabel: 'DEMO', decimals: 3 },
  { symbol: 'AUDUSD', display: 'AUD/USD', market: 'forex', venue: 'Exness', env: 'demo', envLabel: 'DEMO', decimals: 5 },
  { symbol: 'NZDUSD', display: 'NZD/USD', market: 'forex', venue: 'Exness', env: 'shadow', envLabel: 'SHADOW', decimals: 5 },
  { symbol: 'USDCAD', display: 'USD/CAD', market: 'forex', venue: 'Exness', env: 'demo', envLabel: 'DEMO', decimals: 5 },
  { symbol: 'EURJPY', display: 'EUR/JPY', market: 'forex', venue: 'Exness', env: 'demo', envLabel: 'DEMO', decimals: 3 },
  { symbol: 'GBPJPY', display: 'GBP/JPY', market: 'forex', venue: 'Exness', env: 'demo', envLabel: 'DEMO', decimals: 3 },
  { symbol: 'EURGBP', display: 'EUR/GBP', market: 'forex', venue: 'Exness', env: 'shadow', envLabel: 'SHADOW', decimals: 5 },
];

export interface NavGroupItem {
  type: 'group';
  label: string;
}

export interface NavRouteItem {
  type: 'item';
  id: ShellPageId;
  label: string;
  shortcut: string;
}

export type ShellNavEntry = NavGroupItem | NavRouteItem;

export const SHELL_NAV_ENTRIES: ShellNavEntry[] = [
  { type: 'group', label: 'Giao dịch & Giám sát' },
  { type: 'item', id: 'overview', label: 'Tổng quan', shortcut: '1' },
  { type: 'item', id: 'chart', label: 'Chart Workspace', shortcut: '2' },
  { type: 'item', id: 'brain', label: 'Bot Brain', shortcut: '3' },
  { type: 'item', id: 'orders', label: 'Sổ lệnh & Lịch sử', shortcut: '4' },
  { type: 'group', label: 'Phân tích & Chiến lược' },
  { type: 'item', id: 'analytics', label: 'Hiệu suất & Validation', shortcut: '5' },
  { type: 'item', id: 'strategies', label: 'Strategy Registry', shortcut: '6' },
  { type: 'group', label: 'An toàn, Dữ liệu & Runner' },
  { type: 'item', id: 'risk', label: 'Rủi ro & Dừng', shortcut: '7' },
  { type: 'item', id: 'data', label: 'Dữ liệu & Lịch sử', shortcut: '8' },
  { type: 'item', id: 'system', label: 'Runner & Hệ thống', shortcut: '9' },
  { type: 'group', label: 'Phiên & Trạng thái' },
  { type: 'item', id: 'states', label: 'Trạng thái UI', shortcut: 'u' },
  { type: 'item', id: 'login', label: 'Đăng nhập', shortcut: '0' },
];

export const MOBILE_NAV_ITEMS: { id: ShellPageId; label: string }[] = [
  { id: 'overview', label: 'Tổng quan' },
  { id: 'chart', label: 'Chart' },
  { id: 'brain', label: 'Bot Brain' },
  { id: 'orders', label: 'Lệnh' },
  { id: 'risk', label: 'Rủi ro' },
];

export function findPair(symbol: string | undefined): UnifiedPair {
  return UNIFIED_PAIRS.find((p) => p.symbol === symbol) ?? UNIFIED_PAIRS[0];
}
