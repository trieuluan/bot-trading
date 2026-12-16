import { useEffect, useState, type ReactNode } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Inbox,
  OctagonAlert,
  RefreshCw,
  WifiOff,
} from 'lucide-react';
import { ScrollReveal } from '../components/sen/ScrollReveal';
import { ThinkingStatus } from '../components/sen/ThinkingStatus';
import { DemoHealthCard } from '../components/shell/DemoHealthCard';
import { EnvironmentBadge } from '../components/shell/EnvironmentBadge';
import { EffectiveEntryStatus } from '../components/shell/EffectiveEntryStatus';
import {
  fetchDemoHealth,
  formatAccountMoney,
  getRuntimeControlDisplay,
  type AccountCapitalsMap,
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
import type { UnifiedOrderRow } from '../types/brain';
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
  activeForexEnv?: 'forex_demo' | 'forex_live';
  forexAccounts?: ForexAccountsMap;
  accountCapitals?: AccountCapitalsMap;
  controlsLoading: boolean;
  controlsError: string | null;
  onRefreshControls: () => Promise<void> | void;
  onNavigate: (page: ShellPageId) => void;
  onNavigateOrdersEnv?: (env: EnvFilter) => void;
  onSelectPair: (pair: UnifiedPair) => void;
  onOpenHaltModal: () => void;
}

