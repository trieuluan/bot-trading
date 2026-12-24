import { formatPairPrice } from './brain-data';
import type {
  ChecklistBlock,
  EvalState,
  PairBrainOverview,
  StrategyEvaluation,
  StrategyId,
} from '../types/brain';

export type StepTone = 'ok' | 'warn' | 'err' | 'info' | 'idle';

export interface TooltipSpec {
  title: string;
  description: string;
  benchmark?: string;
  rawCode?: string;
}

export interface PipelineStepView {
  id: string;
  title: string;
  badge: string;
  sub: string;
  tone: StepTone;
  tooltip: TooltipSpec;
}

export interface SensorChipView {
  id: string;
  label: string;
  tone: StepTone;
  tooltip: TooltipSpec;
}

export interface FormattedChecklistView {
  title: string;
  rawId: string;
  chips: string[];
  expectedText: string;
  reasonText: string;
  notApplicable: boolean;
  tooltip: TooltipSpec;
}

export interface ShadowTraceSummary {
  orderId: string;
  traceId: string;
  side: 'long' | 'short' | null;
  entry: number | null;
  stop: number | null;
  target: number | null;
  rValue: number | null;
  isFloating: boolean;
  isClosed: boolean;
  openedAt: number | null;
}

export interface TraceOrderCellView {
  kind: 'real' | 'shadow' | 'none';
  label: string;
  rValue?: number | null;
}

export interface StrategyVerdictView {
  badgeText: string;
  badgeTone: 'bull' | 'warn' | 'err' | 'info' | 'idle' | 'shadow';
  title: string;
  detail: string;
}

export function isShadowOrderRow(order: {
  environment?: string | null;
  is_shadow_tracking?: boolean | null;
}): boolean {
  return (order.environment ?? '').toLowerCase() === 'shadow' || Boolean(order.is_shadow_tracking);
}

export function resolveActiveOverlayOrder<
  T extends {
    environment?: string | null;
    is_shadow_tracking?: boolean | null;
    strategy?: string | null;
  },
>(params: {
  inspectedOrder: T | null;
  hasInspectedFocus: boolean;
  pairActiveOrders: T[];
  selectedStrategyId: StrategyId;
}): T | null {
  const { inspectedOrder, hasInspectedFocus, pairActiveOrders, selectedStrategyId } = params;
  if (inspectedOrder) return inspectedOrder;
  if (hasInspectedFocus) return null;
  return (
    pairActiveOrders.find(
      (o) => !isShadowOrderRow(o) && (o.strategy ?? '').split(' ')[0] === selectedStrategyId,
    ) ?? null
  );
}

export function sanitizeEvaluationForShadowPipeline(
  evaluation: StrategyEvaluation,
  isShadowInspection: boolean,
): StrategyEvaluation {
  if (!isShadowInspection || !evaluation.execution) return evaluation;
  const status = evaluation.execution.position_status;
  if (status !== 'open' && status !== 'staging') return evaluation;
  return {
    ...evaluation,
    execution: {
      ...evaluation.execution,
      position_status: 'shadow_tracking',
      order_ticket: null,
      position_id: null,
    },
  };
}

export function stepToneClasses(tone: StepTone): string {
  switch (tone) {
    case 'ok':
      return 'border-bull-border bg-bull-bg/45';
    case 'warn':
      return 'border-warn-border bg-warn-bg/45';
    case 'err':
      return 'border-bear-border bg-bear-bg/45';
    case 'info':
      return 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)]';
    default:
      return 'border-border-base bg-surface-2';
  }
}

export function formatEvalStateVi(state: EvalState): string {
  switch (state) {
    case 'ready':
      return 'Sẵn sàng vào lệnh';
    case 'blocked':
      return 'Bị chặn';
    case 'no_signal':
      return 'Chưa có tín hiệu';
    case 'unavailable':
      return 'Chưa đủ dữ liệu';
    default:
      return 'Không hợp lệ';
  }
}

export function formatEvalStateCompactVi(state: EvalState, side?: 'long' | 'short' | null): string {
  switch (state) {
    case 'ready':
      return side ? `Sẵn sàng · ${side.toUpperCase()}` : 'Sẵn sàng';
    case 'blocked':
      return 'Bị chặn';
    case 'no_signal':
      return 'Chưa có tín hiệu';
    case 'unavailable':
      return 'Chưa đủ dữ liệu';
    default:
      return 'Không hợp lệ';
  }
}

export function formatTpSourceVi(src: string | null | undefined): string {
  switch (src) {
    case 'structure':
      return 'TP trước cản H4/D1';
    case 'fallback_2r':
      return 'Mặc định 2R';
    case 'blocked_room_to_run':
      return 'Không đặt (vướng cản)';
    case 'native':
      return 'Theo chiến thuật gốc';
    default:
      return src ?? '2R';
  }
}

export function formatFillReasonVi(reason: string | null | undefined): string {
  switch (reason) {
    case 'pullback_fill':
      return 'Khớp nhịp hồi đẹp';
    case 'market_fallback_breakout':
      return 'Khớp đuổi sóng mạnh';
    case 'market_fallback_timeout':
      return 'Khớp hết giờ chờ';
    default:
      return reason ?? 'Đã khớp';
  }
}

