import { Clock, Menu, Moon, OctagonAlert, Search, Sun } from 'lucide-react';
import { useRef } from 'react';
import {
  formatAccountMoney,
  type AccountCapitalsMap,
  type RuntimeDisplayState,
  type RuntimeEnvId,
} from '../../lib/c7-api';
import { findPair, type EnvFilter, type ShellPageId } from '../../lib/shell-config';
import { useTimezone } from '../../lib/timezone-context';

interface GlobalTopbarProps {
  page: ShellPageId;
  symbol: string;
  envFilter: EnvFilter;
  theme: 'dark' | 'light';
  haltedAll: boolean;
  apiConnected: boolean;
  activeForexEnv?: 'forex_demo' | 'forex_live';
  paperLabel?: string;
  paperState?: RuntimeDisplayState;
  demoLabel?: string;
  demoState?: RuntimeDisplayState;
  liveLabel?: string;
  liveState?: RuntimeDisplayState;
  accountCapitals?: AccountCapitalsMap;
  onOpenMobileMenu: () => void;
  onOpenCmdk: () => void;
  onChangeEnvFilter: (env: EnvFilter) => void;
  onToggleTheme: (triggerEl?: HTMLElement | null) => void;
  onOpenHaltModal: () => void;
  onOpenRiskPage?: () => void;
  onOpenControlModal?: (env: RuntimeEnvId, action: 'start' | 'stop') => void;
}

const MARKET_SCOPE_OPTIONS: { id: EnvFilter; label: string; title: string }[] = [
  { id: 'all', label: 'Tất cả', title: 'Xem cả 21 cặp Crypto Futures và Forex & Vàng' },
  { id: 'paper', label: 'Crypto Futures', title: 'Chỉ lọc 10 cặp MEXC Futures (Paper USDT)' },
  {
    id: 'demo',
    label: 'Forex & Vàng',
    title: 'Chỉ lọc 11 cặp Exness Forex & Vàng (Demo / Live USD)',
  },
];

const PAGES_WITH_MARKET_SCOPE = new Set<ShellPageId>([
  'overview',
  'brain',
  'orders',
  'analytics',
  'risk',
  'data',
]);

