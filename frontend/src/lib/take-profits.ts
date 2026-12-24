import type { ExecutionPlanView } from '../types/brain';

type Part = NonNullable<ExecutionPlanView['take_profits']>[number];

export function takeProfitText(parts: Part[], target: number | null, single: boolean, format: (price: number) => string) {
  if (single) {
    const price = parts.at(-1)?.price ?? target;
    return `1 chân (min lot)${price != null ? ` · TP @ ${format(price)}` : ''}`;
  }
  if (parts.length) return parts.map((part) => `${part.label} ${(part.fraction * 100).toFixed(0)}% @ ${part.price == null ? '—' : format(part.price)} · ${part.not_opened ? 'Không mở' : part.done ? 'Đã chốt' : 'Chưa chốt'}`).join(' · ');
  return target != null ? `TP @ ${format(target)}` : 'Chưa có dữ liệu';
}

export function policyTakeProfitText(part: { fraction: number; r: number | null }) {
  return `${(part.fraction * 100).toFixed(0)}% ${part.r == null ? '@ mục tiêu' : `@${part.r}R`}`;
}

export function takeProfitMetrics(parts: Part[], entry: number | null, risk: number, direction: number, riskAmount: number | null) {
  const openedFraction = parts.filter((part) => !part.not_opened).reduce((sum, part) => sum + part.fraction, 0);
  return parts.map((part) => {
    const r = entry != null && Number.isFinite(entry) && part.price != null && Number.isFinite(part.price)
      && Number.isFinite(risk) && risk > 0 && (direction === 1 || direction === -1)
      ? direction * (part.price - entry) / risk : null;
    const money = r != null && !part.not_opened && openedFraction > 0 && riskAmount != null && Number.isFinite(riskAmount)
      ? r * part.fraction / openedFraction * riskAmount : null;
    return { r, money };
  });
}
