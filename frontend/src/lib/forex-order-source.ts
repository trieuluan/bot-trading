import type { LiveChartTick } from './c7-api';
import type { UnifiedPair } from './shell-config';
import type { UnifiedOrderRow } from '../types/brain';

export function matchesChartSource(market: string, environment: string, mode?: 'demo' | 'real'): boolean {
  return market !== 'forex' || (mode !== undefined && environment === (mode === 'real' ? 'live' : 'demo'));
}
export interface LiveOrderMetrics {
  order: UnifiedOrderRow;
  env: 'live' | 'demo' | 'paper' | 'shadow';
  isShadow: boolean;
  pnlMoney: number | null;
  pnlR: number | null;
  riskAmount: number | null;
  closePrice: number | null;
  currency: 'USDT' | 'USD';
}

export function computeLiveOrderMetrics(
  order: UnifiedOrderRow,
  pair: UnifiedPair,
  liveTick: LiveChartTick | null,
  accountMode?: 'demo' | 'real',
): LiveOrderMetrics {
  const rawEnv = (order.environment ?? 'paper').toLowerCase();
  const env: LiveOrderMetrics['env'] =
    rawEnv === 'live' || rawEnv === 'demo' || rawEnv === 'shadow' ? rawEnv : 'paper';
  const isShadow = env === 'shadow';
  const currency: 'USDT' | 'USD' = pair.market === 'futures' ? 'USDT' : 'USD';
  const side = order.side === 'long' ? 'long' : 'short';
  const dir = side === 'long' ? 1 : -1;

  let closePrice: number | null =
    typeof order.current_price === 'number' && Number.isFinite(order.current_price)
      ? order.current_price
      : null;

  const matchesSource = matchesChartSource(pair.market, env, accountMode);
  if (matchesSource && liveTick && liveTick.symbol === pair.symbol) {
    if (side === 'short') {
      const ask =
        typeof liveTick.ask === 'number' && Number.isFinite(liveTick.ask)
          ? liveTick.ask
          : typeof liveTick.price === 'number' && typeof liveTick.spread === 'number'
            ? liveTick.price + liveTick.spread
            : liveTick.price;
      if (typeof ask === 'number' && Number.isFinite(ask)) closePrice = ask;
    } else {
      const bid =
        typeof liveTick.bid === 'number' && Number.isFinite(liveTick.bid)
          ? liveTick.bid
          : liveTick.price;
      if (typeof bid === 'number' && Number.isFinite(bid)) closePrice = bid;
    }
  }

  const riskAmount =
    !isShadow && typeof order.risk_amount === 'number' && Number.isFinite(order.risk_amount)
      ? order.risk_amount
      : null;

  let pnlMoney: number | null =
    !isShadow && typeof order.floating_pnl === 'number' && Number.isFinite(order.floating_pnl)
      ? order.floating_pnl
      : null;
  let pnlR: number | null =
    typeof order.floating_r === 'number' && Number.isFinite(order.floating_r)
      ? order.floating_r
      : null;

  if (matchesSource && closePrice !== null && typeof order.entry === 'number' && Number.isFinite(order.entry)) {
    if (!isShadow && typeof order.usd_per_price_unit === 'number' && order.usd_per_price_unit > 0) {
      const comm = typeof order.commission === 'number' ? order.commission : 0;
      const swap = typeof order.swap === 'number' ? order.swap : 0;
      pnlMoney = dir * (closePrice - order.entry) * order.usd_per_price_unit + comm + swap;
      if (riskAmount && riskAmount > 0) {
        pnlR = pnlMoney / riskAmount;
      }
    } else if (typeof order.stop === 'number' && Math.abs(order.entry - order.stop) > 0) {
      const grossR = (dir * (closePrice - order.entry)) / Math.abs(order.entry - order.stop);
      pnlR = isShadow ? grossR - (order.cost_to_risk_r ?? 0) : grossR;
      if (!isShadow && riskAmount && riskAmount > 0) {
        pnlMoney = pnlR * riskAmount;
      }
    }
  }

  return {
    order,
    env,
    isShadow,
    pnlMoney,
    pnlR,
    riskAmount,
    closePrice,
    currency,
  };
}
