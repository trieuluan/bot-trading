import {
  getRuntimeControlDisplay,
  type DemoHealthResponse,
  type RuntimeControlItem,
  type RuntimeEnvId,
} from '../../lib/c7-api';

export function entryAuthorizationLabel(health: DemoHealthResponse | null): string {
  return typeof health?.entry_authorized !== 'boolean'
    ? 'Chưa xác định'
    : health.entry_authorized
      ? 'API: Được phép'
      : 'API: Bị chặn (fail-closed)';
}

export function EffectiveEntryStatus({
  environment,
  control,
  haltedAll,
  health,
}: {
  environment: RuntimeEnvId;
  control?: RuntimeControlItem;
  haltedAll: boolean;
  health: DemoHealthResponse | null;
}) {
  const display = getRuntimeControlDisplay(control, false);
  const demo = environment === 'forex_demo';
  const live = environment === 'forex_live';
  const isSwitchKnown = Boolean(control);
  const isSwitchOpen = display.isOpen;
  const authorized =
    haltedAll
      ? false
      : isSwitchKnown && !isSwitchOpen
        ? null
        : demo && typeof health?.entry_authorized === 'boolean'
          ? health.entry_authorized
          : null;
  const stopManagement =
    demo && health?.stop_management_available?.status !== 'unavailable'
      ? health?.stop_management_available?.value
      : null;

  const switchLabel = !isSwitchKnown
    ? display.label
    : haltedAll && isSwitchOpen
      ? 'ĐANG BẬT (Bị HALT đè)'
      : isSwitchOpen
        ? live
          ? 'ĐANG BẬT (TIỀN THẬT)'
          : 'ĐANG BẬT (OPEN)'
        : 'ĐANG DỪNG';

  const gateLabel = haltedAll
    ? 'HALT đang chặn · HALT Latch đang khóa'
    : isSwitchKnown && !isSwitchOpen
      ? 'Công tắc đang tắt chủ động'
      : demo
        ? typeof stopManagement === 'boolean'
          ? `C6 stop_management: ${stopManagement}`
          : 'C6 chưa xác minh'
        : 'C6 chưa xác minh (chưa có API)';

  const verdictTone = haltedAll
    ? 'border-bear-border bg-bear-bg text-[var(--bear-text)]'
    : isSwitchKnown && !isSwitchOpen
      ? 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
      : authorized === true
        ? 'border-bull-border bg-bull-bg text-bull'
        : 'border-warn-border bg-warn-bg text-[var(--warn-text)]';

  const verdictText = haltedAll
    ? 'BỊ CHẶN (FAIL-CLOSED) · HALT ALL'
    : isSwitchKnown && !isSwitchOpen
      ? 'DỪNG MỞ MỚI (GIỮ SL/TP)'
      : authorized === null
        ? 'Chưa xác định'
        : authorized
          ? 'ĐƯỢC PHÉP MỞ MỚI'
          : 'BỊ CHẶN (FAIL-CLOSED)';

  const verdictBadge = haltedAll
    ? 'CHẶN'
    : isSwitchKnown && !isSwitchOpen
      ? 'LOCKED'
      : authorized === null
        ? 'CHƯA XÁC ĐỊNH'
        : authorized
          ? 'CHO PHÉP'
          : 'CHẶN';

  const reasonText = haltedAll
    ? 'HALT Latch thắng mọi công tắc bật; vẫn duy trì quản lý SL/TP vị thế mở.'
    : isSwitchKnown && !isSwitchOpen
      ? live
        ? 'Công tắc Live đang tắt chủ động; chỉ theo dõi đối soát.'
        : demo
          ? 'Công tắc Demo đang tắt; chỉ quản lý vị thế mở.'
          : 'Công tắc đang tắt; chỉ quản lý vị thế mở.'
      : demo
        ? health?.entry_authorization_reason || 'Không có dữ liệu quyền hiệu lực từ API Demo.'
        : 'Chưa có nguồn quyền hiệu lực cho môi trường này.';

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border-base bg-surface-2 px-3 py-2.5 text-xs text-text-secondary">
      <div className="flex flex-wrap items-baseline justify-between gap-x-2.5 gap-y-1">
        <span className="text-text-muted">1. Công tắc vận hành</span>
        <strong className="text-right font-mono font-semibold text-text-primary">{switchLabel}</strong>
      </div>
      <div className="flex flex-wrap items-baseline justify-between gap-x-2.5 gap-y-1">
        <span className="text-text-muted">2. Cổng an toàn &amp; C6</span>
        <strong className="text-right font-mono font-semibold text-text-primary">{gateLabel}</strong>
      </div>
      <div className={`flex flex-wrap items-center justify-between gap-1.5 rounded-md border px-2.5 py-2 ${verdictTone}`}>
        <strong>3. Quyền mở lệnh hiệu lực: {verdictText}</strong>
        <span className="whitespace-nowrap rounded border border-current px-[7px] py-0.5 font-mono text-[11px] font-semibold">
          {verdictBadge}
        </span>
      </div>
      <div>
        <strong>Nguyên nhân:</strong> {reasonText}
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-1.5 font-mono text-[11px] text-text-muted">
        <span>
          Kiểm gần nhất:{' '}
          {demo && health?.as_of != null
            ? new Date(health.as_of * 1000).toISOString()
            : 'Chưa có dữ liệu'}
        </span>
        <span>Nguồn: {demo && health ? '/api/system/demo-health' : '/api/controls'}</span>
      </div>
    </div>
  );
}