export function formatBlockedReasonVi(reason: string | null | undefined): string {
  if (!reason) return '—';
  const r2r = reason.match(/^room_to_run:([\d.]+)R<([\d.]+)R$/i);
  if (r2r) {
    return `Sát cản H4/D1: còn ${r2r[1]}R (cần >= ${r2r[2]}R)`;
  }
  if (reason === 'C6 not passed') return 'Chưa xác minh quyền SL sàn Demo (C6)';
  if (reason === 'pair occupied' || reason === 'pair already occupied')
    return 'Cặp này đang có lệnh mở';
  if (reason === 'plugin already holds this pair') return 'Chiến thuật đang giữ lệnh trên cặp này';
  if (reason === 'order risk limit') return 'Vượt trần rủi ro 1 lệnh';
  if (reason === 'portfolio risk limit') return 'Chạm trần tổng rủi ro ví (4%)';
  if (reason === 'pair risk limit') return 'Chạm trần rủi ro trên 1 cặp (2%)';
  if (reason === 'currency direction limit') return 'Chạm trần 3 lệnh cùng chiều đồng tiền';
  if (reason === 'BTC-beta direction limit') return 'Chạm trần 3 lệnh cùng chiều nhóm BTC';
  if (reason === 'gross notional limit') return 'Chạm trần đòn bẩy danh nghĩa (2x)';
  if (reason === 'brain_gate:macro_window') return 'Chặn bởi lịch tin mạnh USD (±4h)';
  if (reason === 'brain_gate:rollover_window') return 'Chặn khung giao phiên qua đêm (21–23h UTC)';
  if (reason === 'brain_gate:high_cost_to_risk') return 'Chặn do phí + spread cao (> 8% rủi ro)';
  if (reason.startsWith('epoch pending')) return 'Chờ nến H4 kế để áp trần rủi ro mới';
  if (reason.startsWith('missing_candle')) return 'Thiếu chuỗi nến liên tục (khóa an toàn)';
  if (reason.startsWith('health:')) return 'Tạm dừng vào mới do trễ giá hoặc nến';
  if (reason.startsWith('brain_gate:'))
    return `Cổng vật lý chặn (${reason.slice('brain_gate:'.length)})`;
  return reason;
}

export function formatWouldBlockVi(code: string, costToRisk?: number | null): string {
  if (code === 'high_cost_to_risk') {
    return typeof costToRisk === 'number'
      ? `Phí/Spread cao (${(costToRisk * 100).toFixed(1)}% > 8%)`
      : 'Phí/Spread cao (> 8%)';
  }
  if (code === 'macro_window') return 'Gần tin mạnh USD (±4h)';
  if (code === 'rollover_window') return 'Giờ giao phiên (21–23h UTC)';
  return code;
}

export function formatOrderSizeVi(size: number | null, unit: string, isDraft: boolean): string {
  if (size === null || !Number.isFinite(size) || size <= 0) return 'Không mở lệnh';
  const prefix = isDraft ? 'Nháp: ' : '';
  if (unit === 'lot') {
    if (size < 0.01) return `${prefix}~${size.toFixed(3)} lot (< 0.01 min)`;
    return `${prefix}${size.toFixed(2)} lot`;
  }
  const formatted = size >= 100 ? size.toFixed(1) : size >= 1 ? size.toFixed(3) : size.toFixed(4);
  return `${prefix}${Number(formatted)} ${unit}`;
}

export function strategyTooltip(id: StrategyId, timeframe: string): TooltipSpec {
  switch (id) {
    case 'donchian_ts_momentum':
      return {
        title: `Donchian TS Momentum (${timeframe})`,
        description:
          'Chiến thuật bám xu hướng theo phá vỡ đỉnh/đáy 20 nến H4. Thoát lệnh động khi đóng nến ngược kênh 10 nến (không đặt TP cố định).',
        benchmark: 'Cần >= 55 nến H4 · Miễn kiểm tra cản (Room-to-Run)',
        rawCode: 'donchian_ts_momentum',
      };
    case 'ema_pullback':
      return {
        title: `EMA 50/200 Pullback (${timeframe})`,
        description:
          'Bắt nhịp hồi về EMA 50 theo xu hướng lớn EMA 50/200 trên H4. Kiểm tra thoáng cản >= 1.2R, vào lệnh qua M15, chốt theo kế hoạch; mục tiêu cuối theo cản hoặc mức dự phòng.',
        benchmark: 'Cần >= 201 nến H4 · Dư địa cản >= 1.20R',
        rawCode: 'ema_pullback',
      };
    case 'bb_squeeze_breakout':
      return {
        title: `Bollinger Squeeze Breakout (${timeframe})`,
        description:
          'Đo trạng thái dải Bollinger nén hẹp nhất trong 100 nến H4 rồi đánh bung ra ngoài biên. Kiểm tra cản >= 1.2R và rình M15 tối đa 4 nến.',
        benchmark: 'Cần >= 121 nến H4 · Dư địa cản >= 1.20R',
        rawCode: 'bb_squeeze_breakout',
      };
    case 'rsi2_mean_reversion':
      return {
        title: `RSI-2 Mean Reversion (${timeframe})`,
        description:
          'Bắt nhịp quá bán/quá mua ngắn hạn (RSI(2) < 10 hoặc > 90) thuận theo xu hướng dài hạn SMA 200 trên khung Ngày (D1). Thoát khi cắt lại SMA 5 hoặc tối đa 5 ngày.',
        benchmark: 'Cần >= 201 nến D1 · Canh điểm vào trên H1 (4 nến)',
        rawCode: 'rsi2_mean_reversion',
      };
  }
}

export function formatShortOrderId(raw: string | number | null | undefined): string {
  if (raw === null || raw === undefined) return 'null';
  const s = String(raw).trim();
  if (!s) return 'null';
  const clean = s.startsWith('pending:') ? s.slice('pending:'.length) : s;
  return clean.length > 12 ? `#${clean.slice(0, 8)}…` : `#${clean}`;
}

export function resolveBrainPositionBadge(
  evaluation: StrategyEvaluation,
  isClosed = false,
  isShadowInspection = false,
) {
  if (isClosed || isShadowInspection) return null;
  const execution = evaluation.execution;
  const status = execution?.position_status;
  if (status !== 'open' && status !== 'staging') return null;
  const rawId = execution?.order_ticket || execution?.position_id;
  const ticket = rawId ? formatShortOrderId(rawId) : '';
  return {
    label: `${status === 'open' ? 'Đang giữ lệnh' : 'Đang canh vào'}${ticket ? ` ${ticket}` : ''}`,
    subtitle:
      status === 'open'
        ? `Đánh giá vào lệnh mới: ${formatEvalStateVi(evaluation.state).toLowerCase()}`
        : 'Chờ khớp điểm vào trên M15/H1',
    caption: status === 'open' ? `Các bước 1–6 là của lệnh${ticket ? ` ${ticket}` : ''}` : null,
  };
}

