import type { UnifiedPair } from './shell-config';
import type { Candle } from '../types/trading';
import type {
  BrainTimeframe,
  PortfolioAccountSummary,
  UnavailableField,
  UnifiedOrderRow,
} from '../types/brain';

const REQUEST_TIMEOUT_MS = 8000;

export interface WorkspaceCandlesResult {
  candles: Candle[];
  timeframe: BrainTimeframe;
  source: string;
  priceType: 'last' | 'bid' | 'ask';
  hasMore: boolean;
  isStale: boolean;
  lastCandleTime: number | null;
}

/**
 * Aggregate 4h UTC candles into D1 UTC candles cleanly (no lookahead).
 * Only emits D1 bars anchored to 00:00 UTC day boundaries.
 */
export function aggregateH4ToD1(candles: Candle[]): Candle[] {
  if (candles.length === 0) return [];
  const sorted = [...candles].sort((a, b) => a.time - b.time);
  const buckets = new Map<number, Candle>();

  for (const c of sorted) {
    const dayStart = Math.floor(c.time / 86400) * 86400;
    const existing = buckets.get(dayStart);
    if (!existing) {
      buckets.set(dayStart, {
        time: dayStart,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
        volume: c.volume ?? 0,
      });
    } else {
      existing.high = Math.max(existing.high, c.high);
      existing.low = Math.min(existing.low, c.low);
      existing.close = c.close;
      existing.volume = (existing.volume ?? 0) + (c.volume ?? 0);
    }
  }

  return Array.from(buckets.values()).sort((a, b) => a.time - b.time);
}

/**
 * Compute server-anchored countdown to the next H4 or D1 UTC candle close.
 */
export function computeNextCandleClose(
  timeframe: BrainTimeframe,
  serverOffsetMs = 0,
): {
  remainingText: string;
  nextCloseUtcIso: string;
  lastClosedUtcIso: string;
  remainingSeconds: number;
} {
  const stepSec = timeframe === 'D1' ? 86400 : 14400;
  const nowSec = Math.floor((Date.now() + serverOffsetMs) / 1000);
  const lastClosedSec = Math.floor(nowSec / stepSec) * stepSec;
  const nextCloseSec = lastClosedSec + stepSec;
  const remaining = Math.max(0, nextCloseSec - nowSec);

  const hrs = Math.floor(remaining / 3600);
  const mins = Math.floor((remaining % 3600) / 60);
  const secs = remaining % 60;
  const pad = (n: number) => String(n).padStart(2, '0');

  return {
    remainingText: `${pad(hrs)}:${pad(mins)}:${pad(secs)}`,
    nextCloseUtcIso: new Date(nextCloseSec * 1000).toISOString().slice(0, 16).replace('T', ' ') + ' UTC',
    lastClosedUtcIso: new Date(lastClosedSec * 1000).toISOString().slice(0, 16).replace('T', ' ') + ' UTC',
    remainingSeconds: remaining,
  };
}

/**
 * Fetch server time offset from /api/health Date header so H4/D1 countdown is server-anchored.
 */
export async function fetchServerTimeOffset(): Promise<{
  offsetMs: number;
  reachable: boolean;
}> {
  try {
    const t0 = Date.now();
    const res = await fetch('/api/health', {
      signal: AbortSignal.timeout(4000),
    });
    const t1 = Date.now();
    const dateHeader = res.headers.get('date');
    if (dateHeader) {
      const serverMs = Date.parse(dateHeader);
      if (Number.isFinite(serverMs)) {
        const midpoint = (t0 + t1) / 2;
        return { offsetMs: serverMs - midpoint, reachable: res.ok };
      }
    }
    return { offsetMs: 0, reachable: res.ok };
  } catch {
    return { offsetMs: 0, reachable: false };
  }
}

