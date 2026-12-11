import type { BrainSensorSnapshot } from '../types/brain';

export type SetupQualityTier = 'aplus' | 'medium' | 'weak' | 'none';

export interface SetupQualityStyle {
  tier: SetupQualityTier;
  gradeLabel: string;
  compactGradeLabel: string;
  badgeClass: string;
  textClass: string;
  barColor: string;
}

export interface SetupQualityPillar {
  id: 'regime_er' | 'structure' | 'candle' | 'confluence';
  label: string;
  description: string;
  score: number | null;
  style: SetupQualityStyle;
}

export interface SetupQualityPenalty {
  costToRiskPct: number;
  factor: number;
  isHalved: boolean;
  prePenaltyQ: number | null;
  bannerText: string;
}

export interface SetupQualitySummary {
  q: number | null;
  style: SetupQualityStyle;
  summaryText: string;
  pillars: SetupQualityPillar[];
  penalty: SetupQualityPenalty | null;
}

type FeatureBag = BrainSensorSnapshot | Record<string, number | string | null | undefined> | null | undefined;

function toFiniteNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  return null;
}

function clamp01(value: number): number {
  return Math.max(0, Math.min(1, value));
}

export function getSetupQualityStyle(score: number | null): SetupQualityStyle {
  if (score === null || !Number.isFinite(score)) {
    return {
      tier: 'none',
      gradeLabel: '—',
      compactGradeLabel: '—',
      badgeClass: 'border-border-subtle bg-surface-2 text-text-muted',
      textClass: 'text-text-muted',
      barColor: 'var(--text-muted)',
    };
  }
  if (score >= 0.68) {
    return {
      tier: 'aplus',
      gradeLabel: 'A+',
      compactGradeLabel: 'A+',
      badgeClass: 'border-bull-border bg-bull-bg text-[var(--bull-text)]',
      textClass: 'text-[var(--bull-text)]',
      barColor: 'var(--bull)',
    };
  }
  if (score >= 0.45) {
    return {
      tier: 'medium',
      gradeLabel: 'Trung bình',
      compactGradeLabel: 'TB',
      badgeClass: 'border-warn-border bg-warn-bg text-[var(--warn-text)]',
      textClass: 'text-[var(--warn-text)]',
      barColor: 'var(--warn)',
    };
  }
  return {
    tier: 'weak',
    gradeLabel: 'Yếu',
    compactGradeLabel: 'Yếu',
    badgeClass: 'border-bear-border bg-bear-bg text-[var(--bear-text)]',
    textClass: 'text-[var(--bear-text)]',
    barColor: 'var(--bear)',
  };
}

function computeRegimeErPillarScore(features: FeatureBag): number | null {
  if (!features) return null;
  const er = toFiniteNumber(features.er_h4);
  const regime = typeof features.atr_regime === 'string' ? features.atr_regime : null;
  if (er === null && regime === null) return null;
  const regimeScore = regime === 'expansion' ? 1.0 : regime === 'contraction' ? 0.6 : 0.5;
  if (er !== null) {
    return clamp01(0.6 * er + 0.4 * regimeScore);
  }
  return regimeScore;
}

function describeRegimeEr(features: FeatureBag, score: number | null): string {
  const er = toFiniteNumber(features?.er_h4);
  const regime = typeof features?.atr_regime === 'string' ? features.atr_regime : null;
  const regimeText =
    regime === 'expansion'
      ? 'biên độ đang bung'
      : regime === 'contraction'
        ? 'biên độ đang nén'
        : 'biên độ trung tính';
  if (er !== null) {
    const erText = er >= 0.35 ? 'Xu hướng mượt' : er >= 0.2 ? 'Xu hướng ổn định' : 'Giá còn nhiễu';
    return `${erText}, ${regimeText}`;
  }
  if (score !== null) {
    return `Biên độ thị trường: ${regimeText}`;
  }
  return 'Chưa có dữ liệu pha thị trường';
}

function describeStructure(score: number | null): string {
  if (score === null) return 'Chưa có dữ liệu cấu trúc';
  if (score >= 0.68) return 'Vùng swing rõ, lực đẩy mạnh theo ATR';
  if (score >= 0.45) return 'Cấu trúc đạt ngưỡng, lực đẩy vừa phải';
  return 'Cấu trúc yếu hoặc vướng cản gần';
}