export function formatTraceOrderCellVi(
  orderId: string | number | null | undefined,
  shadow?: ShadowTraceSummary | null,
): TraceOrderCellView {
  const raw = orderId === null || orderId === undefined ? '' : String(orderId).trim();
  if (raw && raw.toLowerCase() !== 'null') {
    return { kind: 'real', label: formatShortOrderId(orderId) };
  }
  if (shadow) {
    if (typeof shadow.rValue === 'number' && Number.isFinite(shadow.rValue)) {
      const sign = shadow.rValue > 0 ? '+' : '';
      return {
        kind: 'shadow',
        label: `Đối chứng ${sign}${shadow.rValue.toFixed(2)}R`,
        rValue: shadow.rValue,
      };
    }
    return { kind: 'shadow', label: 'Đối chứng', rValue: null };
  }
  return { kind: 'none', label: '—' };
}

export function formatStrategyVerdictVi(params: {
  evaluation: StrategyEvaluation;
  pairDecimals: number;
  strategyName: string;
  isDraftSize: boolean;
  positionBadge: ReturnType<typeof resolveBrainPositionBadge>;
  inspectionNotice?: {
    label: string;
    isClosed?: boolean;
    isShadow?: boolean;
    shadowSummary?: ShadowTraceSummary | null;
  } | null;
}): StrategyVerdictView {
  const { evaluation, pairDecimals, strategyName, isDraftSize, positionBadge, inspectionNotice } =
    params;

  if (inspectionNotice?.isShadow) {
    const blockedRaw = evaluation.blockedReason ?? '';
    const badgeText = blockedRaw.startsWith('room_to_run:')
      ? 'Đối chứng Shadow · Chặn Bước 3'
      : evaluation.state === 'blocked'
        ? 'Đối chứng Shadow · Chặn Bước 6'
        : 'Đối chứng Shadow';
    const title = blockedRaw
      ? `${formatBlockedReasonVi(blockedRaw)} (không mở lệnh thật)`
      : 'Kèo giả lập đối chứng (không mở lệnh thật)';

    const s = inspectionNotice.shadowSummary ?? null;
    const sideRaw = s?.side ?? evaluation.side;
    const sideTxt = sideRaw ? sideRaw.toUpperCase() : '—';
    const entryVal = s?.entry ?? evaluation.entry;
    const stopVal = s?.stop ?? evaluation.stop;
    const targetVal = s?.target ?? evaluation.target;
    const rTxt =
      s && typeof s.rValue === 'number' && Number.isFinite(s.rValue)
        ? `${s.isFloating ? 'Tạm ' : ''}${s.rValue > 0 ? '+' : ''}${s.rValue.toFixed(2)}R`
        : s?.isClosed
          ? 'Đã đóng'
          : 'Đang theo dõi';
    const slTxt = stopVal !== null ? formatPairPrice(stopVal, pairDecimals) : '—';
    const tpTxt =
      targetVal !== null
        ? formatPairPrice(targetVal, pairDecimals)
        : evaluation.strategyId === 'donchian_ts_momentum'
          ? 'Kênh 10'
          : '—';

    return {
      badgeText,
      badgeTone: 'shadow',
      title,
      detail: `Giả lập ${sideTxt} @ ${formatPairPrice(entryVal, pairDecimals)} → ${rTxt} (SL ${slTxt} · TP ${tpTxt})`,
    };
  }

  if (positionBadge && !inspectionNotice?.isClosed) {
    const exec = evaluation.execution;
    const parts: string[] = [];
    if (exec?.position_side) parts.push(exec.position_side.toUpperCase());
    if (exec?.fill_entry != null) {
      parts.push(`Entry ${formatPairPrice(exec.fill_entry, pairDecimals)}`);
    } else if (evaluation.entry != null) {
      parts.push(`Entry ${formatPairPrice(evaluation.entry, pairDecimals)}`);
    }
    if (exec?.current_stop != null) {
      parts.push(`SL ${formatPairPrice(exec.current_stop, pairDecimals)}`);
    } else if (evaluation.stop != null) {
      parts.push(`SL ${formatPairPrice(evaluation.stop, pairDecimals)}`);
    }
    parts.push(positionBadge.subtitle);
    return {
      badgeText: `▣ ${positionBadge.label}`,
      badgeTone: 'info',
      title: `${strategyName} (${evaluation.timeframe})`,
      detail: parts.join(' · '),
    };
  }

  if (evaluation.state === 'ready') {
    const tpTxt =
      evaluation.target !== null
        ? formatPairPrice(evaluation.target, pairDecimals)
        : evaluation.strategyId === 'donchian_ts_momentum'
          ? 'Thoát kênh 10 nến'
          : 'Chưa có TP';
    return {
      badgeText: formatEvalStateCompactVi('ready', evaluation.side),
      badgeTone: 'bull',
      title: `${strategyName} (${evaluation.timeframe})`,
      detail: `Entry ${formatPairPrice(evaluation.entry, pairDecimals)} · SL ${formatPairPrice(evaluation.stop, pairDecimals)} · TP ${tpTxt} · ${formatOrderSizeVi(evaluation.size, evaluation.sizeUnit, isDraftSize)}`,
    };
  }

  if (evaluation.state === 'blocked') {
    const hasLevels = evaluation.entry !== null && evaluation.stop !== null;
    const levelsTxt = hasLevels
      ? ` · Nháp ${formatPairPrice(evaluation.entry, pairDecimals)} / SL ${formatPairPrice(evaluation.stop, pairDecimals)}`
      : ' · Không mở lệnh thật';
    return {
      badgeText: 'Bị chặn',
      badgeTone: 'warn',
      title: formatBlockedReasonVi(evaluation.blockedReason),
      detail: `${strategyName} (${evaluation.timeframe})${levelsTxt}`,
    };
  }

  if (evaluation.state === 'unavailable' || evaluation.state === 'invalid') {
    return {
      badgeText: formatEvalStateCompactVi(evaluation.state),
      badgeTone: 'err',
      title: `${strategyName} (${evaluation.timeframe})`,
      detail: evaluation.summary,
    };
  }

  return {
    badgeText: 'Chưa có tín hiệu',
    badgeTone: 'idle',
    title: `${strategyName} (${evaluation.timeframe})`,
    detail: evaluation.summary,
  };
}

