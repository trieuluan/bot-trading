import type { UnifiedPair } from './shell-config';
import type { RiskCaps } from './risk-caps';
import type { Candle } from '../types/trading';
import type {
  AnalyticsSummaryResponse,
  BrainTimeframe,
  ChartTimeframe,
  PortfolioAccountSummary,
  UnavailableField,
  UnifiedOrderRow,
} from '../types/brain';

const REQUEST_TIMEOUT_MS = 8000;

export interface WorkspaceCandlesResult {
  candles: Candle[];
  rawCandles: Candle[];
  timeframe: ChartTimeframe;
  source: string;
  priceType: 'last' | 'bid' | 'ask';
  hasMore: boolean;
  backfillAvailable: boolean;
  nextBefore: number | null;
  isStale: boolean;
  lastCandleTime: number | null;
}

export function mergeSortedCandles(older: Candle[], current: Candle[]): Candle[] {
  const byTime = new Map<number, Candle>();
  for (const c of older) byTime.set(c.time, c);
  for (const c of current) byTime.set(c.time, c);
  return Array.from(byTime.values()).sort((a, b) => a.time - b.time);
}

function timeframeStepSeconds(timeframe: ChartTimeframe): number {
  if (timeframe === 'D1') return 86400;
  if (timeframe === 'H4') return 14400;
  if (timeframe === 'H1') return 3600;
  return 900;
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
 * Compute server-anchored countdown to the next M15, H1, H4, or D1 UTC candle close.
 */
export function computeNextCandleClose(
  timeframe: ChartTimeframe,
  serverOffsetMs = 0,
): {
  remainingText: string;
  nextCloseUtcIso: string;
  lastClosedUtcIso: string;
  nextCloseSec: number;
  lastClosedSec: number;
  remainingSeconds: number;
} {
  const stepSec = timeframeStepSeconds(timeframe);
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
    nextCloseUtcIso:
      new Date(nextCloseSec * 1000).toISOString().slice(0, 16).replace('T', ' ') + ' UTC',
    lastClosedUtcIso:
      new Date(lastClosedSec * 1000).toISOString().slice(0, 16).replace('T', ' ') + ' UTC',
    nextCloseSec,
    lastClosedSec,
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

export interface LiveFormingCandle {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
}

export interface LiveChartTick {
  symbol: string;
  status: 'connecting' | 'live' | 'waiting' | 'stale' | 'disconnected';
  price: number | null;
  bid: number | null;
  ask: number | null;
  spread: number | null;
  fundingRate: number | null;
  time: number | null;
  formingCandles: Partial<Record<ChartTimeframe, LiveFormingCandle>>;
}

function asFiniteNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function asFormingBar(raw: unknown): LiveFormingCandle | undefined {
  if (!raw || typeof raw !== 'object') return undefined;
  const r = raw as Record<string, unknown>;
  const time = asFiniteNumber(r.time);
  const open = asFiniteNumber(r.open);
  const high = asFiniteNumber(r.high);
  const low = asFiniteNumber(r.low);
  const close = asFiniteNumber(r.close);
  if (time === null || open === null || high === null || low === null || close === null) {
    return undefined;
  }
  return { time, open, high, low, close };
}

function normalizeLiveStatus(raw: unknown): LiveChartTick['status'] {
  if (raw === 'live' || raw === 'waiting' || raw === 'stale' || raw === 'disconnected') {
    return raw;
  }
  return 'waiting';
}

/**
 * Subscribe to the backend live SSE quote stream (WebSocket-backed for MEXC Futures and Exness Forex/Gold).
 */
export function subscribeLiveChartStream(
  pair: UnifiedPair,
  timeframe: ChartTimeframe,
  onTick: (tick: LiveChartTick) => void,
  accountMode?: 'demo' | 'real',
): () => void {
  if (typeof EventSource === 'undefined') {
    return () => {};
  }

  const url =
    pair.market === 'futures'
      ? `/api/workspaces/mexc_futures/quotes/stream?symbol=${encodeURIComponent(pair.symbol)}`
      : `/api/workspaces/exness_forex/quotes/stream?symbol=${encodeURIComponent(pair.symbol)}&purpose=chart&frame=${
          timeframe === 'M15' ? '15m' : timeframe === 'H1' ? '1h' : '4h'
        }`;

  const es = new EventSource(url);
  let closed = false;

  onTick({
    symbol: pair.symbol,
    status: 'connecting',
    price: null,
    bid: null,
    ask: null,
    spread: null,
    fundingRate: null,
    time: null,
    formingCandles: {},
  });

  es.onmessage = (event) => {
    if (closed) return;
    try {
      const payload = JSON.parse(event.data) as Record<string, unknown>;
      if (pair.market === 'forex' && payload.account_mode !== accountMode) return;
      const status = normalizeLiveStatus(payload.status);
      const q =
        payload.quote && typeof payload.quote === 'object'
          ? (payload.quote as Record<string, unknown>)
          : null;
      const bid = asFiniteNumber(q?.bid);
      const ask = asFiniteNumber(q?.ask);
      const price =
        pair.market === 'futures'
          ? (asFiniteNumber(q?.price) ?? bid)
          : (bid ?? asFiniteNumber(q?.ask));
      const spread = bid !== null && ask !== null && ask >= bid ? ask - bid : null;
      const fundingRate = asFiniteNumber(q?.funding_rate);
      const tickTime = asFiniteNumber(q?.time);

      const formingCandles: Partial<Record<ChartTimeframe, LiveFormingCandle>> = {};
      const candlesObj =
        payload.candles && typeof payload.candles === 'object'
          ? (payload.candles as Record<string, unknown>)
          : null;

      if (pair.market === 'futures' && candlesObj) {
        const m15 = asFormingBar(candlesObj['15m']);
        const h1 = asFormingBar(candlesObj['1h']);
        const h4 = asFormingBar(candlesObj['4h']);
        const d1 = asFormingBar(candlesObj['1d']);
        if (m15) formingCandles.M15 = m15;
        if (h1) formingCandles.H1 = h1;
        if (h4) formingCandles.H4 = h4;
        if (d1) formingCandles.D1 = d1;
      } else if (pair.market === 'forex' && candlesObj) {
        const pickExnessLast = (key: string): LiveFormingCandle | undefined => {
          const arr = candlesObj[key];
          if (!Array.isArray(arr) || arr.length === 0) return undefined;
          const last = arr[arr.length - 1] as Record<string, unknown> | undefined;
          if (!last || typeof last !== 'object') return undefined;
          const t = asFiniteNumber(last.time);
          const sideObj =
            last.bid && typeof last.bid === 'object'
              ? (last.bid as Record<string, unknown>)
              : undefined;
          if (t === null || !sideObj) return undefined;
          return asFormingBar({ time: t, ...sideObj });
        };
        const m15 = pickExnessLast('15m');
        const h1 = pickExnessLast('1h');
        const h4 = pickExnessLast('4h');
        if (m15) formingCandles.M15 = m15;
        if (h1) formingCandles.H1 = h1;
        if (h4) formingCandles.H4 = h4;
      }

      onTick({
        symbol: pair.symbol,
        status,
        price,
        bid,
        ask,
        spread,
        fundingRate,
        time: tickTime,
        formingCandles,
      });
    } catch {
      // Ignore malformed SSE payload chunks
    }
  };

  es.onerror = () => {
    if (closed) return;
    onTick({
      symbol: pair.symbol,
      status: 'disconnected',
      price: null,
      bid: null,
      ask: null,
      spread: null,
      fundingRate: null,
      time: null,
      formingCandles: {},
    });
  };

  return () => {
    closed = true;
    es.close();
  };
}

export async function fetchWorkspaceCandles(
  pair: UnifiedPair,
  timeframe: ChartTimeframe,
  limit = 360,
  before?: number | null,
  accountMode?: 'demo' | 'real',
): Promise<WorkspaceCandlesResult> {
  const workspaceId = pair.market === 'futures' ? 'mexc_futures' : 'exness_forex';
  const priceType: 'last' | 'bid' = pair.market === 'futures' ? 'last' : 'bid';
  const apiTimeframe = timeframe === 'M15' ? '15m' : timeframe === 'H1' ? '1h' : '4h';
  const fetchLimit = timeframe === 'D1' ? Math.min(2400, limit * 6) : limit;

  const query = new URLSearchParams({
    timeframe: apiTimeframe,
    price_type: priceType,
    limit: String(fetchLimit),
    symbol: pair.symbol,
  });
  if (typeof before === 'number' && Number.isFinite(before) && before > 0) {
    query.set('before', String(Math.floor(before)));
  }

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
    throw new Error(err?.detail ?? `Không tải được nến ${pair.display} (${res.status})`);
  }

  const data = await res.json();
  if (pair.market === 'forex' && data.account_mode !== accountMode) {
    throw new Error('Nguồn nến Forex đã thay đổi.');
  }
  const rawCandles: Candle[] = Array.isArray(data.candles) ? data.candles : [];
  const candles = timeframe === 'D1' ? aggregateH4ToD1(rawCandles) : rawCandles;
  const lastCandleTime = candles.length > 0 ? candles[candles.length - 1].time : null;
  const stepSec = timeframeStepSeconds(timeframe);
  const nowSec = Math.floor(Date.now() / 1000);
  const isStale = lastCandleTime !== null && nowSec - lastCandleTime > Math.max(stepSec * 3, 3600);
  const backfillAvailable =
    typeof data.backfill_available === 'boolean' ? data.backfill_available : true;
  const hasMore = Boolean(data.has_more) && (rawCandles.length > 0 || backfillAvailable);
  const rawNextBefore =
    typeof data.next_before === 'number'
      ? data.next_before
      : rawCandles.length > 0
        ? rawCandles[0].time
        : typeof before === 'number' && Number.isFinite(before) && before > 0
          ? Math.floor(before)
          : null;

  return {
    candles,
    rawCandles,
    timeframe,
    source: workspaceId,
    priceType,
    hasMore,
    backfillAvailable,
    nextBefore: hasMore ? rawNextBefore : null,
    isStale,
    lastCandleTime,
  };
}

export async function fetchForexAccountMode(symbol: string): Promise<'demo' | 'real'> {
  const query = new URLSearchParams({ symbol });
  const response = await fetch(`/api/workspaces/exness_forex/dashboard?${query}`, {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!response.ok) throw new Error('Không tải được nguồn Forex.');
  const data = await response.json();
  if (data.account_mode !== 'demo' && data.account_mode !== 'real') {
    throw new Error('Không xác định được nguồn Forex.');
  }
  return data.account_mode;
}

export async function fetchUnifiedOrders(params: {
  symbol?: string;
  market?: string;
  environment?: string;
  side?: string;
  status?: string;
  strategy?: string;
  offset?: number;
  limit?: number;
}): Promise<{ items: UnifiedOrderRow[]; total: number; offset: number; limit: number }> {
  const query = new URLSearchParams();
  if (params.symbol) query.set('symbol', params.symbol);
  if (params.market && params.market !== 'all') query.set('market', params.market);
  if (params.environment && params.environment !== 'all') {
    query.set('environment', params.environment);
  }
  if (params.side && params.side !== 'all') query.set('side', params.side);
  if (params.status && params.status !== 'all') query.set('status', params.status);
  if (params.strategy) query.set('strategy', params.strategy);
  if (typeof params.offset === 'number') query.set('offset', String(params.offset));
  query.set('limit', String(params.limit ?? 25));

  const res = await fetch(`/api/orders/unified?${query}`, {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    throw new Error(`Không tải được sổ lệnh unified (${res.status})`);
  }
  return res.json();
}

export interface OrderReplayCandlesResponse {
  candles: Candle[];
  current_price?: number | null;
  source: string;
  timeframe: string;
}

export async function fetchUnifiedOrderCandles(
  orderId: string,
): Promise<OrderReplayCandlesResponse> {
  const res = await fetch(`/api/orders/unified/${encodeURIComponent(orderId)}/candles`, {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    throw new Error(`Không tải được nến replay cho lệnh (${res.status})`);
  }
  return res.json();
}

export async function fetchAnalyticsSummary(
  environment = 'all',
): Promise<AnalyticsSummaryResponse> {
  const res = await fetch(`/api/analytics/summary?environment=${encodeURIComponent(environment)}`, {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    throw new Error(`Không tải được tóm tắt hiệu suất (${res.status})`);
  }
  return res.json();
}

export async function fetchPortfolioOverview(environment = 'all'): Promise<{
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
  as_of?: number | null;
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

export interface RiskEnvPairExposure {
  symbol: string;
  side: string;
  risk_amount: number;
  risk_pct: number;
  count: number;
  stop_on_broker: boolean;
}

export interface RiskEnvCurrencyLeg {
  currency: string;
  direction: 'Long' | 'Short';
  count: number;
  cap: number;
}

export interface RiskEnvironmentTelemetry {
  environment: RuntimeEnvId;
  account_id: string | null;
  currency: string;
  equity: number | null;
  baseline_equity: number | null;
  baseline_source: string;
  epoch_id: number | null;
  caps: {
    risk_per_trade_pct: number;
    risk_per_pair_pct: number;
    risk_total_pct: number;
    beta_max: number;
    gross_max: number;
    daily_loss_pct: number;
    daily_loss_mode: 'would_halt' | 'halt';
  };
  open_count: number;
  pending_count: number;
  staging_count: number;
  risk_used_amount: number;
  risk_used_pct: number;
  daily_loss_pct: number;
  notional_amount: number;
  notional_ratio: number;
  pair_breakdown: RiskEnvPairExposure[];
  cluster: {
    kind: 'btc_beta' | 'currency';
    beta_long: number;
    beta_short: number;
    beta_max: number;
    currency_legs: RiskEnvCurrencyLeg[];
  };
  c6: {
    stop_management_available: boolean | null;
    sl_covered_count: number;
    active_count: number;
  };
}

export interface RiskEnvironmentsResponse {
  as_of: number;
  halted: boolean;
  environments: Record<RuntimeEnvId, RiskEnvironmentTelemetry>;
}

export async function fetchRiskEnvironments(): Promise<RiskEnvironmentsResponse> {
  const res = await fetch('/api/risk/environments', {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    throw new Error(`Không tải được telemetry rủi ro từng môi trường (${res.status})`);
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

export type RuntimeEnvId = 'futures_paper' | 'forex_demo' | 'forex_live';
export type RuntimeControlMode = 'open' | 'manage_only';

export interface RuntimeControlItem {
  environment: RuntimeEnvId;
  enabled: boolean;
  mode: RuntimeControlMode;
  changed_by: string | null;
  changed_at: string | null;
  reason: string | null;
}

export interface ForexAccountsMap {
  forex_demo?: string | null;
  forex_live?: string | null;
}

export interface AccountCapitalSnapshot {
  environment: RuntimeEnvId;
  account_id: string | null;
  currency: string | null;
  balance: number | null;
  equity: number | null;
  initial_balance: number | null;
  unrealized_pnl: number | null;
  used_margin: number | null;
  free_margin: number | null;
  open_positions: number;
  risk_per_trade_pct: number;
  risk_cap_pct: number;
  risk_per_trade_amount: number | null;
  risk_cap_amount: number | null;
  synced_at: number | null;
  equity_provenance?: string;
}

export type AccountCapitalsMap = Partial<Record<RuntimeEnvId, AccountCapitalSnapshot>>;

export function formatAccountMoney(
  value: number | null | undefined,
  currency?: string | null,
  opts?: { signed?: boolean; fallback?: string },
): string {
  const fallback = opts?.fallback ?? '—';
  if (typeof value !== 'number' || !Number.isFinite(value)) return fallback;
  const ccy = (currency ?? 'USD').toUpperCase();
  const abs = Math.abs(value).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  const sign = value < 0 ? '-' : opts?.signed && value > 0 ? '+' : '';
  if (ccy === 'USD') return `${sign}$${abs}`;
  return `${sign}${abs} ${ccy}`;
}

export interface RuntimeControlsResponse {
  controls: RuntimeControlItem[];
  halt: {
    latched: boolean;
    reason: string | null;
  };
  active_forex_environment?: 'forex_demo' | 'forex_live';
  forex_accounts?: ForexAccountsMap;
  account_capitals?: AccountCapitalsMap;
}

export interface ControlActionPayload {
  confirmation_token?: string;
  idempotency_key?: string;
  confirm_environment?: string;
  reason?: string;
}

export interface ControlActionResponse {
  confirmation_required: boolean;
  confirmation_token?: string;
  expires_in_seconds?: number;
  requires_typed_environment?: boolean;
  will_auto_stop?: RuntimeEnvId | null;
  auto_stopped?: RuntimeEnvId | null;
  active_forex_environment?: 'forex_demo' | 'forex_live';
  replayed?: boolean;
  environment?: RuntimeEnvId;
  enabled?: boolean;
  halted?: boolean;
}

export function createIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `ctrl-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

export type RuntimeDisplayState = 'running' | 'manage_only' | 'stopped' | 'unavailable';

export interface RuntimeControlDisplay {
  state: RuntimeDisplayState;
  label: string;
  shortLabel: string;
  isOpen: boolean;
  haltedBlocked: boolean;
}

export function getRuntimeControlDisplay(
  control: RuntimeControlItem | undefined,
  halted: boolean,
  error?: string | null,
): RuntimeControlDisplay {
  if (!control) {
    return {
      state: 'unavailable',
      label: error ? 'Lỗi API' : 'Chờ API',
      shortLabel: error ? 'Lỗi' : 'Chờ API',
      isOpen: false,
      haltedBlocked: halted,
    };
  }
  const isOpen = Boolean(control.enabled && control.mode === 'open');
  if (isOpen) {
    return {
      state: 'running',
      label: halted ? 'Đang chạy · HALT chặn' : 'Đang chạy',
      shortLabel: halted ? 'HALT chặn' : 'Đang chạy',
      isOpen: true,
      haltedBlocked: halted,
    };
  }
  if (control.mode === 'manage_only') {
    return {
      state: 'manage_only',
      label: 'Chỉ quản lý',
      shortLabel: 'Chỉ quản lý',
      isOpen: false,
      haltedBlocked: halted,
    };
  }
  return {
    state: 'stopped',
    label: 'Đã dừng',
    shortLabel: 'Đã dừng',
    isOpen: false,
    haltedBlocked: halted,
  };
}

export async function fetchRuntimeControls(): Promise<RuntimeControlsResponse> {
  const res = await fetch('/api/controls', {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    const body = (await res.json().catch(() => null)) as { detail?: string } | null;
    const detail = body?.detail ? `: ${body.detail}` : '';
    throw new Error(`HTTP ${res.status}${detail}`);
  }
  return res.json();
}

export interface DataCoverageCandleItem {
  source: string;
  workspace_id?: string;
  symbol: string;
  timeframe: string;
  price_type?: string;
  min_time: number | null;
  max_time: number | null;
  count: number;
  provenance: string;
}

export interface DataCoverageGapAudit {
  workspace_id: string;
  symbol: string;
  count: number;
  last_checked_at: number | string | null;
}

export interface DataCoverageResponse {
  candles: DataCoverageCandleItem[];
  gaps: {
    audits: DataCoverageGapAudit[];
    source: string;
    note: string;
  };
  funding: UnavailableField;
  spread: UnavailableField;
  swap: UnavailableField;
}

export async function fetchDataCoverage(): Promise<DataCoverageResponse> {
  const res = await fetch('/api/data/coverage', {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    throw new Error(`Không tải được độ phủ dữ liệu (${res.status})`);
  }
  return res.json();
}

export async function postRuntimeControlAction(
  environment: RuntimeEnvId,
  action: 'start' | 'stop',
  payload: ControlActionPayload = {},
): Promise<ControlActionResponse> {
  const res = await fetch(`/api/controls/${encodeURIComponent(environment)}/${action}`, {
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

// --- Per-environment risk caps (UI1 + multi-env): epochs, edit only while target env is stopped --------
export interface RiskCapEpoch {
  id: number;
  environment?: import('./risk-caps').RiskCapEnvId;
  created_at: string;
  created_by: string;
  reason: string | null;
  caps: RiskCaps;
  above_default: boolean;
  prev_epoch_id: number | null;
  run_seconds: number;
}

export interface RiskCapsState {
  environment?: import('./risk-caps').RiskCapEnvId;
  defaults: RiskCaps;
  current: RiskCapEpoch;
  history: RiskCapEpoch[];
  locked: boolean;
}

export interface RiskCapsPayload extends RiskCaps {
  reason?: string;
  confirmation_token?: string;
  idempotency_key?: string;
  confirm_above_default?: boolean;
  confirm_environment?: string;
  revert_to_epoch?: number;
}

export interface RiskCapsResponse {
  confirmation_required: boolean;
  confirmation_token?: string;
  expires_in_seconds?: number;
  above_default?: string[];
  requires_typed_environment?: boolean;
  replayed?: boolean;
  epoch?: RiskCapEpoch;
}

async function capsError(res: Response): Promise<Error> {
  const body = (await res.json().catch(() => null)) as { detail?: string } | null;
  return new Error(`HTTP ${res.status}${body?.detail ? `: ${body.detail}` : ''}`);
}

export async function fetchRiskCaps(
  environment: import('./risk-caps').RiskCapEnvId = 'futures_paper',
): Promise<RiskCapsState> {
  const res = await fetch(`/api/controls/${encodeURIComponent(environment)}/caps`, {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) throw await capsError(res);
  return res.json();
}

export async function postRiskCaps(
  payload: RiskCapsPayload,
  environment: import('./risk-caps').RiskCapEnvId = 'futures_paper',
): Promise<RiskCapsResponse> {
  const res = await fetch(`/api/controls/${encodeURIComponent(environment)}/caps`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw await capsError(res);
  return res.json();
}

export interface BrainStrategyVenueStats {
  trades: number;
  open?: number;
  staging?: number;
  win_rate: number | null;
  mean_r: number | null;
}

export interface BrainStrategyApiItem {
  id: string;
  version: string;
  config_hash: string;
  config_schema: Record<string, unknown>;
  requires: string[];
  timeframe: BrainTimeframe;
  forward_days: number;
  execution_policy?: import('../types/brain').ExecutionPolicySummary;
  paper: BrainStrategyVenueStats;
  demo: BrainStrategyVenueStats;
  shadow_counterfactual: BrainStrategyVenueStats;
  would_block_count: number;
  room_to_run_blocked_count?: number;
  baseline_2r_comparison?: import('../types/brain').Baseline2RComparison;
}

export async function fetchBrainOverview(): Promise<{
  as_of: number;
  pairs: Parameters<typeof import('./brain-data').mapBrainOverviewResponse>[0];
}> {
  const res = await fetch('/api/brain/overview', {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    throw new Error(`Không tải được Bot Brain overview (${res.status})`);
  }
  return res.json();
}

export interface BrainTraceDetailResponse {
  found: boolean;
  trace_id: string | null;
  evaluation_id?: string | null;
  symbol?: string;
  market?: string;
  strategy_id?: import('../types/brain').StrategyId;
  as_of?: string;
  as_of_ts?: number | null;
  mode?: string | null;
  order_id?: string | null;
  label?: Record<string, unknown> | null;
  evaluation: import('./brain-data').RawApiStrategyEval | null;
}

export async function fetchBrainTraceDetail(params: {
  traceId?: string | null;
  orderId?: string | null;
  symbol?: string;
  strategy?: string | null;
  asOf?: number | null;
}): Promise<BrainTraceDetailResponse> {
  const query = new URLSearchParams();
  if (params.traceId) query.set('trace_id', params.traceId);
  if (params.orderId) query.set('order_id', params.orderId);
  if (params.symbol) query.set('symbol', params.symbol);
  if (params.strategy) query.set('strategy', params.strategy);
  if (typeof params.asOf === 'number' && Number.isFinite(params.asOf)) {
    query.set('as_of', String(Math.floor(params.asOf)));
  }
  const res = await fetch(`/api/brain/trace?${query}`, {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    throw new Error(`Không tải được chi tiết trace (${res.status})`);
  }
  return res.json();
}

export async function fetchBrainStrategies(): Promise<{
  strategies: BrainStrategyApiItem[];
}> {
  const res = await fetch('/api/brain/strategies', {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    throw new Error(`Không tải được thống kê chiến thuật (${res.status})`);
  }
  return res.json();
}