export async function fetchWorkspaceCandles(
  pair: UnifiedPair,
  timeframe: BrainTimeframe,
  limit = 240,
): Promise<WorkspaceCandlesResult> {
  const workspaceId = pair.market === 'futures' ? 'mexc_futures' : 'exness_forex';
  const priceType: 'last' | 'bid' = pair.market === 'futures' ? 'last' : 'bid';
  const fetchLimit = timeframe === 'D1' ? Math.min(1000, limit * 6) : limit;

  const query = new URLSearchParams({
    timeframe: '4h',
    price_type: priceType,
    limit: String(fetchLimit),
    symbol: pair.symbol,
  });

  const headers: HeadersInit = {};
  if (pair.market === 'futures') {
    headers['X-Futures-Symbol'] = pair.symbol;
  }

  const res = await fetch(`/api/workspaces/${workspaceId}/candles?${query}`, {
    headers,
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(
      err?.detail ?? `Không tải được nến ${pair.display} (${res.status})`,
    );
  }

  const data = await res.json();
  const rawCandles: Candle[] = Array.isArray(data.candles) ? data.candles : [];
  const candles = timeframe === 'D1' ? aggregateH4ToD1(rawCandles) : rawCandles;
  const lastCandleTime = candles.length > 0 ? candles[candles.length - 1].time : null;
  const stepSec = timeframe === 'D1' ? 86400 : 14400;
  const nowSec = Math.floor(Date.now() / 1000);
  const isStale = lastCandleTime !== null && nowSec - lastCandleTime > stepSec * 2;

  return {
    candles,
    timeframe,
    source: workspaceId,
    priceType,
    hasMore: Boolean(data.has_more),
    isStale,
    lastCandleTime,
  };
}

export async function fetchUnifiedOrders(params: {
  symbol?: string;
  environment?: string;
  limit?: number;
}): Promise<{ items: UnifiedOrderRow[]; total: number }> {
  const query = new URLSearchParams();
  if (params.symbol) query.set('symbol', params.symbol);
  if (params.environment && params.environment !== 'all') {
    query.set('environment', params.environment);
  }
  query.set('limit', String(params.limit ?? 25));

  const res = await fetch(`/api/orders/unified?${query}`, {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    throw new Error(`Không tải được sổ lệnh unified (${res.status})`);
  }
  return res.json();
}

export async function fetchPortfolioOverview(
  environment = 'all',
): Promise<{
  environment: string;
  accounts: PortfolioAccountSummary[];
  aggregation: string;
}> {
  const res = await fetch(
    `/api/portfolio/overview?environment=${encodeURIComponent(environment)}`,
    { signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) },
  );
  if (!res.ok) {
    throw new Error(`Không tải được tổng quan danh mục (${res.status})`);
  }
  return res.json();
}

export interface RiskStatusResponse {
  daily_loss?: UnavailableField;
  btc_beta_cluster?: UnavailableField;
  gross_notional?: UnavailableField;
  halt_latch?: UnavailableField;
  halted_all?: boolean;
  halted?: boolean;
  [key: string]: UnavailableField | boolean | undefined;
}

export interface DemoHealthResponse {
  stop_management_available: UnavailableField;
  intent_cancellation_rate: UnavailableField;
  entry_authorized: boolean;
  entry_authorization_reason: string;
}

export interface RiskChallengeResponse {
  confirmation_required: boolean;
  confirmation_token?: string;
  expires_in_seconds?: number;
  halted: boolean;
  adapters?: Record<string, string>;
}

export async function fetchRiskStatus(): Promise<RiskStatusResponse> {
  const res = await fetch('/api/risk/status', {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    throw new Error(`Không tải được trạng thái rủi ro (${res.status})`);
  }
  return res.json();
}

export async function fetchDemoHealth(): Promise<DemoHealthResponse> {
  const res = await fetch('/api/system/demo-health', {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    throw new Error(`Không tải được sức khỏe Exness Demo (${res.status})`);
  }
  return res.json();
}

export async function postRiskAction(
  action: 'halt' | 'rearm',
  payload: { confirmation_token?: string; reconciled?: boolean } = {},
): Promise<RiskChallengeResponse> {
  const endpoint = action === 'halt' ? '/api/risk/halt-all' : '/api/risk/rearm';
  const res = await fetch(endpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const body = (await res.json().catch(() => null)) as { detail?: string } | null;
    const detail = body?.detail ? `: ${body.detail}` : '';
    throw new Error(`HTTP ${res.status}${detail}`);
  }
  return res.json();
}

export async function fetchRunnerStatus(): Promise<Record<string, UnavailableField>> {
  const res = await fetch('/api/system/runner', {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    throw new Error(`Không tải được trạng thái runner (${res.status})`);
  }
  return res.json();
}