export function buildPipelineStepsVi(
  overview: PairBrainOverview,
  evaluation: StrategyEvaluation,
  lastClosedUtcIso: string,
): PipelineStepView[] {
  const { pair } = overview;
  const exec = evaluation.execution;
  const policy = evaluation.executionPolicy;
  const posStatus = exec?.position_status;
  const hasOpenPos = posStatus === 'open';
  const hasStagingPos = posStatus === 'staging';
  const blockedRaw = evaluation.blockedReason ?? '';
  const blockedRoom = blockedRaw.startsWith('room_to_run:');
  const blockedData =
    evaluation.state === 'invalid' ||
    blockedRaw.startsWith('missing_candle') ||
    blockedRaw.startsWith('health:');
  const hasSignal =
    evaluation.state === 'ready' || evaluation.state === 'blocked' || hasOpenPos || hasStagingPos;
  const warnings = evaluation.wouldBlock ?? [];
  const costRatio =
    typeof evaluation.features?.cost_to_risk === 'number' ? evaluation.features.cost_to_risk : null;

  // Step 1: Nến đóng
  const step1Tone: StepTone =
    evaluation.state === 'invalid' || blockedRaw.startsWith('missing_candle')
      ? 'err'
      : evaluation.state === 'unavailable'
        ? 'idle'
        : 'ok';
  const step1: PipelineStepView = {
    id: 'step-1',
    title: '1. Nến đóng',
    badge: `${evaluation.timeframe} UTC`,
    sub:
      evaluation.state === 'unavailable'
        ? 'Chưa đủ lịch sử nến'
        : `As-of ${evaluation.traces[0]?.as_of ?? lastClosedUtcIso}`,
    tone: step1Tone,
    tooltip: {
      title: `1. Nến đóng (${evaluation.timeframe} UTC)`,
      description:
        evaluation.state === 'unavailable'
          ? 'Cần đủ lịch sử nến đóng liên tục (ví dụ >= 201 nến cho EMA200/SMA200) thì bot mới chấm tín hiệu để tránh tính sai chỉ báo.'
          : 'Bot chỉ đánh giá sau khi cây nến khung chính đóng hẳn — không nhìn nến đang chạy dở để tránh tín hiệu giả.',
      benchmark: 'Độ trễ dữ liệu cho phép <= 120s · Thiếu/đứt nến = khóa an toàn',
      rawCode: `state=${evaluation.state} · as_of=${evaluation.traces[0]?.as_of ?? '—'}`,
    },
  };

  // Step 2: Cảm biến & Vật lý
  const isPhysicsBlocked = blockedRaw.startsWith('brain_gate:');
  const step2Tone: StepTone = blockedData
    ? 'err'
    : isPhysicsBlocked
      ? 'err'
      : warnings.length > 0
        ? 'warn'
        : evaluation.state === 'unavailable'
          ? 'idle'
          : 'ok';
  const step2: PipelineStepView = {
    id: 'step-2',
    title: '2. Cảm biến & Vật lý',
    badge: blockedData ? 'Lỗi feed' : warnings.length > 0 ? `${warnings.length} lưu ý` : 'An toàn',
    sub:
      warnings.length > 0
        ? warnings.map((w) => formatWouldBlockVi(w, costRatio)).join(', ')
        : `${evaluation.checklist.length} điều kiện chiến thuật`,
    tone: step2Tone,
    tooltip: {
      title: '2. Bộ lọc Vật lý Nấc 1 (Tin vĩ mô · Giao phiên · Chi phí)',
      description:
        warnings.length > 0
          ? 'Các cảnh báo vật lý được ghi nhận; chúng có thể chặn lệnh khi chế độ thực thi bộ lọc được bật.'
          : 'Các cảm biến hiện có kiểm tra tin vĩ mô, giao phiên và chi phí; không có cảnh báo không đồng nghĩa mọi dữ liệu đều sẵn có.',
      benchmark:
        'Ngưỡng Cost/R chuẩn <= 8.0% · Tin lớn ±4h khi có lịch · Rollover 21–23h UTC (Exness)',
      rawCode: warnings.length > 0 ? `would_block=${JSON.stringify(warnings)}` : 'would_block=[]',
    },
  };

  // Step 3: Cản H4/D1
  const exemptRoom = evaluation.strategyId === 'donchian_ts_momentum';
  let step3Tone: StepTone = 'idle';
  let step3Badge = '—';
  let step3Sub = 'Chờ tín hiệu';
  if (blockedRoom) {
    step3Tone = 'err';
    step3Badge = exec?.room_to_run_r != null ? `${exec.room_to_run_r.toFixed(2)}R` : 'Sát cản';
    step3Sub = `CHẶN (${blockedRaw.slice('room_to_run:'.length)})`;
  } else if (hasSignal && !exemptRoom) {
    step3Tone = 'ok';
    step3Badge = exec?.room_to_run_r != null ? `${exec.room_to_run_r.toFixed(2)}R` : 'Thoáng cản';
    step3Sub = exec?.tp_source ? formatTpSourceVi(exec.tp_source) : 'Đủ dư địa';
  } else if (exemptRoom && (evaluation.state === 'ready' || hasOpenPos || hasStagingPos)) {
    step3Tone = 'ok';
    step3Badge = 'Thoát kênh';
    step3Sub = 'Miễn chặn cản';
  }
  const step3: PipelineStepView = {
    id: 'step-3',
    title: '3. Cản H4/D1',
    badge: step3Badge,
    sub: step3Sub,
    tone: step3Tone,
    tooltip: {
      title: '3. Kiểm tra cản cấu trúc H4/D1 còn nguyên vẹn',
      description: blockedRoom
        ? `Phía trước điểm vào có cản H4/D1 chưa bị phá quá gần (${blockedRaw.slice('room_to_run:'.length)}). Bot chủ động chặn.`
        : exemptRoom
          ? 'Donchian là chiến thuật bám sóng phá vỡ (thoát theo kênh 10 nến) nên không chặn cản.'
          : `Đo khoảng trống (R) từ Entry tới đỉnh/đáy H4/D1 chưa bị phá gần nhất.${policy?.structure_tp_enabled ? ' TP cấu trúc có thể đặt trước cản hoặc dùng mục tiêu dự phòng.' : ''}`,
      benchmark: exemptRoom
        ? 'Miễn ngưỡng Room-to-Run'
        : `Chỉ tính cản chưa bị phá · Ngưỡng ${policy?.room_to_run_min_r != null ? `>= ${policy.room_to_run_min_r}R` : 'chưa có dữ liệu'}`,
      rawCode: blockedRoom
        ? blockedRaw
        : `tp_source=${exec?.tp_source ?? 'none'} · room=${exec?.room_to_run_r ?? 'null'}`,
    },
  };

  // Step 4: Staging M15/H1
  const entrySeconds = exec?.entry_timeframe ?? policy?.entry_timeframe;
  const entryTfLabel = entrySeconds === 3600 ? 'H1' : entrySeconds === 900 ? 'M15' : 'chưa rõ';
  const maxWait = exec?.max_wait_bars ?? policy?.max_wait_bars;
  let step4Tone: StepTone = 'idle';
  let step4Badge = '—';
  let step4Sub = 'Chờ READY';
  if (blockedRoom || evaluation.state === 'blocked') {
    step4Tone = 'idle';
    step4Badge = 'Đã dừng';
    step4Sub = blockedRoom ? 'Dừng ở Bước 3' : 'Bị chặn trước đó';
  } else if (hasStagingPos) {
    step4Tone = 'info';
    step4Badge = `${exec?.bars_waited ?? 0}/${exec?.max_wait_bars ?? 6}`;
    step4Sub = `Đang canh ${entryTfLabel}`;
  } else if (hasOpenPos || exec?.fill_entry != null) {
    step4Tone = 'ok';
    step4Badge = `${exec?.bars_waited ?? 0}/${exec?.max_wait_bars ?? 6}`;
    step4Sub = formatFillReasonVi(exec?.fill_reason);
  }
  const step4: PipelineStepView = {
    id: 'step-4',
    title: '4. Staging M15/H1',
    badge: step4Badge,
    sub: step4Sub,
    tone: step4Tone,
    tooltip: {
      title: '4. Canh điểm vào tối ưu trên khung nhỏ (M15 / H1)',
      description: hasStagingPos
        ? `Tín hiệu đã duyệt; bot chờ tối đa ${maxWait ?? '—'} nến ${entryTfLabel} để khớp nhịp hồi hoặc vào đuổi.`
        : `Khi tín hiệu được duyệt, bot canh điểm vào tối đa ${maxWait ?? '—'} nến ${entryTfLabel}.`,
      benchmark: 'Xanh dương = Đang rình · Xanh lá = Đã khớp · Xám = Chưa kích hoạt',
      rawCode: `entry_tf=${entryTfLabel} · fill_reason=${exec?.fill_reason ?? 'none'}`,
    },
  };

  // Step 5: Quản lý SL/TP Động
  let step5Tone: StepTone = 'idle';
  let step5Badge = 'Chờ mở lệnh';
  const legacyTp = exec?.partial_enabled && exec.tp1 != null && exec.partial_fraction != null
    ? [{ name: 'tp1', label: 'TP1', price: exec.tp1, fraction: exec.partial_fraction,
        r: exec.signal_entry != null && exec.risk_dist ? Math.abs(exec.tp1 - exec.signal_entry) / exec.risk_dist : null,
        done: !!exec.tp1_done, not_opened: false }] : [];
  const parts = exec?.take_profits ?? legacyTp;
  const doneFraction = parts.filter((part) => part.done).reduce((sum, part) => sum + part.fraction, 0);
  if (hasOpenPos) {
    step5Tone = 'ok';
    step5Badge = exec?.trail_activated
      ? 'Trail H4'
      : doneFraction > 0
        ? `Đã chốt ${(doneFraction * 100).toFixed(0)}%`
        : exec?.single_leg_fallback
          ? '1 chân (min lot)'
          : 'SL gốc (2 ATR)';
  } else if (hasStagingPos) {
    step5Badge = 'Sẵn sàng';
  }
  const trail =
    exec?.trail_enabled === true
      ? `Trail SL từ +${exec.trail_activate_r ?? '—'}R${exec.trail_swing_only === true ? ` theo Swing ${evaluation.timeframe}` : exec.trail_swing_only === false ? ' không theo swing' : ''}`
      : exec?.trail_enabled === false
        ? 'Trail SL tắt'
        : 'Chưa có dữ liệu trail SL';
  const be = exec?.be_activate_r != null ? ` · Dời SL về +0.05R từ +${exec.be_activate_r}R` : '';
  const partial =
    parts.length ? parts.map((part) => `${part.label}: ${part.r == null ? 'chưa rõ mức R' : `+${part.r.toFixed(2)}R`} (${(part.fraction * 100).toFixed(0)}%)`).join(' · ')
      : exec?.take_profits || exec?.partial_enabled === false ? 'Không chốt từng phần' : 'Chưa có dữ liệu chốt từng phần';
  const benchmark = policy?.take_profits?.map((part, index) =>
    `TP${index + 1}: ${(part.fraction * 100).toFixed(0)}%${part.r == null ? ' theo mục tiêu' : ` @+${part.r}R`}${part.stop_r == null ? '' : ` · Dời SL ${part.stop_r >= 0 ? '+' : ''}${part.stop_r}R`}`).join(' · ');
  const step5: PipelineStepView = {
    id: 'step-5',
    title: '5. SL/TP Động',
    badge: step5Badge,
    sub: `Risk ${overview.orderRiskPct}% · Trần ${overview.riskCapPct}%`,
    tone: step5Tone,
    tooltip: {
      title: '5. Quản trị vị thế động & Trần rủi ro',
      description: hasOpenPos
        ? `${partial} · ${trail}${be}.`
        : 'Chưa có vị thế đang mở (giữ màu Xám trung tính). Khi khớp lệnh, rủi ro tối đa 0.5%/lệnh, 2%/cặp và 4% toàn tài khoản.',
      benchmark: hasOpenPos
        ? `${partial} · ${trail}${be}`
        : benchmark || 'Chưa có dữ liệu TP',
      rawCode: `trail=${String(Boolean(exec?.trail_activated))} · done=${doneFraction}`,
    },
  };

  // Step 6: Môi trường đặt lệnh
  const isDraft = !hasOpenPos && !hasStagingPos;
  const step6AdmissionBlocked =
    evaluation.state === 'blocked' && !blockedRoom && !isPhysicsBlocked && !blockedData;
  let step6Tone: StepTone = 'idle';
  let step6Badge = pair.env === 'shadow' ? 'Chỉ Trace' : 'Chờ tín hiệu';
  let step6Sub =
    evaluation.size !== null
      ? formatOrderSizeVi(evaluation.size, evaluation.sizeUnit, isDraft)
      : 'Không mở lệnh';

  if (pair.env !== 'shadow') {
    if (hasOpenPos) {
      step6Tone = 'ok';
      step6Badge = overview.pendingOrderId
        ? formatShortOrderId(overview.pendingOrderId)
        : 'Đang mở';
    } else if (hasStagingPos) {
      step6Tone = 'info';
      step6Badge = 'Đã giữ chỗ';
    } else if (step6AdmissionBlocked) {
      step6Tone = 'err';
      step6Badge = 'Bị chặn';
      step6Sub = formatBlockedReasonVi(blockedRaw);
    } else if (evaluation.state === 'ready') {
      step6Tone = 'ok';
      step6Badge = 'Đủ điều kiện';
    }
  }
  const step6: PipelineStepView = {
    id: 'step-6',
    title: `6. ${pair.envLabel}`,
    badge: step6Badge,
    sub: step6Sub,
    tone: step6Tone,
    tooltip: {
      title: `6. Khớp lệnh trên ${pair.envLabel}`,
      description: step6AdmissionBlocked
        ? `Tín hiệu qua được cản nhưng dừng ở bước kiểm tra rủi ro/sàn cuối cùng: ${formatBlockedReasonVi(blockedRaw)}.`
        : 'Hiển thị khối lượng quy chuẩn (đã đổi units sang lot với Forex/Vàng) và mã lệnh thực tế trên ví Paper hoặc Exness Demo.',
      benchmark: 'Khối lượng và đơn vị theo thị trường, thông số hợp đồng và giới hạn sàn',
      rawCode: `order_id=${overview.pendingOrderId ?? 'null'} · size=${evaluation.size ?? 'null'} ${evaluation.sizeUnit}`,
    },
  };

  return [step1, step2, step3, step4, step5, step6];
}

