import type { ReactNode } from 'react';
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
import { EnvironmentBadge } from '../components/shell/EnvironmentBadge';
import {
  findPair,
  UNIFIED_PAIRS,
  type EnvFilter,
  type ShellPageId,
  type UnifiedPair,
} from '../lib/shell-config';
import { ChartWorkspacePage } from './ChartWorkspacePage';
import { BotBrainPage } from './BotBrainPage';

interface ShellPageProps {
  page: ShellPageId;
  symbol: string;
  envFilter: EnvFilter;
  haltedAll: boolean;
  apiConnected: boolean;
  onNavigate: (page: ShellPageId) => void;
  onSelectPair: (pair: UnifiedPair) => void;
  onOpenHaltModal: () => void;
}

const PAGE_TITLES: Record<ShellPageId, { title: string; subtitle: string }> = {
  overview: {
    title: 'Tổng quan Danh mục Hợp nhất',
    subtitle: 'Chỉ chạy PAPER / DEMO / SHADOW · Khung đánh giá H4/D1 UTC · Exness Live đã dừng',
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
  onNavigate,
  onSelectPair,
  onOpenHaltModal,
}: ShellPageProps) {
  const pair = findPair(symbol);
  const meta = PAGE_TITLES[page];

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

  if (page === 'risk') {
    return (
      <>
        <PageHeader title={meta.title} subtitle={meta.subtitle} />

        {/* Global Kill Switch Banner */}
        <section
          aria-label="Công tắc Dừng Khẩn Cấp"
          className={`flex flex-col justify-between gap-3 rounded-xl border p-4 sm:flex-row sm:items-center ${
            haltedAll
              ? 'border-bear-border bg-bear-bg text-[var(--bear-text)]'
              : 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
          }`}
        >
          <div className="flex min-w-0 items-start gap-3">
            <OctagonAlert size={20} className="mt-0.5 shrink-0" aria-hidden="true" />
            <div className="min-w-0 text-xs leading-relaxed">
              <strong className="block text-sm">
                {haltedAll
                  ? 'HALT ALL ĐANG KÍCH HOẠT'
                  : 'Công tắc Dừng Khẩn Cấp (Global Kill Switch)'}
              </strong>
              <span className="mt-0.5 block">
                Dừng ngay việc mở lệnh mới trên MEXC Paper, Exness Demo và Shadow. Các vị thế đang mở vẫn giữ SL/TP bảo vệ.
              </span>
            </div>
          </div>

          <button
            type="button"
            onClick={onOpenHaltModal}
            className="inline-flex min-h-[44px] shrink-0 items-center justify-center gap-1.5 rounded-md border border-[var(--accent-danger)] bg-[var(--accent-danger)] px-4 text-xs font-bold text-white transition-colors hover:bg-[var(--accent-danger-hover)]"
          >
            <OctagonAlert size={15} aria-hidden="true" />
            <span>{haltedAll ? 'XEM TRẠNG THÁI HALT' : 'HALT ALL NGAY'}</span>
          </button>
        </section>

        {/* Risk Policy Cards */}
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          <article className="flex flex-col gap-2 rounded-xl border border-border-base bg-surface-1 p-4">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-text-primary">Exness Forex Live</h2>
              <EnvironmentBadge env="stopped" label="ĐÃ DỪNG" />
            </div>
            <p className="text-xs leading-relaxed text-text-muted">
              Tài khoản thật bị khóa đặt lệnh hoàn toàn. Không có nút bật Live trên giao diện.
            </p>
            <div className="mt-auto inline-flex items-center gap-1.5 rounded-md border border-border-subtle bg-surface-2 px-2.5 py-2 text-xs font-semibold text-text-muted">
              <Lock size={13} aria-hidden="true" />
              <span>Đã dừng · Chỉ đọc lịch sử</span>
            </div>
          </article>

          <article className="flex flex-col gap-2 rounded-xl border border-border-base bg-surface-1 p-4">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-text-primary">Trần rủi ro danh mục</h2>
              <EnvironmentBadge env="paper" label="4.0% TRẦN" />
            </div>
            <p className="text-xs leading-relaxed text-text-muted">
              Mặc định 0.5% equity mỗi lệnh; tổng rủi ro vị thế mở + lệnh chờ + lệnh mới tối đa 4.0% theo account/currency.
            </p>
            <div className="mt-auto font-mono text-xs text-text-secondary">
              Mặc định: 0.5%/lệnh · Trần: 4.0%
            </div>
          </article>

          <article className="flex flex-col gap-2 rounded-xl border border-border-base bg-surface-1 p-4">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-text-primary">Cơ chế HALT 2 bước</h2>
              <span className="inline-flex items-center gap-1 rounded border border-border-base bg-surface-2 px-1.5 py-0.5 font-mono text-[11px] text-text-secondary">
                <ShieldAlert size={11} aria-hidden="true" />
                <span>Backend C3</span>
              </span>
            </div>
            <p className="text-xs leading-relaxed text-text-muted">
              Xác nhận 2 bước (checkbox + gõ HALT ALL) gửi tới POST /api/risk/halt-all. Không giả lập thành công khi API chưa sẵn sàng.
            </p>
          </article>
        </div>
      </>
    );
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

          <article className="flex flex-col gap-2 rounded-xl border border-border-base bg-surface-1 p-4">
            <div className="flex items-start justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-text-primary">Exness Forex Live</h2>
                <p className="text-[11px] text-text-muted">Không bật Live · Khóa cứng</p>
              </div>
              <EnvironmentBadge env="stopped" label="ĐÃ DỪNG" />
            </div>
            <div className="mt-1 font-mono text-2xl font-bold text-text-muted">
              ĐÃ DỪNG
            </div>
            <div className="flex items-center justify-between text-xs text-text-muted">
              <span>Trạng thái</span>
              <span>Đã dừng · Không có nút bật</span>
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
