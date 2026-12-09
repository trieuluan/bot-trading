import { futuresHeaders } from './futures-symbol';
import type { Snapshot } from '../types/trading';

const REQUEST_TIMEOUT_MS = 5000;

export async function fetchDashboard(): Promise<Snapshot> {
  const response = await fetch('/api/dashboard', {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!response.ok) {
    throw new Error(`Dashboard request failed: ${response.status}`);
  }
  return response.json();
}

export async function setBotEnabled(enabled: boolean): Promise<void> {
  const response = await fetch('/api/bot/control', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!response.ok) {
    throw new Error(`Bot control request failed: ${response.status}`);
  }
}

export function fetchPaperWallet(): Promise<import('../types/paper').PaperWallet> {
  return paperRequest('/api/paper/wallet');
}
async function paperRequest(path: string, body?: object, symbol?: string) {
  const response = await fetch(path, {
    method: body ? 'POST' : 'GET',
    headers: {
      ...futuresHeaders(),
      ...(symbol ? { 'X-Futures-Symbol': symbol } : {}),
      ...(body ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(
      typeof data.detail === 'string' ? data.detail : `Yêu cầu thất bại (${response.status})`,
    );
  }
  return response.json();
}
export function openPaperOrder(order: {
  request_id: string;
  side: 'long' | 'short';
  notional: number;
  stop: number;
  target: number;
}): Promise<{ trade_id: number }> {
  return paperRequest('/api/paper/orders', order);
}
export function closePaperPosition(id: number, requestId: string): Promise<{ trade_id: number }> {
  return paperRequest(`/api/paper/positions/${id}/close`, {
    request_id: requestId,
  });
}

export function fetchPaperTradeCandles(id: number): Promise<import('../types/trading').Candle[]> {
  return paperRequest(`/api/paper/trades/${id}/candles`);
}

export async function fetchMexcCandles(
  before?: number,
  limit = 500,
): Promise<{ candles: import('../types/trading').Candle[]; has_more: boolean }> {
  const query = new URLSearchParams({ limit: String(limit) });
  if (before) query.set('before', String(before));
  const response = await fetch(`/api/workspaces/mexc_futures/candles?${query}`, {
    headers: futuresHeaders(),
    signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) {
    const failure = await response.json().catch(() => null);
    throw new Error(failure?.detail ?? 'Không tải được lịch sử nến; kéo trái để thử lại.');
  }
  return response.json();
}