function fmtNum(val: unknown, decimals: number): string {
  if (typeof val !== 'number' || !Number.isFinite(val)) return String(val ?? '—');
  return val.toFixed(decimals);
}

function extractChipsFromObject(
  rawObj: Record<string, unknown>,
  id: string,
  decimals: number,
): string[] {
  const mapLabel: Record<string, string> = {
    close: 'Đóng cửa',
    upper: id === 'channel_exit' ? 'Đỉnh kênh 10' : 'Đỉnh kênh',
    lower: id === 'channel_exit' ? 'Đáy kênh 10' : 'Đáy kênh',
    fast: 'EMA 50',
    slow: 'EMA 200',
    fast_previous: 'EMA 50 trước',
    slow_previous: 'EMA 200 trước',
    rsi: 'RSI(2)',
    trend_sma: 'SMA 200',
    exit_sma: 'SMA 5',
    bars_held: 'Số ngày giữ',
  };
  return Object.entries(rawObj)
    .filter(([, v]) => v !== null && v !== undefined)
    .slice(0, 4)
    .map(([k, v]) => {
      const label = mapLabel[k] ?? k;
      if (k === 'bars_held') return `${label}: ${v}`;
      if (k === 'rsi' && typeof v === 'number') return `${label}: ${v.toFixed(1)}`;
      return `${label}: ${fmtNum(v, decimals)}`;
    });
}

