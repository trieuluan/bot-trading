import { formatAccountMoney } from './c7-api.ts';

export function stopLabelSuffix(stop: number, initialStop: number | null | undefined, trailActivated: boolean | undefined, entry: number | null, riskDist: number, posSign: number, riskAmount: number | null, usdPerPriceUnit: number | null, currency: string, showMoney: boolean): string {
  const moved = Boolean(trailActivated || (initialStop != null && Math.abs(stop - initialStop) > 1e-9));
  const slR = !moved ? -1 : entry !== null && Number.isFinite(entry) && Number.isFinite(stop) && Number.isFinite(riskDist) && riskDist > 0 && posSign !== 0 ? (posSign * (stop - entry)) / riskDist : null;
  if (slR === null || !Number.isFinite(slR)) return '';
  const rLabel = moved ? `${slR > 0 ? '+' : slR < 0 ? '-' : ''}${Math.abs(slR).toFixed(2)}R` : '-1R';
  const amount = moved && entry !== null && usdPerPriceUnit != null && Number.isFinite(usdPerPriceUnit) && usdPerPriceUnit > 0
    ? posSign * (stop - entry) * usdPerPriceUnit
    : riskAmount != null && Number.isFinite(riskAmount) && riskAmount > 0 ? slR * riskAmount : null;
  const money = showMoney && amount !== null && Number.isFinite(amount)
    ? ` · ${formatAccountMoney(amount, currency, { signed: true })}` : '';
  return ` ${rLabel}${money}`;
}