function describeCandle(score: number | null): string {
  if (score === null) return 'Chưa có dữ liệu nến xác nhận';
  if (score >= 0.68) return 'Thân chắc, đóng sát đỉnh/đáy (CLV cao)';
  if (score >= 0.45) return 'Thân nến khá, còn chút râu quét nhẹ';
  return 'Râu quét dài hoặc thân nến mỏng';
}

function describeConfluence(score: number | null): string {
  if (score === null) return 'Chưa có dữ liệu hợp lưu';
  if (score >= 0.68) return 'Khít vùng Fib/EMA, đồng thuận tiền tệ';
  if (score >= 0.45) return 'Hợp lưu mức trung bình';
  return 'Ít hợp lưu hoặc ngược sức mạnh tiền tệ';
}

export function extractSetupQuality(features: FeatureBag): SetupQualitySummary {
  const q = toFiniteNumber(features?.setup_quality_q);
  const style = getSetupQualityStyle(q);

  const regimeScore = computeRegimeErPillarScore(features);
  const structureScore = toFiniteNumber(features?.structure_quality);
  const candleScore = toFiniteNumber(features?.candle_quality);
  const confluenceScore = toFiniteNumber(features?.confluence_quality);

  const pillars: SetupQualityPillar[] = [
    {
      id: 'regime_er',
      label: 'Pha thị trường (ER / ATR)',
      description: describeRegimeEr(features, regimeScore),
      score: regimeScore,
      style: getSetupQualityStyle(regimeScore),
    },
    {
      id: 'structure',
      label: 'Cấu trúc cản & Sóng đẩy',
      description: describeStructure(structureScore),
      score: structureScore,
      style: getSetupQualityStyle(structureScore),
    },
    {
      id: 'candle',
      label: 'Nến xác nhận',
      description: describeCandle(candleScore),
      score: candleScore,
      style: getSetupQualityStyle(candleScore),
    },
    {
      id: 'confluence',
      label: 'Hợp lưu Fib/EMA & Tiền tệ',
      description: describeConfluence(confluenceScore),
      score: confluenceScore,
      style: getSetupQualityStyle(confluenceScore),
    },
  ];

  const c2r = toFiniteNumber(features?.cost_to_risk);
  let penalty: SetupQualityPenalty | null = null;
  if (q !== null && c2r !== null && c2r > 0.08) {
    const rawPenalty = Math.min(0.5, (c2r - 0.08) * 2.0);
    const factor = 1.0 - rawPenalty;
    const isHalved = factor <= 0.501;
    const prePenaltyQ = factor > 0 ? clamp01(q / factor) : null;
    const costPct = (c2r * 100).toFixed(1);
    const factorLabel = isHalved ? '× 0.5' : `× ${factor.toFixed(2)}`;
    const preLabel = prePenaltyQ !== null ? `${prePenaltyQ.toFixed(2)} ${factorLabel} = ` : '';
    const actionLabel = isHalved ? 'Đã chia đôi điểm Q' : 'Đã giảm điểm Q';
    penalty = {
      costToRiskPct: c2r * 100,
      factor,
      isHalved,
      prePenaltyQ,
      bannerText: `${actionLabel} (${preLabel}${q.toFixed(2)}) do tỷ lệ Phí/1R = ${costPct}% > 8.0%.`,
    };
  }

  let summaryText = 'Chưa có điểm chất lượng Q cho bản ghi này.';
  if (q !== null) {
    if (penalty) {
      const preText = penalty.prePenaltyQ !== null ? ` (${penalty.prePenaltyQ.toFixed(2)})` : '';
      summaryText = `Điểm gốc${preText} bị trừ do chi phí giao dịch Phí/1R vượt 8.0%.`;
    } else if (style.tier === 'aplus') {
      summaryText = 'Setup hội tụ tốt trên cả 4 trụ cột: cấu trúc rõ, nến đóng chắc và hợp lưu đẹp.';
    } else if (style.tier === 'medium') {
      summaryText = 'Đạt ngưỡng tham chiếu nhưng có điểm trừ ở độ mượt xu hướng hoặc nến/hợp lưu.';
    } else {
      summaryText = 'Nhiễu cao, râu nến dài hoặc thiếu hợp lưu ở thời điểm đóng nến.';
    }
  }

  return {
    q,
    style,
    summaryText,
    pillars,
    penalty,
  };
}