export function formatChecklistBlockVi(
  block: ChecklistBlock,
  decimals: number,
  hasActivePosition: boolean,
): FormattedChecklistView {
  const notApplicable =
    Boolean(block.not_applicable) ||
    (!hasActivePosition && (block.id === 'channel_exit' || block.id === 'sma_exit'));

  const titleMap: Record<string, string> = {
    breakout: 'Phá vỡ kênh / Dải biến động',
    channel_exit: 'Thoát lệnh theo kênh 10 nến',
    pullback: 'Xu hướng & Nhịp hồi EMA 50/200',
    squeeze: 'Nén dải Bollinger (Squeeze)',
    oversold_in_trend: 'Quá bán/Quá mua RSI(2) thuận SMA 200',
    sma_exit: 'Thoát lệnh cắt lại SMA 5 / Hết 5 ngày',
  };

  const expectedMap: Record<string, string> = {
    'close outside previous channel':
      'Giá đóng cửa vượt hẳn ra ngoài đỉnh hoặc đáy kênh 20 nến trước đó',
    'close beyond opposite channel':
      'Đang giữ lệnh và giá đóng cửa quay ngược chạm biên kênh 10 nến',
    'trend existed before pullback':
      'EMA 50 & EMA 200 tách xu hướng ổn định và giá vừa hồi về vùng EMA 50',
    'close outside previous bands':
      'Đang trong trạng thái nén và giá đóng vượt ngoài dải Bollinger',
    'rsi extreme on trend side of SMA':
      'Giá cùng phía với SMA 200 và RSI(2) < 10 (Mua) hoặc > 90 (Bán)',
    'close crossed exit SMA or max_hold':
      'Đang giữ lệnh và giá cắt lại SMA 5 hoặc đã giữ đủ 5 ngày',
  };

  let chips: string[] = [];
  if (
    block.observed_raw &&
    typeof block.observed_raw === 'object' &&
    !Array.isArray(block.observed_raw)
  ) {
    chips = extractChipsFromObject(
      block.observed_raw as Record<string, unknown>,
      block.id,
      decimals,
    );
  } else if (typeof block.observed_raw === 'number') {
    chips = [`Bề rộng dải: ${(block.observed_raw * 100).toFixed(2)}%`];
  } else if (block.observed && block.observed !== '—') {
    // Fallback parser for traces serialized before observed_raw was added
    const pairs = Array.from(block.observed.matchAll(/'([a-zA-Z0-9_]+)':\s*(-?\d+(?:\.\d+)?)/g));
    if (pairs.length > 0) {
      const obj: Record<string, number> = {};
      for (const m of pairs) {
        obj[m[1]] = Number(m[2]);
      }
      chips = extractChipsFromObject(obj, block.id, decimals);
    } else if (!Number.isNaN(Number(block.observed))) {
      chips = [`Giá trị đo: ${formatPairPrice(Number(block.observed), Math.min(decimals, 4))}`];
    } else {
      chips = [block.observed];
    }
  }

  let expectedText = expectedMap[block.expected] ?? block.expected;
  if (block.id === 'squeeze' && typeof block.expected_raw === 'number') {
    expectedText = `Bề rộng hiện tại <= ${(block.expected_raw * 100).toFixed(2)}% (thấp nhất 100 nến H4)`;
  }

  const reasonText = notApplicable
    ? 'Chưa mở lệnh nên chưa xét điều kiện thoát'
    : block.reason === 'matched'
      ? 'Đã khớp điều kiện'
      : block.reason === 'not matched'
        ? 'Chưa thỏa điều kiện'
        : block.reason;

  return {
    title: titleMap[block.id] ?? block.id,
    rawId: block.id,
    chips,
    expectedText,
    reasonText,
    notApplicable,
    tooltip: {
      title: titleMap[block.id] ?? block.id,
      description: expectedText,
      benchmark: notApplicable
        ? 'Chỉ kiểm tra sau khi vị thế đã mở'
        : `Kiểm tra tại ${block.as_of}`,
      rawCode: `block_id=${block.id}`,
    },
  };
}

