import { useEffect, useState, type ReactNode } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Inbox,
  Lock,
  OctagonAlert,
  RefreshCw,
  ShieldAlert,
  WifiOff,
} from 'lucide-react';
import { DemoHealthCard } from '../components/shell/DemoHealthCard';
import { EnvironmentBadge } from '../components/shell/EnvironmentBadge';
import {
  fetchDemoHealth,
  getRuntimeControlDisplay,
  type DemoHealthResponse,
  type ForexAccountsMap,
  type RuntimeControlItem,
} from '../lib/c7-api';
import {
  findPair,
  UNIFIED_PAIRS,
  type EnvFilter,
  type ShellPageId,
  type UnifiedPair,
} from '../lib/shell-config';
import { ChartWorkspacePage } from './ChartWorkspacePage';
import { BotBrainPage } from './BotBrainPage';
import { DataCoveragePage } from './DataCoveragePage';
import { OrdersPage } from './OrdersPage';
import { AnalyticsPage } from './AnalyticsPage';
import { RiskPage } from './RiskPage';
import { StrategyRegistryPage } from './StrategyRegistryPage';
import { SystemPage } from './SystemPage';

interface ShellPageProps {
  page: ShellPageId;
  symbol: string;
  envFilter: EnvFilter;
  haltedAll: boolean;
  apiConnected: boolean;
  controls: RuntimeControlItem[];
  forexAccounts?: ForexAccountsMap;
  controlsLoading: boolean;
  controlsError: string | null;
  onRefreshControls: () => Promise<void> | void;
  onNavigate: (page: ShellPageId) => void;
  onSelectPair: (pair: UnifiedPair) => void;
  onOpenHaltModal: () => void;
}

const PAGE_TITLES: Record<ShellPageId, { title: string; subtitle: string }> = {
  overview: {
    title: 'Tổng quan Danh mục Hợp nhất',
    subtitle: 'PAPER / DEMO / SHADOW / LIVE · Khung đánh giá H4/D1 UTC · Điều khiển Start/Stop tại Rủi ro & Dừng',
  },
  chart: {
    title: 'Chart Workspace',
    subtitle: 'Biểu đồ nến H4/D1 và đánh giá chiến thuật theo từng cặp',
  },
  brain: {
    title: 'Bot Brain',
    subtitle: 'Trạng thái evaluate() và checklist điều kiện trên nến đóng H4/D1 UTC',
  },
  orders: {
    title: 'Sổ lệnh & Lịch sử',
    subtitle: 'Danh sách lệnh hợp nhất PAPER / DEMO / SHADOW và lịch sử Live chỉ đọc',
  },
  analytics: {
    title: 'Hiệu suất & Validation',
    subtitle: 'Walk-forward, DSR/PBO, chi phí thực tế và mức độ tin cậy mẫu',
  },
  strategies: {
    title: 'Strategy Registry',
    subtitle: 'Đăng ký chiến thuật, phiên bản, cấu hình và quyền thực thi theo môi trường',
  },
  risk: {
    title: 'Rủi ro & Kiểm soát An toàn',
    subtitle: 'Global Kill Switch (HALT ALL), trần rủi ro danh mục 4.0% và khóa an toàn Live',
  },
  data: {
    title: 'Dữ liệu & Lịch sử',
    subtitle: 'Độ phủ nến H4/D1 theo cặp, funding/swap và trạng thái holdout',
  },
  system: {
    title: 'Runner & Hệ thống',
    subtitle: 'Heartbeat worker, độ trễ xử lý nến đóng và hàng chờ idempotency',
  },
  states: {
    title: 'Thư viện Trạng thái UI',
    subtitle: 'Kiểm tra hiển thị Loading, Empty, Error, Disconnected và Stale',
  },
  login: {
    title: 'Đăng nhập Workspace',
    subtitle: 'Cổng xác thực nội bộ hỗ trợ Dark / Light Mode',
  },
};