const PAGE_TITLES: Record<ShellPageId, { title: string; subtitle: string }> = {
  overview: {
    title: 'Tổng quan Danh mục Hợp nhất',
    subtitle:
      'PAPER / DEMO / SHADOW / LIVE · Khung đánh giá H4/D1 UTC · Điều khiển Start/Stop tại Rủi ro & Dừng',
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
  activeForexEnv,
  forexAccounts,
  accountCapitals,
  controlsLoading,
  controlsError,
  onRefreshControls,
  onNavigate,
  onNavigateOrdersEnv,
  onSelectPair,
  onOpenHaltModal,
}: ShellPageProps) {
  const pair = findPair(symbol);
  const meta = PAGE_TITLES[page];
  const [focusedOrder, setFocusedOrder] = useState<UnifiedOrderRow | null>(null);
  const [ordersSymbolQuery, setOrdersSymbolQuery] = useState<string | null>(null);
  const [dataFilter, setDataFilter] = useState<{ symbol: string; timeframe: number } | null>(null);
  const [demoHealth, setDemoHealth] = useState<DemoHealthResponse | null>(null);
  const [demoLoading, setDemoLoading] = useState(false);
  const [demoError, setDemoError] = useState<string | null>(null);

  const handleOpenOrderOnChart = (order: UnifiedOrderRow) => {
    const targetSymbol =
      order.symbol && UNIFIED_PAIRS.some((p) => p.symbol === order.symbol) ? order.symbol : symbol;
    setFocusedOrder(order);
    onSelectPair(findPair(targetSymbol));
  };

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
    const matchingFocused =
      focusedOrder && focusedOrder.symbol === pair.symbol ? focusedOrder : null;
    return (
      <ChartWorkspacePage
        symbol={symbol}
        haltedAll={haltedAll}
        apiConnected={apiConnected}
        activeForexEnv={activeForexEnv}
        accountCapitals={accountCapitals}
        focusedOrder={matchingFocused}
        onClearFocusedOrder={() => setFocusedOrder(null)}
        onSelectPair={(nextPair) => {
          setFocusedOrder(null);
          onSelectPair(nextPair);
        }}
        onNavigateBrainOverview={() => onNavigate('brain')}
        onNavigateOrdersForSymbol={(sym) => {
          setOrdersSymbolQuery(sym);
          onNavigate('orders');
        }}
      />
    );
  }

  if (page === 'brain') {
    return (
      <BotBrainPage envFilter={envFilter} apiConnected={apiConnected} onSelectPair={onSelectPair} />
    );
  }

  if (page === 'orders') {
    return (
      <OrdersPage
        envFilter={envFilter}
        initialQuery={ordersSymbolQuery}
        onConsumeInitialQuery={() => setOrdersSymbolQuery(null)}
        onOpenOrderOnChart={handleOpenOrderOnChart}
      />
    );
  }

  if (page === 'analytics') {
    return (
      <AnalyticsPage
        envFilter={envFilter}
        controls={controls}
        haltedAll={haltedAll}
        onNavigate={onNavigate}
      />
    );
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
            <label
              htmlFor="shell-login-password"
              className="text-xs font-medium text-text-secondary"
            >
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
            <div className="mt-3 space-y-2.5" role="status" aria-label="Đang tải dữ liệu">
              <ThinkingStatus active activeText="Đang tải evaluation_trace &amp; dữ liệu nến…" />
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
    return <StrategyRegistryPage haltedAll={haltedAll} onNavigate={onNavigate} />;
  }

  if (page === 'risk') {
    return (
      <RiskPage
        haltedAll={haltedAll}
        envFilter={envFilter}
        controls={controls}
        forexAccounts={forexAccounts}
        accountCapitals={accountCapitals}
        controlsLoading={controlsLoading}
        controlsError={controlsError}
        onRefreshControls={onRefreshControls}
        onOpenHaltModal={onOpenHaltModal}
      />
    );
  }

  if (page === 'data') {
    return <DataCoveragePage envFilter={envFilter} initialFilter={dataFilter} />;
  }

  if (page === 'system') {
    return (
      <SystemPage
        haltedAll={haltedAll}
        onNavigate={onNavigate}
        onOpenData={(symbol, timeframe) => {
          setDataFilter({ symbol, timeframe });
          onNavigate('data');
        }}
      />
    );
  }

  if (page === 'overview') {
    const filteredPairs =
      envFilter === 'all' || envFilter === 'shadow'
        ? UNIFIED_PAIRS
        : UNIFIED_PAIRS.filter((p) => p.env === envFilter);

    const paperCap = accountCapitals?.futures_paper;
    const demoCap = accountCapitals?.forex_demo;
    const liveCap = accountCapitals?.forex_live;
    const paperDisplay = getRuntimeControlDisplay(
      controls.find((c) => c.environment === 'futures_paper'),
      haltedAll,
      controlsError,
    );
    const demoDisplay = getRuntimeControlDisplay(
      controls.find((c) => c.environment === 'forex_demo'),
      haltedAll,
      controlsError,
    );
    const liveDisplay = getRuntimeControlDisplay(
      controls.find((c) => c.environment === 'forex_live'),
      haltedAll,
      controlsError,
    );
    const demoAcctId = forexAccounts?.forex_demo ?? demoCap?.account_id ?? '30000149831';
    const liveAcctId = forexAccounts?.forex_live ?? liveCap?.account_id ?? '28000110257';

    return (
      <>
        <PageHeader
          title={meta.title}
          subtitle={meta.subtitle}
          actions={
            <div className="flex flex-wrap items-center gap-2">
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
              <strong>HALT LATCH ĐANG KÍCH HOẠT:</strong>
              <span>Khóa mở lệnh mới trên Paper, Demo và Shadow; vẫn giữ SL/TP bảo vệ.</span>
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
        <ScrollReveal>
          <section
            aria-label="Tổng quan 4 môi trường"
            className="grid grid-cols-1 gap-3 xl:grid-cols-2"
          >
            <article className="flex flex-col gap-2.5 rounded-xl border border-border-base bg-surface-1 p-4">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h2 className="text-sm font-semibold text-text-primary">MEXC Futures Paper</h2>
                  <p className="text-[11px] text-text-muted">Ví ảo #1 · 10 cặp Perpetual · USDT</p>
                </div>
                <EnvironmentBadge
                  env={paperDisplay.isOpen ? (haltedAll ? 'stopped' : 'paper') : 'stopped'}
                  label={`Công tắc: ${paperDisplay.isOpen ? (haltedAll ? 'ĐANG BẬT (Bị HALT đè)' : 'ĐANG BẬT (OPEN)') : 'ĐANG DỪNG'}`}
                />
              </div>
              <EffectiveEntryStatus
                environment="futures_paper"
                control={controls.find((c) => c.environment === 'futures_paper')}
                haltedAll={haltedAll}
                health={demoHealth}
              />
              <div className="rounded-lg border border-border-subtle bg-surface-2 px-3 py-2">
                <div className="text-[11px] text-text-muted">Equity hiện tại</div>
                <div className="mt-0.5 font-mono text-xl font-bold text-text-primary tabular-nums">
                  {formatAccountMoney(
                    paperCap?.equity ?? paperCap?.balance,
                    paperCap?.currency ?? 'USDT',
                    {
                      fallback: apiConnected ? 'Chưa đồng bộ' : 'Chờ API',
                    },
                  )}
                </div>
                <div className="mt-0.5 font-mono text-[11px] text-text-muted tabular-nums">
                  Balance chốt:{' '}
                  {formatAccountMoney(paperCap?.balance, paperCap?.currency ?? 'USDT')}
                </div>
              </div>
              <div className="space-y-1 text-xs text-text-muted">
                <div className="flex items-center justify-between gap-2">
                  <span>PnL nổi / Lệnh mở</span>
                  <span className="font-mono text-text-primary tabular-nums">
                    {formatAccountMoney(paperCap?.unrealized_pnl, paperCap?.currency ?? 'USDT', {
                      signed: true,
                    })}{' '}
                    · {paperCap?.open_positions ?? 0} lệnh
                  </span>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span>
                    1 lệnh ({paperCap?.risk_per_trade_pct ?? 0.5}%) · Trần{' '}
                    {paperCap?.risk_cap_pct ?? 4}%
                  </span>
                  <span className="font-mono text-text-secondary tabular-nums">
                    {formatAccountMoney(
                      paperCap?.risk_per_trade_amount,
                      paperCap?.currency ?? 'USDT',
                    )}
                  </span>
                </div>
              </div>
            </article>

            <article className="flex flex-col gap-2.5 rounded-xl border border-border-base bg-surface-1 p-4">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h2 className="text-sm font-semibold text-text-primary">Exness Forex Demo</h2>
                  <p className="text-[11px] text-text-muted">
                    #{demoAcctId} · 11 cặp Forex/Vàng · USD
                  </p>
                </div>
                <EnvironmentBadge
                  env={demoDisplay.isOpen && !haltedAll ? 'demo' : 'stopped'}
                  label={`Công tắc: ${demoDisplay.isOpen ? (haltedAll ? 'ĐANG BẬT (Bị HALT đè)' : 'ĐANG BẬT (OPEN)') : 'ĐANG DỪNG'}`}
                />
              </div>
              <EffectiveEntryStatus
                environment="forex_demo"
                control={controls.find((c) => c.environment === 'forex_demo')}
                haltedAll={haltedAll}
                health={demoHealth}
              />
              <div className="rounded-lg border border-border-subtle bg-surface-2 px-3 py-2">
                <div className="text-[11px] text-text-muted">Equity hiện tại</div>
                <div className="mt-0.5 font-mono text-xl font-bold text-text-primary tabular-nums">
                  {formatAccountMoney(
                    demoCap?.equity ?? demoCap?.balance,
                    demoCap?.currency ?? 'USD',
                    {
                      fallback: apiConnected ? 'Chưa đồng bộ' : 'Chờ API',
                    },
                  )}
                </div>
                <div className="mt-0.5 font-mono text-[11px] text-text-muted tabular-nums">
                  Balance chốt: {formatAccountMoney(demoCap?.balance, demoCap?.currency ?? 'USD')}
                </div>
              </div>
              <div className="space-y-1 text-xs text-text-muted">
                <div className="flex items-center justify-between gap-2">
                  <span>Margin dùng / Free</span>
                  <span className="font-mono text-text-primary tabular-nums">
                    {formatAccountMoney(demoCap?.used_margin, 'USD')} /{' '}
                    {formatAccountMoney(demoCap?.free_margin, 'USD')}
                  </span>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span>
                    1 lệnh ({demoCap?.risk_per_trade_pct ?? 0.5}%) · Trần{' '}
                    {demoCap?.risk_cap_pct ?? 4}%
                  </span>
                  <span className="font-mono text-text-secondary tabular-nums">
                    {formatAccountMoney(demoCap?.risk_per_trade_amount, 'USD')}
                  </span>
                </div>
              </div>
            </article>

            <article className="flex flex-col gap-2.5 rounded-xl border border-border-base bg-surface-1 p-4">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <h2 className="text-sm font-semibold text-text-primary">Forex Shadow</h2>
                  <p className="text-[11px] text-text-muted">Đối chứng · Không gửi lệnh</p>
                </div>
                <EnvironmentBadge env="shadow" />
              </div>
              <div className="rounded-lg border border-border-subtle bg-surface-2 px-3 py-2">
                <div className="text-[11px] text-text-muted">Vốn quản lý</div>
                <div className="mt-0.5 font-mono text-xl font-bold text-text-primary">
                  Không giữ vốn
                </div>
                <div className="mt-0.5 text-[11px] text-text-muted">
                  Chấm điểm tín hiệu bị chặn (counterfactual)
                </div>
              </div>
              <div className="mt-auto flex items-center justify-between text-xs text-text-muted">
                <span>Chỉ ghi Trace · Tách ví</span>
                <button
                  type="button"
                  onClick={() =>
                    onNavigateOrdersEnv ? onNavigateOrdersEnv('shadow') : onNavigate('orders')
                  }
                  className="font-semibold text-text-primary underline-offset-2 hover:underline"
                >
                  Xem sổ lệnh Shadow →
                </button>
              </div>
            </article>

            <article className="flex flex-col gap-2.5 rounded-xl border border-bear-border/80 bg-surface-1 p-4">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <h2 className="text-sm font-semibold text-text-primary">Exness Forex Live</h2>
                    <span className="inline-flex items-center gap-1 rounded border border-[var(--accent-danger)] bg-bear-bg px-1.5 py-0.5 font-mono text-[10px] font-bold tracking-wide text-[var(--bear-text)]">
                      TIỀN THẬT
                    </span>
                  </div>
                  <p className="text-[11px] text-text-muted">
                    #{liveAcctId} · Tiền thật · Xác nhận 2 bước
                  </p>
                </div>
                <EnvironmentBadge
                  env={liveDisplay.isOpen && !haltedAll ? 'live' : 'stopped'}
                  label={`Công tắc: ${liveDisplay.isOpen ? (haltedAll ? 'ĐANG BẬT (Bị HALT đè)' : 'ĐANG BẬT (TIỀN THẬT)') : 'ĐANG DỪNG'}`}
                />
              </div>
              <EffectiveEntryStatus
                environment="forex_live"
                control={controls.find((c) => c.environment === 'forex_live')}
                haltedAll={haltedAll}
                health={demoHealth}
              />
              <div className="rounded-lg border border-border-subtle bg-surface-2 px-3 py-2">
                <div className="text-[11px] text-text-muted">Equity hiện tại</div>
                <div className="mt-0.5 font-mono text-xl font-bold text-text-primary tabular-nums">
                  {formatAccountMoney(
                    liveCap?.equity ?? liveCap?.balance,
                    liveCap?.currency ?? 'USD',
                    {
                      fallback: apiConnected ? 'Chưa đồng bộ' : 'Chờ API',
                    },
                  )}
                </div>
                <div className="mt-0.5 font-mono text-[11px] text-text-muted tabular-nums">
                  Balance chốt: {formatAccountMoney(liveCap?.balance, liveCap?.currency ?? 'USD')}
                </div>
              </div>
              <div className="space-y-1 text-xs text-text-muted">
                <div className="flex items-center justify-between gap-2">
                  <span>Margin dùng / Free</span>
                  <span className="font-mono text-text-primary tabular-nums">
                    {formatAccountMoney(liveCap?.used_margin, 'USD')} /{' '}
                    {formatAccountMoney(liveCap?.free_margin, 'USD')}
                  </span>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span>
                    1 lệnh ({liveCap?.risk_per_trade_pct ?? 0.5}%):{' '}
                    {formatAccountMoney(liveCap?.risk_per_trade_amount, 'USD')}
                  </span>
                  <button
                    type="button"
                    onClick={() => onNavigate('risk')}
                    className="font-semibold text-text-primary underline-offset-2 hover:underline"
                  >
                    Start/Stop →
                  </button>
                </div>
              </div>
            </article>
          </section>
        </ScrollReveal>

        {/* Exness Demo Health (C6) + Quick Links to Data & Runner */}
        <section
          aria-label="Sức khỏe Exness Demo và Vận hành"
          className="grid grid-cols-1 gap-3 lg:grid-cols-2"
        >
          <DemoHealthCard demoHealth={demoHealth} loading={demoLoading} error={demoError} compact />
          <article className="flex flex-col justify-between gap-3 rounded-xl border border-border-base bg-surface-1 p-4">
            <div>
              <h2 className="font-display text-sm font-bold text-text-primary">
                Giám sát Dữ liệu &amp; Runner H4/D1
              </h2>
              <p className="mt-1 text-xs leading-relaxed text-text-muted">
                Kiểm tra độ phủ nến M15/H4/D1, tình trạng funding/spread/swap lịch sử, holdout và
                heartbeat runner.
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
          <span>
            Shell sẵn sàng · Cặp đang chọn: {pair.display} ({pair.venue})
          </span>
        </div>
        <p className="max-w-2xl text-xs leading-relaxed text-text-muted">
          Khung điều hướng Shell UI (sidebar thu gọn nhớ trạng thái, ⌘K/Ctrl+K, Dark/Light Mode, lọc
          môi trường PAPER/DEMO/SHADOW và HALT 2 bước) đã hoạt động. Nội dung chi tiết của màn hình
          này sẽ được nối dữ liệu ở các bước tiếp theo.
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
        <h1 className="font-display text-xl font-bold leading-tight text-text-primary">{title}</h1>
        <p className="mt-1 text-xs text-text-muted">{subtitle}</p>
      </div>
      {actions && <div className="flex items-center gap-2">{actions}</div>}
    </div>
  );
}