export function buildSensorChipsVi(
  pairDisplay: string,
  evaluation: StrategyEvaluation,
): SensorChipView[] {
  const f = evaluation.features ?? {};
  const chips: SensorChipView[] = [];
  const [baseCcy = 'BASE', quoteCcy = 'QUOTE'] = pairDisplay.split('/');

  if (evaluation.baseline2rOutcome) {
    const o = evaluation.baseline2rOutcome;
    chips.push({
      id: 'baseline2r',
      label: `Đối chứng 2R: ${o.r_multiple >= 0 ? '+' : ''}${o.r_multiple.toFixed(2)}R`,
      tone: 'info',
      tooltip: {
        title: 'Kết quả đối chứng Baseline 2R (Shadow)',
        description: `Hệ thống chạy song song lệnh giả vào thẳng không M15 và chốt cố định 2R để kiểm chứng xem bộ lọc mới có lãi hơn cách cũ hay không (đóng tại ${o.reason}).`,
        benchmark: 'Nếu E[R] thực > E[R] đối chứng -> Dynamic Execution đang tạo thêm lợi nhuận',
        rawCode: `baseline_2r=${o.r_multiple.toFixed(2)}R (${o.reason})`,
      },
    });
  }

  if (f.atr_regime) {
    const val = String(f.atr_regime);
    const isExp = val === 'expansion';
    chips.push({
      id: 'atr_regime',
      label: `Biên độ: ${isExp ? 'Đang bung' : 'Đang nén'}`,
      tone: isExp ? 'ok' : 'idle',
      tooltip: {
        title: `Trạng thái biên độ ATR (${val})`,
        description: isExp
          ? 'Biến động ATR ngắn hạn lớn hơn nền trước -> sóng đang mở biên độ, ủng hộ các lệnh bắt xu hướng.'
          : 'Biến động đang thu hẹp -> thị trường đi êm hoặc tích lũy chờ bung sóng.',
        benchmark: 'expansion = Đang bung · contraction = Đang nén',
        rawCode: `atr_regime="${val}"`,
      },
    });
  }

  if (typeof f.er_h4 === 'number') {
    const er = f.er_h4;
    const tag = er >= 0.35 ? 'Mượt' : er >= 0.2 ? 'Trung bình' : 'Nhiễu';
    chips.push({
      id: 'er_h4',
      label: `Độ mượt: ${er.toFixed(2)} (${tag})`,
      tone: er >= 0.35 ? 'ok' : 'idle',
      tooltip: {
        title: 'Chỉ số hiệu suất xu hướng ER(20)',
        description:
          'Đo từ 0.00 đến 1.00 xem 20 nến H4 gần nhất giá đi một mạch hay giằng co hai đầu.',
        benchmark: '< 0.20: Đi ngang nhiều nhiễu · 0.20–0.35: Bình thường · >= 0.35: Xu hướng mượt',
        rawCode: `er_h4=${er.toFixed(3)}`,
      },
    });
  }

  if (typeof f.cost_to_risk === 'number') {
    const pct = f.cost_to_risk * 100;
    const high = pct > 8.0;
    chips.push({
      id: 'cost_to_risk',
      label: `Phí/1R: ${pct.toFixed(1)}% (${high ? '> 8%' : 'Đẹp'})`,
      tone: high ? 'warn' : 'ok',
      tooltip: {
        title: 'Tỷ lệ Chi phí / Khoảng cắt lỗ (Cost/R)',
        description:
          'Tổng Spread + Commission + Trượt giá dự kiến chiếm bao nhiêu % khoảng SL (1R). Khi biên độ nến hẹp ở phiên Á, chỉ số này dễ vọt lên cao.',
        benchmark: 'Đẹp: <= 8.0% · Cao (cảnh báo Vàng): > 8.0%',
        rawCode: `cost_to_risk=${f.cost_to_risk.toFixed(4)}`,
      },
    });
  }

  if (f.utc_session) {
    const sess = String(f.utc_session);
    const sessName: Record<string, string> = {
      asia: 'Á (asia)',
      london: 'Âu (london)',
      overlap: 'Âu+Mỹ (overlap)',
      ny: 'Mỹ (ny)',
      rollover: 'Giao phiên (rollover)',
    };
    chips.push({
      id: 'utc_session',
      label: `Phiên: ${sessName[sess] ?? sess}`,
      tone: sess === 'rollover' ? 'warn' : 'idle',
      tooltip: {
        title: `Phiên giao dịch lúc đóng nến (${sess})`,
        description:
          'Chia theo giờ UTC: Á (00–07h), Âu (07–13h), Giao Âu–Mỹ (13–17h), Mỹ (17–21h), Giao phiên rollover Exness (21–23h).',
        benchmark: 'Âu & Âu+Mỹ thanh khoản cao, spread thấp · 21–23h dễ giãn spread',
        rawCode: `utc_session="${sess}"`,
      },
    });
  }

  if (typeof f.macro_safe === 'number') {
    const safe = f.macro_safe === 1;
    chips.push({
      id: 'macro_safe',
      label: `Tin ±4h: ${safe ? 'An toàn' : 'Cảnh báo tin'}`,
      tone: safe ? 'ok' : 'err',
      tooltip: {
        title: 'Bộ lọc lịch tin vĩ mô Mỹ (FOMC / CPI / NFP)',
        description: safe
          ? 'Không có sự kiện kinh tế lớn của Mỹ trong vòng 4 tiếng trước hoặc sau giờ đóng nến.'
          : 'Cây nến đóng nằm trong vùng ±4 giờ quanh tin mạnh của Mỹ -> dễ quét râu 2 đầu.',
        benchmark: 'An toàn (SAFE) = Ngoài ±4h tin · Cảnh báo = Trong ±4h tin',
        rawCode: `macro_safe=${f.macro_safe}`,
      },
    });
  }

  if (typeof f.currency_strength === 'number') {
    const val = f.currency_strength;
    chips.push({
      id: 'currency_strength',
      label: `Sức mạnh ${baseCcy}−${quoteCcy}: ${val >= 0 ? '+' : ''}${val.toFixed(4)}`,
      tone: 'idle',
      tooltip: {
        title: `Chênh lệch sức mạnh tiền tệ (${baseCcy} trừ ${quoteCcy})`,
        description: `Tính trung bình log-return 20 nến H4 trên rổ 11 cặp: ${val >= 0 ? `${baseCcy} đang mạnh hơn ${quoteCcy}` : `${quoteCcy} đang mạnh hơn ${baseCcy}`}.`,
        benchmark: '> 0: Đồng đứng trước mạnh hơn · < 0: Đồng đứng sau mạnh hơn',
        rawCode: `currency_strength=${val.toFixed(6)}`,
      },
    });
  }

  if (typeof f.btc_correlation === 'number') {
    const corr = f.btc_correlation;
    chips.push({
      id: 'btc_correlation',
      label: `Tương quan BTC: ${corr.toFixed(2)}`,
      tone: corr >= 0.7 ? 'warn' : 'idle',
      tooltip: {
        title: 'Tương quan 90 ngày với BTC/USDT',
        description:
          corr >= 0.7
            ? 'Đồng coin này chạy rất sát BTC (>= 0.70) nên bị tính vào trần tối đa 3 lệnh cùng chiều nhóm BTC.'
            : 'Đồng coin đi tương đối độc lập với BTC (< 0.70), không chiếm suất giới hạn BTC-beta.',
        benchmark: '< 0.70: Độc lập · >= 0.70: Thuộc rổ BTC-beta (tối đa 3 lệnh cùng chiều)',
        rawCode: `btc_correlation=${corr.toFixed(3)}`,
      },
    });
  }

  for (const wb of evaluation.wouldBlock ?? []) {
    chips.push({
      id: `wb-${wb}`,
      label: `Lưu ý: ${formatWouldBlockVi(wb, typeof f.cost_to_risk === 'number' ? f.cost_to_risk : null)}`,
      tone: 'warn',
      tooltip: {
        title: `Cảnh báo quan sát (${wb})`,
        description:
          'Cổng Nấc 1 ghi dấu hiệu này để thu thập thống kê (observe mode) — chưa khóa lệnh cứng nhằm tránh mất dữ liệu đối chứng.',
        benchmark: 'Màu vàng cam = Chỉ cảnh báo quan sát, chưa tự chặn',
        rawCode: `would_block: "${wb}"`,
      },
    });
  }

  return chips;
}