export function GlobalTopbar({
  page,
  symbol,
  envFilter,
  theme,
  haltedAll,
  apiConnected,
  activeForexEnv = 'forex_demo',
  paperLabel = 'Chờ API',
  paperState = 'unavailable',
  demoLabel = 'Chờ API',
  demoState = 'unavailable',
  liveLabel = 'Chờ API',
  liveState = 'unavailable',
  accountCapitals,
  onOpenMobileMenu,
  onOpenCmdk,
  onChangeEnvFilter,
  onToggleTheme,
  onOpenHaltModal,
  onOpenRiskPage,
  onOpenControlModal,
}: GlobalTopbarProps) {
  const {
    mode: tzMode,
    setMode: setTzMode,
    toggleMode: toggleTzMode,
    browserIanaTimeZone,
    activeOffsetLabel,
    localOffsetLabel,
  } = useTimezone();
  const utcRadioRef = useRef<HTMLButtonElement>(null);
  const localRadioRef = useRef<HTMLButtonElement>(null);
  const pair = findPair(symbol);
  const demoRunning = demoState === 'running' && !haltedAll;
  const liveRunning = liveState === 'running' && !haltedAll;
  const demoAttachedManage = activeForexEnv === 'forex_demo' && demoState !== 'running';
  const liveAttachedManage = activeForexEnv === 'forex_live' && liveState !== 'running';
  const demoCap = accountCapitals?.forex_demo;
  const liveCap = accountCapitals?.forex_live;
  const demoTitleCap = demoCap?.equity ?? demoCap?.balance;
  const liveTitleCap = liveCap?.equity ?? liveCap?.balance;
  const demoCapHint =
    demoTitleCap != null
      ? ` (${formatAccountMoney(demoTitleCap, demoCap?.currency ?? 'USD')})`
      : '';
  const liveCapHint =
    liveTitleCap != null
      ? ` (${formatAccountMoney(liveTitleCap, liveCap?.currency ?? 'USD')})`
      : '';

  return (
    <header className="sticky top-0 z-30 border-b border-border-base bg-surface-1">
      <div className="flex min-h-[var(--topbar-h)] items-center justify-between gap-2 px-2 py-1.5 lg:px-5">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <button
            type="button"
            className="inline-flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center rounded-md border border-border-base bg-surface-2 text-text-secondary hover:bg-surface-3 hover:text-text-primary md:hidden"
            aria-label="Mở menu"
            onClick={onOpenMobileMenu}
          >
            <Menu size={18} aria-hidden="true" />
          </button>

          <button
            type="button"
            onClick={onOpenCmdk}
            aria-label="Tìm nhanh cặp Futures hoặc Forex"
            className="inline-flex h-[44px] min-w-[44px] max-w-[310px] flex-1 items-center gap-2 rounded-md border border-border-base bg-surface-2 px-2.5 text-left text-[13px] text-text-muted transition-colors hover:border-border-active hover:text-text-primary sm:h-9 sm:min-w-[200px] sm:px-3"
          >
            <Search size={15} className="shrink-0" aria-hidden="true" />
            <span className="flex-1 truncate">
              <span className="hidden sm:inline">{pair.display} · </span>Tìm 21 cặp…
            </span>
            <kbd className="hidden rounded border border-border-base bg-surface-3 px-1.5 py-0.5 font-mono text-[11px] text-text-secondary sm:inline-block">
              ⌘K
            </kbd>
          </button>

          {PAGES_WITH_MARKET_SCOPE.has(page) && (
            <div
              className="hidden items-center gap-0.5 rounded-md border border-border-base bg-surface-2 p-0.5 lg:inline-flex"
              role="group"
              aria-label="Lọc phạm vi thị trường"
            >
              {MARKET_SCOPE_OPTIONS.map((opt) => {
                const active = envFilter === opt.id;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    aria-pressed={active}
                    title={opt.title}
                    onClick={() => onChangeEnvFilter(opt.id)}
                    className={`h-7 rounded px-2.5 text-[11px] font-semibold whitespace-nowrap transition-colors ${
                      active
                        ? 'border border-border-active bg-surface-3 text-text-primary'
                        : 'border border-transparent text-text-muted hover:text-text-primary'
                    }`}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-2">
          <div
            role="group"
            aria-label="Chuyển đổi nhanh Forex Demo và Live"
            className="hidden h-9 items-center gap-0.5 rounded-md border border-border-base bg-surface-2 p-0.5 md:inline-flex"
          >
            <button
              type="button"
              onClick={() => {
                if (onOpenControlModal) {
                  onOpenControlModal('forex_demo', demoState === 'running' ? 'stop' : 'start');
                } else {
                  onOpenRiskPage?.();
                }
              }}
              title={
                demoState === 'running'
                  ? `Forex Demo đang bật${demoCapHint} · Bấm để dừng mở mới (hoặc giữ SL/TP)`
                  : `Bấm để bật Forex Demo${demoCapHint} (tự động tắt Live nếu đang chạy)`
              }
              className={`inline-flex h-7 items-center gap-1.5 rounded px-2.5 font-mono text-[11px] font-semibold whitespace-nowrap transition-colors ${
                demoRunning
                  ? 'border border-bull-border bg-bull-bg text-bull'
                  : demoAttachedManage
                    ? 'border border-warn-border bg-warn-bg text-[var(--warn-text)]'
                    : 'border border-transparent text-text-muted hover:bg-surface-3 hover:text-text-primary'
              }`}
            >
              <span
                className={`size-1.5 shrink-0 rounded-full ${
                  demoRunning
                    ? 'bg-bull'
                    : demoAttachedManage
                      ? 'bg-[var(--warn)]'
                      : 'bg-text-muted'
                }`}
                aria-hidden="true"
              />
              <span>
                {demoRunning ? 'DEMO ● Chạy' : demoAttachedManage ? 'DEMO · Quản lý' : 'Bật DEMO'}
              </span>
            </button>

            <button
              type="button"
              onClick={() => {
                if (onOpenControlModal) {
                  onOpenControlModal('forex_live', liveState === 'running' ? 'stop' : 'start');
                } else {
                  onOpenRiskPage?.();
                }
              }}
              title={
                liveState === 'running'
                  ? `Forex Live TIỀN THẬT đang bật${liveCapHint} · Bấm để dừng mở mới`
                  : `Bấm để bật Forex Live${liveCapHint} (tự động tắt Demo · yêu cầu xác nhận 2 bước)`
              }
              className={`inline-flex h-7 items-center gap-1.5 rounded px-2.5 font-mono text-[11px] font-semibold whitespace-nowrap transition-colors ${
                liveRunning
                  ? 'border border-[var(--accent-danger)] bg-bear-bg text-[var(--bear-text)]'
                  : liveAttachedManage
                    ? 'border border-warn-border bg-warn-bg text-[var(--warn-text)]'
                    : 'border border-transparent text-text-muted hover:bg-surface-3 hover:text-text-primary'
              }`}
            >
              <span
                className={`size-1.5 shrink-0 rounded-full ${
                  liveRunning
                    ? 'bg-[var(--accent-danger)]'
                    : liveAttachedManage
                      ? 'bg-[var(--warn)]'
                      : 'bg-text-muted'
                }`}
                aria-hidden="true"
              />
              <span>
                {liveRunning ? 'LIVE ● TIỀN THẬT' : liveAttachedManage ? 'LIVE · Quản lý' : 'LIVE'}
              </span>
            </button>
          </div>

          {/* Global Timezone Selector: Desktop/Tablet Segmented Control */}
          <div
            role="radiogroup"
            aria-label="Múi giờ hiển thị toàn web"
            onKeyDown={(e) => {
              if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
                e.preventDefault();
                const next = tzMode === 'utc' ? 'local' : 'utc';
                setTzMode(next);
                (next === 'utc' ? utcRadioRef : localRadioRef).current?.focus();
              }
            }}
            className="hidden h-9 items-center gap-0.5 rounded-md border border-border-base bg-surface-2 p-0.5 sm:inline-flex"
          >
            <button
              ref={utcRadioRef}
              type="button"
              role="radio"
              aria-checked={tzMode === 'utc'}
              onClick={() => setTzMode('utc')}
              title="Hiển thị toàn bộ thời gian theo UTC (mặc định)"
              className={`inline-flex h-7 items-center rounded px-2 font-mono text-[11px] font-semibold whitespace-nowrap transition-colors ${
                tzMode === 'utc'
                  ? 'border border-border-active bg-surface-3 text-text-primary'
                  : 'border border-transparent text-text-muted hover:text-text-primary'
              }`}
            >
              UTC
            </button>
            <button
              ref={localRadioRef}
              type="button"
              role="radio"
              aria-checked={tzMode === 'local'}
              onClick={() => setTzMode('local')}
              title={`Hiển thị theo giờ máy trình duyệt (${browserIanaTimeZone} · ${localOffsetLabel})`}
              className={`inline-flex h-7 items-center gap-1 rounded px-2 font-mono text-[11px] font-semibold whitespace-nowrap transition-colors ${
                tzMode === 'local'
                  ? 'border border-[var(--info-border)] bg-[var(--info-bg)] text-[var(--info-text)]'
                  : 'border border-transparent text-text-muted hover:text-text-primary'
              }`}
            >
              <span className="hidden xl:inline">Giờ máy ·</span>
              <span>{localOffsetLabel}</span>
            </button>
          </div>

          {/* Mobile 1-Tap Compact Timezone Toggle */}
          <button
            type="button"
            onClick={toggleTzMode}
            aria-label={`Đổi múi giờ hiển thị (đang chọn ${activeOffsetLabel})`}
            aria-pressed={tzMode === 'local'}
            title={`Đang hiển thị: ${activeOffsetLabel} (${tzMode === 'utc' ? 'UTC' : browserIanaTimeZone}) · Bấm để đổi`}
            className={`inline-flex min-h-[44px] min-w-[44px] shrink-0 items-center justify-center gap-1 rounded-md border px-2 font-mono text-[11px] font-bold whitespace-nowrap transition-colors sm:hidden ${
              tzMode === 'local'
                ? 'border-[var(--info-border)] bg-[var(--info-bg)] text-[var(--info-text)]'
                : 'border-border-base bg-surface-2 text-text-primary hover:bg-surface-3'
            }`}
          >
            <Clock size={12} className="shrink-0" aria-hidden="true" />
            <span className="hidden min-[380px]:inline">{activeOffsetLabel}</span>
          </button>

          <div
            className="hidden h-9 items-center gap-1.5 rounded-md border border-border-base bg-surface-2 px-2.5 text-xs text-text-secondary sm:inline-flex"
            title={
              apiConnected
                ? `API kết nối · Khung nến đánh giá H4/D1 UTC · Đang hiển thị: ${activeOffsetLabel}`
                : `Chưa kết nối API · Khung nến đánh giá H4/D1 UTC · Đang hiển thị: ${activeOffsetLabel}`
            }
          >
            <span
              className={`size-2 shrink-0 rounded-full ${apiConnected ? 'bg-bull' : 'bg-[var(--warn)]'}`}
              aria-hidden="true"
            />
            <span className="hidden font-mono whitespace-nowrap lg:inline">
              {apiConnected ? 'API OK' : 'Chờ API'} · H4 UTC
            </span>
          </div>

          <button
            type="button"
            onClick={(e) => onToggleTheme(e.currentTarget)}
            aria-label="Chuyển Dark / Light Mode"
            title={`Đổi chế độ ${theme === 'dark' ? 'Sáng' : 'Tối'} (Phím T)`}
            className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-md border border-border-base bg-surface-2 text-text-secondary transition-colors hover:bg-surface-3 hover:text-text-primary sm:size-9 sm:min-h-0 sm:min-w-0"
          >
            {theme === 'dark' ? (
              <Sun size={16} aria-hidden="true" />
            ) : (
              <Moon size={16} aria-hidden="true" />
            )}
          </button>

          <button
            type="button"
            onClick={onOpenHaltModal}
            aria-label={haltedAll ? 'Hệ thống đang HALTED' : 'Dừng khẩn cấp toàn hệ thống'}
            className={`inline-flex min-h-[44px] items-center gap-1.5 rounded-md border px-3 text-xs font-bold whitespace-nowrap transition-colors sm:h-9 sm:min-h-0 ${
              haltedAll
                ? 'border-[var(--accent-danger)] bg-[var(--accent-danger)] text-white'
                : 'border-bear-border bg-bear-bg text-[var(--bear-text)] hover:border-[var(--accent-danger)] hover:bg-[var(--accent-danger)] hover:text-white'
            }`}
          >
            <OctagonAlert size={14} aria-hidden="true" />
            <span>{haltedAll ? 'HALTED' : 'HALT'}</span>
          </button>
        </div>
      </div>
      <div
        className="flex flex-wrap gap-2 border-t border-border-base px-2 py-2 md:hidden"
        role="group"
        aria-label="Trạng thái môi trường"
      >
        {(
          [
            { env: 'futures_paper', name: 'PAPER', label: paperLabel, state: paperState },
            { env: 'forex_demo', name: 'DEMO', label: demoLabel, state: demoState },
            { env: 'forex_live', name: 'LIVE TIỀN THẬT', label: liveLabel, state: liveState },
          ] as const
        ).map(({ env, name, label, state }) => (
          <button
            key={env}
            type="button"
            onClick={() =>
              onOpenControlModal
                ? onOpenControlModal(env, state === 'running' ? 'stop' : 'start')
                : onOpenRiskPage?.()
            }
            className={`min-h-[44px] rounded-md border px-2 text-left font-mono text-[11px] font-semibold ${
              state === 'unavailable'
                ? 'border-border-base bg-surface-2 text-text-secondary'
                : state === 'running' && !haltedAll
                  ? env === 'forex_live'
                    ? 'border-bear-border bg-bear-bg text-[var(--bear-text)]'
                    : 'border-bull-border bg-bull-bg text-bull'
                  : 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
            }`}
          >
            {name} · {haltedAll ? 'HALTED' : label}
          </button>
        ))}
      </div>
      {PAGES_WITH_MARKET_SCOPE.has(page) && (
        <div
          className="flex gap-1 overflow-x-auto overscroll-x-contain border-t border-border-base px-2 py-1 lg:hidden"
          role="group"
          aria-label="Lọc phạm vi thị trường"
        >
          {MARKET_SCOPE_OPTIONS.map((opt) => (
            <button
              key={opt.id}
              type="button"
              aria-pressed={envFilter === opt.id}
              title={opt.title}
              onClick={() => onChangeEnvFilter(opt.id)}
              className={`min-h-[44px] shrink-0 rounded-md border px-3 text-xs font-semibold whitespace-nowrap ${envFilter === opt.id ? 'border-border-active bg-surface-3 text-text-primary' : 'border-transparent text-text-muted hover:text-text-primary'}`}
            >
              {opt.label}
            </button>
          ))}
        </div>
      )}
    </header>
  );
}