export function ShellPageContent({
  page,
  symbol,
  envFilter,
  haltedAll,
  apiConnected,
  controls,
  forexAccounts,
  controlsLoading,
  controlsError,
  onRefreshControls,
  onNavigate,
  onSelectPair,
  onOpenHaltModal,
}: ShellPageProps) {
  const pair = findPair(symbol);
  const meta = PAGE_TITLES[page];
  const [demoHealth, setDemoHealth] = useState<DemoHealthResponse | null>(null);
  const [demoLoading, setDemoLoading] = useState(false);
  const [demoError, setDemoError] = useState<string | null>(null);

  useEffect(() => {
    if (page !== 'overview') return;
    let active = true;
    setDemoLoading(true);
    setDemoError(null);
    fetchDemoHealth()
      .then((res) => {
        if (active) setDemoHealth(res);
      })
      .catch((err) => {
        if (active) {
          setDemoHealth(null);
          setDemoError(err instanceof Error ? err.message : 'Không tải được sức khỏe Demo');
        }
      })
      .finally(() => {
        if (active) setDemoLoading(false);
      });
    return () => {
      active = false;
    };
  }, [page]);

  if (page === 'chart') {
    return (
      <ChartWorkspacePage
        symbol={symbol}
        haltedAll={haltedAll}
        apiConnected={apiConnected}
        onSelectPair={onSelectPair}
        onNavigateBrainOverview={() => onNavigate('brain')}
      />
    );
  }

  if (page === 'brain') {
    return (
      <BotBrainPage
        envFilter={envFilter}
        apiConnected={apiConnected}
        onSelectPair={onSelectPair}
      />
    );
  }

  if (page === 'orders') {
    return <OrdersPage envFilter={envFilter} />;
  }

  if (page === 'analytics') {
    return <AnalyticsPage envFilter={envFilter} onNavigate={onNavigate} />;
  }

  if (page === 'login') {
    return (
      <div className="mx-auto my-8 w-full max-w-[400px] rounded-xl border border-border-base bg-surface-1 p-6 shadow-md">
        <div className="mb-4 flex items-center gap-2 font-display text-lg font-bold text-text-primary">
          <span className="inline-flex size-7 items-center justify-center rounded-md border border-bull-border bg-bull-bg text-bull">
            <Activity size={16} aria-hidden="true" />
          </span>
          <span>
            signal<span className="font-normal text-text-muted">desk</span>
          </span>
        </div>
        <h1 className="text-lg font-bold text-text-primary">Đăng nhập</h1>
        <p className="mt-1 text-xs text-text-muted">
          Workspace giao dịch nội bộ · hỗ trợ Dark và Light Mode.
        </p>
        <form
          className="mt-4 flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            onNavigate('overview');
          }}
        >
          <div className="flex flex-col gap-1">
            <label htmlFor="shell-login-password" className="text-xs font-medium text-text-secondary">
              Mật khẩu ứng dụng
            </label>
            <input
              id="shell-login-password"
              type="password"
              placeholder="Nhập mật khẩu..."
              autoComplete="current-password"
              className="w-full"
            />
          </div>
          <button
            type="submit"
            className="inline-flex min-h-[40px] items-center justify-center rounded-md bg-bull px-3 text-xs font-bold text-[var(--text-inverse)] hover:opacity-90"
          >
            Quay lại Tổng quan
          </button>
        </form>
      </div>
    );
  }

  if (page === 'states') {
    return (
      <>
        <PageHeader title={meta.title} subtitle={meta.subtitle} />
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <section className="rounded-xl border border-border-base bg-surface-1 p-4">
            <h2 className="text-sm font-semibold text-text-primary">1. Đang tải (Loading)</h2>
            <div className="mt-3 space-y-2" role="status" aria-label="Đang tải dữ liệu">
              <div className="h-4 w-2/3 animate-pulse rounded bg-surface-3" />
              <div className="h-10 w-full animate-pulse rounded bg-surface-3" />
              <div className="h-4 w-1/2 animate-pulse rounded bg-surface-3" />
            </div>
          </section>

          <section className="rounded-xl border border-border-base bg-surface-1 p-4">
            <h2 className="text-sm font-semibold text-text-primary">2. Trạng thái Rỗng (Empty)</h2>
            <div className="mt-3 flex items-start gap-3 rounded-lg border border-border-subtle bg-surface-2 p-3">
              <Inbox size={18} className="mt-0.5 shrink-0 text-text-muted" aria-hidden="true" />
              <div className="text-xs text-text-secondary">
                <strong className="block text-text-primary">Chưa có lệnh phù hợp bộ lọc</strong>
                <span className="mt-0.5 block text-text-muted">
                  Thử đổi bộ lọc môi trường PAPER / DEMO / SHADOW hoặc chọn cặp khác.
                </span>
              </div>
            </div>
          </section>

          <section className="rounded-xl border border-border-base bg-surface-1 p-4">
            <h2 className="text-sm font-semibold text-text-primary">3. Lỗi API (Error)</h2>
            <div className="mt-3 flex items-start gap-3 rounded-lg border border-bear-border bg-bear-bg p-3 text-xs text-[var(--bear-text)]">
              <AlertTriangle size={18} className="mt-0.5 shrink-0" aria-hidden="true" />
              <div>
                <strong className="block">Không tải được dữ liệu từ máy chủ</strong>
                <span className="mt-0.5 block">
                  Hệ thống fail-closed: không tự giả lập kết quả thành công khi API lỗi.
                </span>
              </div>
            </div>
          </section>

          <section className="rounded-xl border border-border-base bg-surface-1 p-4">
            <h2 className="text-sm font-semibold text-text-primary">4. Mất kết nối / Dữ liệu cũ</h2>
            <div className="mt-3 flex items-start gap-3 rounded-lg border border-warn-border bg-warn-bg p-3 text-xs text-[var(--warn-text)]">
              <WifiOff size={18} className="mt-0.5 shrink-0" aria-hidden="true" />
              <div>
                <strong className="block">Feed chậm hoặc mất kết nối</strong>
                <span className="mt-0.5 block">
                  Tạm dừng phát tín hiệu mới cho đến khi nhận nến đóng H4/D1 hợp lệ.
                </span>
              </div>
            </div>
          </section>
        </div>
      </>
    );
  }

  if (page === 'strategies') {
    return (
      <StrategyRegistryPage
        haltedAll={haltedAll}
        onNavigate={onNavigate}
      />
    );
  }

  if (page === 'risk') {
    return (
      <RiskPage
        haltedAll={haltedAll}
        envFilter={envFilter}
        controls={controls}
        forexAccounts={forexAccounts}
        controlsLoading={controlsLoading}
        controlsError={controlsError}
        onRefreshControls={onRefreshControls}
        onOpenHaltModal={onOpenHaltModal}
      />
    );
  }

  if (page === 'data') {
    return <DataCoveragePage envFilter={envFilter} />;
  }

  if (page === 'system') {
    return <SystemPage haltedAll={haltedAll} onNavigate={onNavigate} />;
  }

  if (page === 'overview') {
    const filteredPairs =
      envFilter === 'all'
        ? UNIFIED_PAIRS
        : UNIFIED_PAIRS.filter((p) => p.env === envFilter);

    return (
      <>
        <PageHeader
          title={meta.title}
          subtitle={meta.subtitle}
          actions={
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center gap-1 rounded border border-warn-border bg-warn-bg px-2 py-1 font-mono text-[11px] font-semibold text-[var(--warn-text)]">
                DỮ LIỆU MINH HỌA (SHELL)
              </span>
              <button
                type="button"
                onClick={() => onNavigate('chart')}
                className="inline-flex min-h-[36px] items-center gap-1.5 rounded-md border border-border-base bg-surface-2 px-3 text-xs font-semibold text-text-primary hover:bg-surface-3"
              >
                <span>Mở Chart Workspace</span>
                <ArrowRight size={14} aria-hidden="true" />
              </button>
            </div>
          }
        />

        {haltedAll && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-bear-border bg-bear-bg px-4 py-3 text-xs text-[var(--bear-text)]">
            <div className="flex items-center gap-2">
              <OctagonAlert size={17} className="shrink-0" aria-hidden="true" />
              <strong>HỆ THỐNG ĐANG HALT KHẨN CẤP:</strong>
              <span>Toàn bộ lệnh mới trên Paper, Demo và Shadow đã bị khóa.</span>
            </div>
            <button
              type="button"
              onClick={() => onNavigate('risk')}
              className="rounded border border-bear-border bg-surface-1 px-2.5 py-1 font-semibold text-text-primary hover:bg-surface-2"
            >
              Quản lý Rủi ro
            </button>
          </div>
        )}

        {/* 4 Account Environment Cards */}
        <section aria-label="Tổng quan 4 môi trường" className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
          <article className="flex flex-col gap-2 rounded-xl border border-border-base bg-surface-1 p-4">
            <div className="flex items-start justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-text-primary">MEXC Futures Paper</h2>
                <p className="text-[11px] text-text-muted">10 cặp Perpetual · 0.5%/lệnh</p>
              </div>
              <EnvironmentBadge env="paper" />
            </div>
            <div className="mt-1 font-mono text-2xl font-bold text-text-primary tabular-nums">
              {apiConnected ? 'Đã kết nối' : 'Chờ API'}
            </div>
            <div className="flex items-center justify-between text-xs text-text-muted">
              <span>Trạng thái</span>
              <span className="inline-flex items-center gap-1 text-bull">
                <CheckCircle2 size={13} aria-hidden="true" />
                <span>Paper sẵn sàng</span>
              </span>
            </div>
          </article>

          <article className="flex flex-col gap-2 rounded-xl border border-border-base bg-surface-1 p-4">
            <div className="flex items-start justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-text-primary">Exness Forex Demo</h2>
                <p className="text-[11px] text-text-muted">#30000149831 · 0.5%/lệnh</p>
              </div>
              <EnvironmentBadge env="demo" />
            </div>
            <div className="mt-1 font-mono text-2xl font-bold text-text-primary tabular-nums">
              {apiConnected ? 'Đã kết nối' : 'Chờ API'}
            </div>
            <div className="flex items-center justify-between text-xs text-text-muted">
              <span>Trạng thái</span>
              <span className="text-[var(--env-demo-fg)]">Demo H4/D1</span>
            </div>
          </article>

          <article className="flex flex-col gap-2 rounded-xl border border-border-base bg-surface-1 p-4">
            <div className="flex items-start justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-text-primary">Forex Shadow</h2>
                <p className="text-[11px] text-text-muted">Read-only · Không gửi lệnh</p>
              </div>
              <EnvironmentBadge env="shadow" />
            </div>
            <div className="mt-1 font-mono text-2xl font-bold text-text-primary">
              Shadow
            </div>
            <div className="flex items-center justify-between text-xs text-text-muted">
              <span>Trạng thái</span>
              <span className="text-[var(--env-shadow-fg)]">Chỉ ghi Trace</span>
            </div>
          </article>

          {(() => {
            const liveControl = controls.find((c) => c.environment === 'forex_live');
            const liveDisplay = getRuntimeControlDisplay(liveControl, haltedAll, controlsError);
            return (
              <article className="flex flex-col gap-2 rounded-xl border border-bear-border/80 bg-surface-1 p-4">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <h2 className="text-sm font-semibold text-text-primary">Exness Forex Live</h2>
                    <p className="text-[11px] text-text-muted">
                      {forexAccounts?.forex_live ? `#${forexAccounts.forex_live} · ` : ''}Tiền thật · Xác nhận 2 bước
                    </p>
                  </div>
                  <EnvironmentBadge
                    env={liveDisplay.isOpen && !haltedAll ? 'live' : 'stopped'}
                    label={liveDisplay.shortLabel.toUpperCase()}
                  />
                </div>
                <div
                  className={`mt-1 font-mono text-2xl font-bold ${
                    liveDisplay.state === 'running'
                      ? 'text-[var(--bear-text)]'
                      : liveDisplay.state === 'manage_only'
                        ? 'text-[var(--warn-text)]'
                        : 'text-text-muted'
                  }`}
                >
                  {liveDisplay.label}
                </div>
                <div className="flex items-center justify-between text-xs text-text-muted">
                  <span>{liveDisplay.isOpen ? 'Mở mới tiền thật' : 'Giữ SL/TP · Ngừng mở mới'}</span>
                  <button
                    type="button"
                    onClick={() => onNavigate('risk')}
                    className="font-semibold text-text-primary underline-offset-2 hover:underline"
                  >
                    Start/Stop →
                  </button>
                </div>
              </article>
            );
          })()}
        </section>

        {/* Exness Demo Health (C6) + Quick Links to Data & Runner */}
        <section aria-label="Sức khỏe Exness Demo và Vận hành" className="grid grid-cols-1 gap-3 lg:grid-cols-2">
          <DemoHealthCard demoHealth={demoHealth} loading={demoLoading} error={demoError} compact />
          <article className="flex flex-col justify-between gap-3 rounded-xl border border-border-base bg-surface-1 p-4">
            <div>
              <h2 className="font-display text-sm font-bold text-text-primary">
                Giám sát Dữ liệu &amp; Runner H4/D1
              </h2>
              <p className="mt-1 text-xs leading-relaxed text-text-muted">
                Kiểm tra độ phủ nến M15/H4/D1, tình trạng funding/spread/swap lịch sử, holdout và heartbeat runner UTC.
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => onNavigate('data')}
                className="inline-flex min-h-[36px] items-center gap-1.5 rounded-md border border-border-base bg-surface-2 px-3 text-xs font-semibold text-text-primary hover:bg-surface-3"
              >
                <span>Mở Dữ liệu &amp; Độ phủ</span>
                <ArrowRight size={13} aria-hidden="true" />
              </button>
              <button
                type="button"
                onClick={() => onNavigate('system')}
                className="inline-flex min-h-[36px] items-center gap-1.5 rounded-md border border-border-base bg-surface-2 px-3 text-xs font-semibold text-text-primary hover:bg-surface-3"
              >
                <span>Mở Runner &amp; Hệ thống</span>
                <ArrowRight size={13} aria-hidden="true" />
              </button>
            </div>
          </article>
        </section>

        {/* 21 Pairs Quick Switcher List */}
        <section className="rounded-xl border border-border-base bg-surface-1 p-4">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-text-primary">
                Danh sách 21 cặp hợp nhất ({filteredPairs.length} cặp đang lọc)
              </h2>
              <p className="text-xs text-text-muted">
                Nhấn ⌘K / Ctrl+K bất kỳ lúc nào để tìm nhanh và chuyển cặp.
              </p>
            </div>
          </div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {filteredPairs.map((item) => (
              <button
                key={item.symbol}
                type="button"
                onClick={() => onSelectPair(item)}
                className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-left transition-colors ${
                  item.symbol === pair.symbol
                    ? 'border-bull-border bg-bull-bg'
                    : 'border-border-subtle bg-surface-2 hover:border-border-base hover:bg-surface-3'
                }`}
              >
                <div className="min-w-0">
                  <div className="font-mono text-xs font-bold text-text-primary">
                    {item.display}
                  </div>
                  <div className="text-[11px] text-text-muted">{item.venue}</div>
                </div>
                <EnvironmentBadge env={item.env} label={item.envLabel} />
              </button>
            ))}
          </div>
        </section>
      </>
    );
  }

  return (
    <>
      <PageHeader
        title={meta.title}
        subtitle={meta.subtitle}
        actions={<EnvironmentBadge env={pair.env} label={pair.envLabel} />}
      />
      <section className="flex flex-col items-start gap-3 rounded-xl border border-border-base bg-surface-1 p-5">
        <div className="inline-flex items-center gap-2 rounded-md border border-border-base bg-surface-2 px-2.5 py-1 font-mono text-xs text-text-secondary">
          <RefreshCw size={13} aria-hidden="true" />
          <span>Shell sẵn sàng · Cặp đang chọn: {pair.display} ({pair.venue})</span>
        </div>
        <p className="max-w-2xl text-xs leading-relaxed text-text-muted">
          Khung điều hướng Shell UI (sidebar thu gọn nhớ trạng thái, ⌘K/Ctrl+K, Dark/Light Mode, lọc môi trường PAPER/DEMO/SHADOW và HALT 2 bước) đã hoạt động. Nội dung chi tiết của màn hình này sẽ được nối dữ liệu ở các bước tiếp theo.
        </p>
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() => onNavigate('overview')}
            className="inline-flex min-h-[36px] items-center rounded-md border border-border-base bg-surface-2 px-3 text-xs font-semibold text-text-primary hover:bg-surface-3"
          >
            Về Tổng quan
          </button>
          <button
            type="button"
            onClick={() => onNavigate('risk')}
            className="inline-flex min-h-[36px] items-center rounded-md border border-bear-border bg-bear-bg px-3 text-xs font-semibold text-[var(--bear-text)] hover:bg-[var(--accent-danger)] hover:text-white"
          >
            Kiểm tra Rủi ro &amp; HALT
          </button>
        </div>
      </section>
    </>
  );
}

function PageHeader({
  title,
  subtitle,
  actions,
}: {
  title: string;
  subtitle: string;
  actions?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="font-display text-xl font-bold leading-tight text-text-primary">
          {title}
        </h1>
        <p className="mt-1 text-xs text-text-muted">{subtitle}</p>
      </div>
      {actions && <div className="flex items-center gap-2">{actions}</div>}
    </div>
  );
}
