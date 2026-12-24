import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowDownRight,
  ArrowUpRight,
  CandlestickChart,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  Eye,
  Inbox,
  Lock,
  RefreshCw,
  Search,
  XCircle,
} from 'lucide-react';
import { OrderReplayDrawer } from '../components/orders/OrderReplayDrawer';
import { CloseOrderModal } from '../components/orders/CloseOrderModal';
import { EnvironmentBadge } from '../components/shell/EnvironmentBadge';
import { fetchUnifiedOrders, formatAccountMoney } from '../lib/c7-api';
import {
  DEMO_UNIFIED_ORDERS,
  filterUnifiedOrders,
  formatOrderTimestamp,
  formatPriceValue,
  formatUsdSigned,
  isReadOnlyLiveOrder,
  normalizeOrderStatusGroup,
  summarizeFilteredOrders,
  type OrdersFilterState,
} from '../lib/f4-data';
import { UNIFIED_PAIRS, type EnvFilter } from '../lib/shell-config';
import { useTimezone } from '../lib/timezone-context';
import type { UnifiedOrderRow } from '../types/brain';

interface OrdersPageProps {
  envFilter: EnvFilter;
  initialQuery?: string | null;
  onConsumeInitialQuery?: () => void;
  onOpenOrderOnChart?: (order: UnifiedOrderRow) => void;
}

const PAGE_SIZE = 25;

const ENV_PILLS: { id: OrdersFilterState['environment']; label: string }[] = [
  { id: 'all', label: 'Tất cả' },
  { id: 'paper', label: 'PAPER' },
  { id: 'demo', label: 'DEMO' },
  { id: 'shadow', label: 'SHADOW' },
  { id: 'live', label: 'LIVE' },
];

function StatusPill({ status, order }: { status: string | null; order?: UnifiedOrderRow }) {
  if (status === 'closing') {
    const check = order?.manual_close?.recheck;
    const since = order?.manual_close?.submitted_at ?? order?.manual_close?.closing_since;
    const text =
      order?.manual_close?.retry_pending ? 'Đang gửi lại' :
      check?.state === 'open' && check.checked_at != null && Date.now() / 1000 - check.checked_at <= 60
        ? 'Exness xác nhận còn mở'
        : check?.state === 'pending'
          ? 'Đang kiểm tra'
          : check?.state === 'unavailable'
            ? 'Chưa kiểm tra được'
            : since == null || Date.now() / 1000 - since >= 15
              ? 'Chưa rõ kết quả'
              : 'Đang đóng';
    return (
      <span className="inline-flex rounded border border-warn-border bg-warn-bg px-2 py-0.5 text-[11px] font-semibold text-[var(--warn-text)]">
        {text}
      </span>
    );
  }
  if (order?.environment === 'shadow') {
    if (order.closed_at) {
      return (
        <span className="inline-flex items-center gap-1 rounded border border-bull-border bg-bull-bg px-2 py-0.5 text-[11px] font-semibold text-[var(--bull-text)] whitespace-nowrap">
          <CheckCircle2 size={11} aria-hidden="true" />
          <span>Đã chốt Shadow</span>
        </span>
      );
    }
    return (
      <span
        title={
          order.reason
            ? `Tín hiệu thật bị chặn (${order.reason}), đang chạy ngầm đối chứng`
            : 'Đang chạy ngầm đối chứng chờ SL/TP hoặc 30 nến'
        }
        className="inline-flex items-center gap-1 rounded border border-[var(--env-shadow-border)] bg-[var(--env-shadow-bg)] px-2 py-0.5 text-[11px] font-semibold text-[var(--env-shadow-fg)] whitespace-nowrap"
      >
        <Eye size={11} aria-hidden="true" />
        <span>Đang chạy ngầm</span>
      </span>
    );
  }
  const group = normalizeOrderStatusGroup(status, order);
  if (group === 'closed') {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-bull-border bg-bull-bg px-2 py-0.5 text-[11px] font-semibold text-[var(--bull-text)] whitespace-nowrap">
        <CheckCircle2 size={11} aria-hidden="true" />
        <span>{status ?? 'closed'}</span>
      </span>
    );
  }
  if (group === 'pending') {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-warn-border bg-warn-bg px-2 py-0.5 text-[11px] font-semibold text-[var(--warn-text)] whitespace-nowrap">
        <Clock size={11} aria-hidden="true" />
        <span>{status ?? 'pending'}</span>
      </span>
    );
  }
  if (group === 'open') {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-info-border bg-info-bg px-2 py-0.5 text-[11px] font-semibold text-[var(--info-text)] whitespace-nowrap">
        <ArrowUpRight size={11} aria-hidden="true" />
        <span>{(order?.split_parts?.filter((part) => part.status === 'open').length ?? 0) > 1 ? `Đang mở (${order?.split_parts?.filter((part) => part.status === 'open').length} phần)` : (status ?? 'open')}</span>
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded border border-border-base bg-surface-2 px-2 py-0.5 text-[11px] font-semibold text-text-secondary whitespace-nowrap">
      <XCircle size={11} aria-hidden="true" />
      <span>{status ?? 'unknown'}</span>
    </span>
  );
}

function closeDetail(order: UnifiedOrderRow): string {
  const check = order.manual_close?.recheck;
  if (check?.state === 'open' && check.checked_at && Date.now() / 1000 - check.checked_at <= 60) {
    return `Đã kiểm tra lúc ${new Date(check.checked_at * 1000).toLocaleTimeString('vi-VN')}: ${check.open_lots == null ? 'khối lượng chưa rõ' : `${check.open_lots} lot`} vẫn đang mở.`;
  }
  const sent = order.manual_close?.submitted_at;
  const size = order.size == null ? 'khối lượng chưa rõ' : `${order.size} ${order.size_unit ?? ''}`;
  return sent ? `Đã gửi lúc ${new Date(sent * 1000).toLocaleTimeString('vi-VN')}, ${size}; chưa rõ kết quả.` : `Khối lượng ${size}.`;
}

function SideChip({ side }: { side: string | null }) {
  if (!side) {
    return <span className="font-mono text-xs text-text-muted">—</span>;
  }
  const isLong = side.toLowerCase() === 'long';
  return (
    <span
      className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[11px] font-bold uppercase whitespace-nowrap ${
        isLong
          ? 'border-bull-border bg-bull-bg text-[var(--bull-text)]'
          : 'border-bear-border bg-bear-bg text-[var(--bear-text)]'
      }`}
    >
      {isLong ? (
        <ArrowUpRight size={11} aria-hidden="true" />
      ) : (
        <ArrowDownRight size={11} aria-hidden="true" />
      )}
      <span>{side}</span>
    </span>
  );
}

function OrderEnvBadge({ env }: { env: string | null }) {
  if (env === 'paper' || env === 'demo' || env === 'shadow') {
    return <EnvironmentBadge env={env} />;
  }
  if (env === 'live') {
    return <EnvironmentBadge env="stopped" label="LIVE · CHỈ ĐỌC" />;
  }
  return <EnvironmentBadge env="stopped" label={(env ?? 'N/A').toUpperCase()} />;
}

export function OrdersPage({
  envFilter,
  initialQuery = null,
  onConsumeInitialQuery,
  onOpenOrderOnChart,
}: OrdersPageProps) {
  const { mode: tzMode, activeTimeZone } = useTimezone();
  const [demoMode, setDemoMode] = useState<boolean>(() => {
    const params = new URLSearchParams(window.location.search);
    return params.get('demo') === '1';
  });

  const [filter, setFilter] = useState<OrdersFilterState>(() => ({
    market: envFilter === 'paper' ? 'futures' : envFilter === 'demo' ? 'forex' : 'all',
    environment: envFilter === 'shadow' ? 'shadow' : 'all',
    status: 'all',
    query: initialQuery ?? '',
  }));
  const [offset, setOffset] = useState(0);
  const [items, setItems] = useState<UnifiedOrderRow[]>([]);
  const [recentClosed, setRecentClosed] = useState<{ order: UnifiedOrderRow; seenAt: number }[]>([]);
  const observedOpen = useRef(new Set<string>());
  const loadQueue = useRef<Promise<void>>(Promise.resolve());
  const inFlight = useRef(0);
  const generation = useRef(0);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(!demoMode);
  const [error, setError] = useState<string | null>(null);
  const [selectedOrder, setSelectedOrder] = useState<UnifiedOrderRow | null>(null);
  const [closeOrder, setCloseOrder] = useState<UnifiedOrderRow | null>(null);
  const [actionError, setActionError] = useState('');
  const [busyId, setBusyId] = useState<string | null>(null);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const triggerRow = useRef<HTMLElement | null>(null);
  const page = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!initialQuery) return;
    setFilter((prev) => ({
      ...prev,
      market: 'all',
      environment: 'all',
      status: 'all',
      query: initialQuery,
    }));
    setOffset(0);
    onConsumeInitialQuery?.();
  }, [initialQuery, onConsumeInitialQuery]);

  // Sync topbar market scope filter when changed
  useEffect(() => {
    setFilter((prev) => {
      if (envFilter === 'paper') {
        return { ...prev, market: 'futures', environment: 'all' };
      }
      if (envFilter === 'demo') {
        return { ...prev, market: 'forex', environment: 'all' };
      }
      if (envFilter === 'shadow') {
        return { ...prev, market: 'all', environment: 'shadow' };
      }
      return { ...prev, market: 'all', environment: 'all' };
    });
    setOffset(0);
  }, [envFilter]);

  const matchedPairSymbol = useMemo(() => {
    const q = filter.query.trim().toLowerCase();
    if (!q) return undefined;
    const found = UNIFIED_PAIRS.find(
      (p) => p.symbol.toLowerCase() === q || p.display.toLowerCase() === q,
    );
    return found?.symbol;
  }, [filter.query]);

  const loadOrders = useCallback(
    (silent = false) => {
      const version = generation.current;
      const run = async () => {
      if (version !== generation.current) return;
      if (demoMode) {
        const filtered = filterUnifiedOrders(DEMO_UNIFIED_ORDERS, filter);
        setItems(filtered.slice(offset, offset + PAGE_SIZE));
        setTotal(filtered.length);
        setLoading(false);
        setError(null);
        return;
      }

      if (!silent) {
        setLoading(true);
        setError(null);
      }
      try {
        const res = await fetchUnifiedOrders({
          symbol: matchedPairSymbol,
          market: filter.market !== 'all' ? filter.market : undefined,
          environment: filter.environment !== 'all' ? filter.environment : undefined,
          status: filter.status !== 'all' ? filter.status : undefined,
          offset,
          limit: PAGE_SIZE,
        });
        if (version !== generation.current) return;
        setItems(Array.isArray(res.items) ? res.items : []);
        setTotal(typeof res.total === 'number' ? res.total : 0);
        for (const order of res.items ?? []) {
          if (order.runner_position_id && ['open', 'closing'].includes(order.status ?? '') && (order.status === 'closing' || order.manual_close?.requested_at)) observedOpen.current.add(order.runner_position_id);
        }
        const now = Date.now();
        setRecentClosed((previous) => previous.filter((entry) => now - entry.seenAt < 60_000));
        try {
          // ponytail: scan closed pages while tracking open positions; use an ID lookup API if history grows large.
          let start = 0;
          const present = new Set<string | null | undefined>();
          for (let page = 0; observedOpen.current.size && page >= 0;) {
            const active = await fetchUnifiedOrders({ status: 'open', offset: page, limit: 200 });
            if (version !== generation.current) return;
            for (const order of active.items) present.add(order.runner_position_id);
            page = active.items.length && page + active.items.length < active.total ? page + active.items.length : -1;
          }
          const missing = new Set([...observedOpen.current].filter((id) => !present.has(id)));
          while (missing.size) {
            const closed = await fetchUnifiedOrders({ status: 'closed', offset: start, limit: 200 });
            if (version !== generation.current) return;
            const now = Date.now();
            const newlyClosed = closed.items.filter((order) => order.runner_position_id && missing.has(order.runner_position_id));
            for (const order of newlyClosed) { observedOpen.current.delete(order.runner_position_id!); missing.delete(order.runner_position_id!); }
            setRecentClosed((previous) => [
              ...previous.filter((entry) => now - entry.seenAt < 60_000),
              ...newlyClosed.filter((order) => order.manual_close?.requested_at || order.manual_close?.recheck.state === 'closed').map((order) => ({ order, seenAt: now })),
            ]);
            start += closed.items.length;
            if (!closed.items.length || start >= closed.total) break;
          }
        } catch {
          // Keep observed IDs for the next successful poll.
        }
      } catch (err) {
        if (!silent && version === generation.current) {
          setError(err instanceof Error ? err.message : 'Không tải được sổ lệnh unified');
          setItems([]);
          setTotal(0);
        }
      } finally {
        if (version === generation.current) setLoading(false);
      }
      };
      inFlight.current += 1;
      const next = loadQueue.current.then(run, run).finally(() => {
        inFlight.current = Math.max(0, inFlight.current - 1);
      });
      loadQueue.current = next;
      return next;
    },
    [demoMode, filter, matchedPairSymbol, offset],
  );

  useEffect(() => {
    generation.current += 1;
    void loadOrders();
    const timer = window.setInterval(() => {
      if (inFlight.current > 0) return;
      void loadOrders(true);
    }, 5000);
    return () => { generation.current += 1; window.clearInterval(timer); };
  }, [loadOrders]);

  const visibleRows = useMemo(() => {
    const rows = demoMode
      ? items
      : filterUnifiedOrders(items, {
          ...filter,
          market: 'all',
          environment: 'all',
          status: 'all',
        });
    return rows.map((order) =>
      !order.runner_position_id || !['open', 'closing'].includes(order.status ?? '') ||
      (order.current_price != null && order.mark_updated_at != null && Date.now() / 1000 - order.mark_updated_at <= 30)
        ? order
        : { ...order, floating_pnl: null, floating_r: null },
    );
  }, [demoMode, items, filter]);

  const summary = useMemo(() => summarizeFilteredOrders(visibleRows), [visibleRows]);
  const hasLiveRows = useMemo(
    () => filter.environment === 'live' || visibleRows.some(isReadOnlyLiveOrder),
    [filter.environment, visibleRows],
  );
  const hasShadowRows = useMemo(
    () => filter.environment === 'shadow' || visibleRows.some((o) => o.environment === 'shadow'),
    [filter.environment, visibleRows],
  );

  const pageStart = total === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(total, offset + PAGE_SIZE);

  async function mutate(order: UnifiedOrderRow, action: 'close' | 'recheck' | 'retry', confirmedToken?: string | null) {
    if (!order.runner_position_id) throw new Error('Missing position');
    const response = await fetch(
      `/api/orders/runner/${encodeURIComponent(order.runner_position_id)}/${action}`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body:
          action === 'retry'
            ? JSON.stringify({ token: confirmedToken })
            : undefined,
        signal: AbortSignal.timeout(8000),
      },
    );
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    await loadOrders(true);
  }

  function closeModal() {
    setCloseOrder(null);
    requestAnimationFrame(() => {
      if (trigger.current?.isConnected && !trigger.current.disabled) trigger.current.focus();
      else if (triggerRow.current?.isConnected) triggerRow.current.focus();
      else page.current?.focus();
    });
  }

  function closeAction(order: UnifiedOrderRow) {
    if (
      demoMode ||
      !order.runner_position_id ||
      !['paper', 'demo'].includes(order.environment ?? '') ||
      !['open', 'closing'].includes(order.status ?? '')
    )
      return null;
    const closing = order.status === 'closing';
    const check = order.manual_close?.recheck;
    const since =
      order.manual_close?.submitted_at ??
      order.manual_close?.closing_since ??
      order.manual_close?.requested_at;
    const uncertain = closing && (since == null || Date.now() / 1000 - since >= 15);
    const checkedOpen =
      check?.state === 'open' &&
      check.token &&
      check.checked_at != null &&
      Date.now() / 1000 - check.checked_at <= 60;
    if (
      closing &&
      (order.environment === 'paper' ||
        !uncertain ||
        check?.state === 'pending' ||
        order.manual_close?.retry_pending)
    )
      return (
        <span className="text-[11px] text-text-muted">
          {order.manual_close?.retry_pending ? 'Đang gửi lại…' : check?.state === 'pending' ? 'Đang kiểm tra…' : 'Đang chờ kết quả…'}
        </span>
      );
    if (!closing && order.manual_close?.requested_at)
      return <span className="text-[11px] text-text-muted">Đang chờ đóng…</span>;
    const needsCheck = closing && !checkedOpen;
    return (
      <button
        type="button"
        disabled={busyId === order.id}
        onKeyDown={(event) => event.stopPropagation()}
        onClick={async (event) => {
          event.stopPropagation();
          setActionError('');
          if (needsCheck) {
            setBusyId(order.id);
            try {
              await mutate(order, 'recheck');
            } catch {
              setActionError('Chưa gửi được yêu cầu kiểm tra. Hãy làm mới và thử lại.');
            } finally {
              setBusyId(null);
            }
          } else {
            trigger.current = event.currentTarget;
            triggerRow.current = event.currentTarget.closest('tr, article');
            setCloseOrder(order);
          }
        }}
      className={`inline-flex min-h-11 max-w-full shrink-0 items-center justify-center rounded border px-2 text-center text-[11px] font-bold leading-tight disabled:opacity-50 ${needsCheck ? 'border-warn-border bg-warn-bg text-[var(--warn-text)]' : checkedOpen ? 'border-bear-border bg-[var(--accent-danger)] text-white' : 'border-bear-border bg-bear-bg text-[var(--bear-text)]'}`}
      >
        {needsCheck ? 'Kiểm tra lại trên Exness' : checkedOpen ? 'Xác nhận gửi lại' : 'Đóng lệnh'}
      </button>
    );
  }

  return (
    <div ref={page} tabIndex={-1} className="flex flex-col gap-4">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="font-display text-xl font-bold leading-tight text-text-primary">
            Sổ Lệnh &amp; Lịch Sử Hợp Nhất
          </h1>
          <p className="mt-1 text-xs text-text-muted">
            Toàn bộ lệnh chờ và lịch sử khớp trên MEXC Paper, Exness Demo, Forex Shadow và lịch sử
            Live chỉ đọc
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-md border border-border-base bg-surface-2 px-2.5 py-1 font-mono text-xs text-text-secondary">
            {visibleRows.length} / {total} bản ghi
          </span>
          {demoMode ? (
            <button
              type="button"
              onClick={() => setDemoMode(false)}
              className="inline-flex min-h-[34px] items-center gap-1.5 rounded-md border border-warn-border bg-warn-bg px-2.5 text-xs font-semibold text-[var(--warn-text)]"
            >
              <span>Đang xem Dữ liệu minh họa · Chuyển API thật</span>
            </button>
          ) : (
            <button
              type="button"
              onClick={() => {
                void loadOrders();
              }}
              disabled={loading}
              aria-label="Làm mới sổ lệnh"
              className="inline-flex min-h-[34px] items-center gap-1.5 rounded-md border border-border-base bg-surface-2 px-2.5 text-xs font-semibold text-text-primary hover:bg-surface-3 disabled:opacity-50"
            >
              <RefreshCw size={13} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
              <span>Làm mới</span>
            </button>
          )}
        </div>
      </div>

      {actionError && (
        <div
          role="alert"
          className="rounded-xl border border-bear-border bg-bear-bg p-3 text-xs text-[var(--bear-text)]"
        >
          {actionError}
        </div>
      )}
      {recentClosed.filter(({ seenAt }) => Date.now() - seenAt < 60_000).map(({ order }) => (
        <div key={`closed-${order.id}`} role="status" className="rounded-xl border border-bull-border bg-bull-bg p-3 text-xs text-[var(--bull-text)]">
          <strong>{order.manual_close?.recheck.state === 'closed' ? 'Đã kiểm tra: lệnh đã đóng' : 'Đã đóng lệnh'} {order.symbol} #{order.ticket}.</strong>{' '}
          {order.reason === 'manual' && 'Lý do: Đóng tay. '}
          Giá đóng: {order.exit == null ? 'Chưa có' : formatPriceValue(order.exit)}. Lãi / lỗ: {order.net_pnl == null ? 'Chưa có' : formatAccountMoney(order.net_pnl, order.market === 'futures' ? 'USDT' : 'USD', { signed: true })}.
          {order.market === 'forex' && (order.manual_close?.missing_close_costs == null
            ? ' Chưa biết thông tin phí đóng / swap từ sàn.'
            : order.manual_close.missing_close_costs.length > 0 ? ' Phí đóng / swap chưa đủ từ sàn.' : '')}
        </div>
      ))}
      {visibleRows
        .filter(
          (order) =>
            order.status === 'closing' &&
            order.environment === 'demo' &&
            !order.manual_close?.retry_pending &&
            Date.now() / 1000 -
              (order.manual_close?.submitted_at ?? order.manual_close?.closing_since ?? 0) >=
              15,
        )
        .map((order) => (
          <div
            key={order.id}
            role="status"
            className="flex gap-2 rounded-xl border border-warn-border bg-warn-bg p-3 text-xs leading-relaxed text-[var(--warn-text)]"
          >
            <AlertTriangle size={16} className="shrink-0" />
            <span>
              {order.manual_close?.recheck.state === 'open' && order.manual_close.recheck.checked_at != null && Date.now() / 1000 - order.manual_close.recheck.checked_at <= 60 ? (
                <>
                  <strong>Đã kiểm tra trên Exness:</strong> {order.symbol} #{order.ticket} vẫn đang
                  mở. {closeDetail(order)} Xác nhận gửi lại nếu muốn đóng tay.
                </>
              ) : order.manual_close?.recheck.state === 'unavailable' ? (
                <>
                  <strong>
                    Chưa kiểm tra được {order.symbol} #{order.ticket}.
                  </strong>{' '}
                  Hãy thử kiểm tra lại.
                </>
              ) : (
                <>
                  <strong>
                    Chưa rõ kết quả đóng {order.symbol} #{order.ticket}:
                  </strong>{' '}
                  {closeDetail(order)} Bot không tự gửi lại. Hãy kiểm tra lại trên Exness.
                </>
              )}
            </span>
          </div>
        ))}

      {/* Filter bar */}
      <section
        aria-label="Bộ lọc sổ lệnh"
        className="flex flex-col gap-2.5 rounded-xl border border-border-base bg-surface-1 p-3"
      >
        <div
          className="flex min-w-0 flex-wrap items-center gap-1.5"
          role="group"
          aria-label="Lọc nhanh theo môi trường"
        >
          {ENV_PILLS.map((pill) => {
            const active = filter.environment === pill.id;
            return (
              <button
                key={pill.id}
                type="button"
                aria-pressed={active}
                onClick={() => {
                  setFilter((prev) => ({ ...prev, environment: pill.id }));
                  setOffset(0);
                }}
                className={`min-h-[34px] shrink-0 whitespace-nowrap rounded-md border px-2.5 py-1 text-[11px] font-semibold transition-colors sm:min-h-[32px] ${
                  active
                    ? 'border-bull-border bg-bull-bg text-bull'
                    : 'border-border-base bg-surface-2 text-text-secondary hover:bg-surface-3 hover:text-text-primary'
                }`}
              >
                {pill.label}
              </button>
            );
          })}
        </div>

        <div className="grid min-w-0 grid-cols-2 items-center gap-2 lg:flex lg:flex-wrap">
          <select
            aria-label="Lọc theo thị trường"
            value={filter.market}
            onChange={(e) => {
              setFilter((prev) => ({
                ...prev,
                market: e.target.value as OrdersFilterState['market'],
              }));
              setOffset(0);
            }}
            className="min-h-[38px] min-w-0 rounded-md border border-border-base bg-surface-2 px-2.5 text-xs text-text-primary sm:min-h-[36px]"
          >
            <option value="all">Mọi thị trường</option>
            <option value="futures">MEXC Futures</option>
            <option value="forex">Exness Forex</option>
          </select>

          <select
            aria-label="Lọc theo trạng thái"
            value={filter.status}
            onChange={(e) => {
              setFilter((prev) => ({
                ...prev,
                status: e.target.value as OrdersFilterState['status'],
              }));
              setOffset(0);
            }}
            className="min-h-[38px] min-w-0 rounded-md border border-border-base bg-surface-2 px-2.5 text-xs text-text-primary sm:min-h-[36px]"
          >
            <option value="all">Mọi trạng thái</option>
            <option value="open">Đang mở &amp; Chạy ngầm</option>
            <option value="pending">Đang chờ khớp</option>
            <option value="closed">Đã đóng</option>
          </select>

          <div className="relative col-span-2 min-w-0 lg:min-w-[180px] lg:flex-1">
            <Search
              size={14}
              aria-hidden="true"
              className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-text-muted"
            />
            <input
              type="search"
              aria-label="Tìm cặp, mã hoặc chiến lược"
              placeholder="Tìm cặp hoặc chiến lược..."
              value={filter.query}
              onChange={(e) => setFilter((prev) => ({ ...prev, query: e.target.value }))}
              className="min-h-[38px] w-full rounded-md border border-border-base bg-surface-2 pr-3 pl-8 text-xs text-text-primary placeholder:text-text-muted sm:min-h-[36px]"
            />
          </div>

          <div className="col-span-2 font-mono text-xs text-text-secondary tabular-nums lg:ml-auto">
            Net lọc:{' '}
            <strong
              className={
                summary.totalNet === null
                  ? 'text-text-muted'
                  : summary.totalNet >= 0
                    ? 'text-[var(--bull-text)]'
                    : 'text-[var(--bear-text)]'
              }
            >
              {summary.totalNet !== null ? formatUsdSigned(summary.totalNet, true) : 'unavailable'}
            </strong>{' '}
            · Phí:{' '}
            <span>
              {summary.totalFee !== null ? formatUsdSigned(summary.totalFee) : 'unavailable'}
            </span>
          </div>
        </div>
      </section>

      {hasShadowRows && (
        <div className="flex items-start gap-2 rounded-xl border border-[var(--env-shadow-border)] bg-[var(--env-shadow-bg)] px-3.5 py-2.5 text-xs text-[var(--env-shadow-fg)]">
          <Eye size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
          <span>
            <strong>Lệnh Shadow (Đối chứng):</strong> Các tín hiệu bị cản hoặc cổng chặn được bot
            chạy ngầm tới khi chạm SL, TP hoặc đủ 30 nến. Do <strong>không đặt tiền thật</strong>{' '}
            nên chỉ chấm theo hệ số <strong>R</strong> (Phí/Spread mô phỏng trừ thẳng vào R, cột Net
            PnL là <em>Không đặt vốn</em>). Bấm vào dòng để xem Replay nến, hoặc bấm{' '}
            <strong>Chart →</strong> để mở trên Chart lớn.
          </span>
        </div>
      )}

      {hasLiveRows && (
        <div className="flex items-center gap-2 rounded-xl border border-bear-border/70 bg-bear-bg px-3.5 py-2.5 text-xs text-[var(--bear-text)]">
          <Lock size={15} className="shrink-0" aria-hidden="true" />
          <span>
            <strong>Lịch sử Exness Live (Chỉ đọc):</strong> Dữ liệu tài khoản Live chỉ phục vụ kiểm
            toán và đối soát; không hỗ trợ đặt, sửa hoặc đóng lệnh Live.
          </span>
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-bear-border bg-bear-bg px-4 py-3 text-xs text-[var(--bear-text)]"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle size={16} className="shrink-0" aria-hidden="true" />
            <span>
              <strong>Lỗi API Sổ lệnh:</strong> {error}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                void loadOrders();
              }}
              className="rounded border border-bear-border bg-surface-1 px-2.5 py-1 font-semibold text-text-primary hover:bg-surface-2"
            >
              Thử lại
            </button>
            <button
              type="button"
              onClick={() => setDemoMode(true)}
              className="rounded border border-warn-border bg-warn-bg px-2.5 py-1 font-semibold text-[var(--warn-text)]"
            >
              Xem dữ liệu minh họa
            </button>
          </div>
        </div>
      )}

      {loading ? (
        <div
          className="space-y-2 rounded-xl border border-border-base bg-surface-1 p-4"
          role="status"
          aria-label="Đang tải sổ lệnh unified"
        >
          <div className="h-8 w-full animate-pulse rounded bg-surface-3" />
          <div className="h-10 w-full animate-pulse rounded bg-surface-3" />
          <div className="h-10 w-full animate-pulse rounded bg-surface-3" />
          <div className="h-10 w-3/4 animate-pulse rounded bg-surface-3" />
        </div>
      ) : !error && visibleRows.length === 0 ? (
        <div className="flex items-start gap-3 rounded-xl border border-border-base bg-surface-1 p-5 text-xs text-text-secondary">
          <Inbox size={18} className="mt-0.5 shrink-0 text-text-muted" aria-hidden="true" />
          <div>
            <strong className="block text-sm text-text-primary">Chưa có lệnh phù hợp bộ lọc</strong>
            <p className="mt-1 text-text-muted">
              Thử thay đổi bộ lọc thị trường, môi trường hoặc từ khóa tìm kiếm.
            </p>
          </div>
        </div>
      ) : (
        <>
          {/* Desktop Table */}
          <div className="hidden overflow-x-auto rounded-xl border border-border-base bg-surface-1 lg:block">
            <table className="w-full table-fixed border-collapse text-left text-xs">
              <colgroup>{['8%', '9%', '8%', '7%', '12%', '7%', '9%', '7%', '6%', '7%', '10%', '10%'].map((width, index) => <col key={index} style={{ width }} />)}</colgroup>
              <thead>
                <tr className="border-b border-border-base bg-surface-2 text-[11px] font-semibold uppercase tracking-wide text-text-muted">
                  <th className="px-3 py-2.5">Mã</th>
                  <th className="px-3 py-2.5">Cặp</th>
                  <th className="px-3 py-2.5">Môi trường</th>
                  <th className="px-3 py-2.5">Chiều</th>
                  <th className="px-3 py-2.5">Chiến lược</th>
                  <th className="px-3 py-2.5 text-right">Entry</th>
                  <th className="px-3 py-2.5 text-right">Exit / Target</th>
                  <th className="px-3 py-2.5 text-right">Phí + Fund</th>
                  <th className="px-3 py-2.5 text-right">R</th>
                  <th className="px-3 py-2.5 text-right">Net PnL</th>
                  <th className="px-3 py-2.5">Trạng thái</th>
                  <th className="px-3 py-2.5 text-right">Chart</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border-subtle">
                {visibleRows.map((o) => {
                  const isShadow = o.environment === 'shadow';
                  const rowCurrency = o.market === 'futures' ? 'USDT' : 'USD';
                  const feeTotal =
                    o.fee !== null
                      ? formatAccountMoney((o.fee ?? 0) + Math.abs(o.funding ?? 0), rowCurrency)
                      : isShadow
                        ? typeof o.cost_to_risk_r === 'number'
                          ? `~${o.cost_to_risk_r.toFixed(2)}R (phí)`
                          : 'Trừ vào R'
                        : '—';
                  const shownR =
                    typeof o.r_multiple === 'number'
                      ? o.r_multiple
                      : typeof o.floating_r === 'number'
                        ? o.floating_r
                        : null;
                  const isFloatingR = o.r_multiple === null && typeof o.floating_r === 'number';
                  const rClass =
                    typeof shownR === 'number'
                      ? shownR > 0
                        ? 'text-[var(--bull-text)]'
                        : shownR < 0
                          ? 'text-[var(--bear-text)]'
                          : 'text-text-secondary'
                      : 'text-text-muted';
                  const pnlClass =
                    typeof o.net_pnl === 'number'
                      ? o.net_pnl > 0
                        ? 'text-[var(--bull-text)]'
                        : o.net_pnl < 0
                          ? 'text-[var(--bear-text)]'
                          : 'text-text-primary'
                      : 'text-text-muted';

                  return (
                    <tr
                      key={o.id}
                      tabIndex={0}
                      role="button"
                      aria-label={`Mở replay lệnh ${o.ticket ?? o.id} ${o.symbol ?? ''}`}
                      onClick={() => setSelectedOrder(o)}
                      onKeyDown={(e) => {
                        if (e.target !== e.currentTarget) return;
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault();
                          setSelectedOrder(o);
                        }
                      }}
                      className="cursor-pointer transition-colors hover:bg-surface-2 focus-visible:bg-surface-2 focus-visible:outline-2 focus-visible:outline-bull"
                    >
                      <td className="px-3 py-2.5 font-mono font-semibold text-text-primary whitespace-nowrap">
                        {o.ticket ?? o.id}
                      </td>
                      <td className="px-3 py-2.5">
                        <div className="font-mono font-bold text-text-primary">
                          {o.symbol ?? '—'}
                        </div>
                        <div className="font-mono text-[10px] text-text-muted">
                          {formatOrderTimestamp(o.opened_at, tzMode, activeTimeZone)}
                        </div>
                      </td>
                      <td className="px-3 py-2.5">
                        <OrderEnvBadge env={o.environment} />
                      </td>
                      <td className="px-3 py-2.5">
                        <SideChip side={o.side} />
                      </td>
                      <td className="max-w-[205px] px-3 py-2.5 font-mono text-[11px] text-text-secondary">
                        <div className="truncate">{o.strategy ?? '—'}</div>
                        {(o.split_parts?.length ?? 0) > 1 && <div className="text-text-muted">Tách {o.split_parts?.length} phần ({o.split_parts?.map((part) => part.status === 'closed' ? 'đã đóng' : part.status === 'unknown' || part.size == null ? 'chưa rõ' : `${part.size} ${part.unit}`).join(' + ')})</div>}
                        {o.reason && (
                          <div
                            className="truncate font-sans text-[10px] text-text-muted"
                            title={o.reason}
                          >
                            {isShadow
                              ? `Chặn: ${o.reason}`
                              : o.reason === 'manual'
                                ? 'Đóng tay'
                                : o.reason}
                          </div>
                        )}
                      </td>
                      <td className="px-3 py-2.5 text-right font-mono text-text-primary tabular-nums">
                        <div>{formatPriceValue(o.entry)}</div>
                        {isShadow && typeof o.current_price === 'number' && !o.closed_at && (
                          <div className="text-[10px] text-text-muted">
                            Now {formatPriceValue(o.current_price)}
                          </div>
                        )}
                      </td>
                      <td className="px-3 py-2.5 text-right font-mono text-text-secondary tabular-nums">
                        {(() => {
                          const isDonchianNoTarget =
                            o.exit == null &&
                            !o.closed_at &&
                            o.target == null &&
                            o.strategy?.includes('donchian_ts_momentum');
                          const tone =
                            o.exit != null
                              ? 'border-bull-border bg-bull-bg text-bull'
                              : o.closed_at
                                ? 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
                                : isDonchianNoTarget
                                  ? 'border-info-border bg-info-bg text-[var(--info-text)]'
                                  : o.target != null
                                    ? 'border-border-base bg-surface-3 text-text-secondary'
                                    : 'border-warn-border bg-warn-bg text-[var(--warn-text)]';
                          const label =
                            o.exit != null
                              ? formatPriceValue(o.exit)
                              : o.closed_at
                                ? 'Chưa có dữ liệu'
                                : isDonchianNoTarget
                                  ? 'Không áp dụng'
                                  : formatPriceValue(o.target);
                          const sub =
                            o.exit != null
                              ? 'Giá Exit khớp'
                              : o.closed_at
                                ? 'Thiếu giá Exit từ sổ lệnh'
                                : isDonchianNoTarget
                                  ? 'Thoát động Kênh 10 H4'
                                  : o.target != null
                                    ? 'Target cố định'
                                    : 'Thiếu target từ sổ lệnh';
                          return (
                            <div className="inline-flex flex-col items-end gap-0.5">
                              <span
                                className={`inline-flex items-center whitespace-nowrap rounded border px-[7px] py-0.5 font-mono text-[11px] font-semibold ${tone}`}
                              >
                                {label}
                              </span>
                              <span className="font-sans text-[11px] text-text-muted">{sub}</span>
                            </div>
                          );
                        })()}
                      </td>
                      <td className="px-3 py-2.5 text-right font-mono text-text-secondary tabular-nums">
                        {feeTotal}
                      </td>
                      <td
                        className={`px-3 py-2.5 text-right font-mono font-semibold tabular-nums ${rClass}`}
                      >
                        {typeof shownR === 'number'
                          ? `${isFloatingR ? 'Tạm ' : ''}${shownR > 0 ? '+' : ''}${shownR.toFixed(2)}R`
                          : isShadow && !o.closed_at
                            ? 'Chờ nến'
                            : '—'}
                      </td>
                      <td className={`px-3 py-2.5 text-right font-mono tabular-nums ${pnlClass}`}>
                        {isShadow ? (
                          <span className="font-sans text-[11px] text-text-muted">
                            Không đặt vốn
                          </span>
                        ) : (
                          <span className="font-bold">
                            {formatAccountMoney(o.net_pnl, rowCurrency, { signed: true })}
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-2.5">
                        <StatusPill status={o.status} order={o} />
                        {o.status === 'closing' && !o.manual_close?.retry_pending && <div className="mt-1 text-[10px] text-[var(--warn-text)]">{closeDetail(o)}</div>}
                      </td>
                      <td className="px-3 py-2.5 text-right">
                        <div className="flex flex-col items-end justify-end gap-1.5">
                          {onOpenOrderOnChart && (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                onOpenOrderOnChart(o);
                              }}
                              title="Mở lệnh này trên Chart Workspace lớn"
                              className="inline-flex min-h-[28px] items-center gap-1 rounded border border-border-base bg-surface-2 px-2 text-[11px] font-semibold text-text-primary hover:border-border-active hover:bg-surface-3"
                            >
                              <CandlestickChart size={12} aria-hidden="true" />
                              <span>Chart</span>
                            </button>
                          )}
                          {closeAction(o)}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {/* Tablet (2-col) & Mobile (1-col) Card Grid */}
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:hidden">
            {visibleRows.map((o) => {
              const isDonchianNoTarget =
                o.exit == null &&
                !o.closed_at &&
                o.target == null &&
                o.strategy?.includes('donchian_ts_momentum');
              const exitTpLabel =
                o.exit != null
                  ? formatPriceValue(o.exit)
                  : o.closed_at
                    ? 'Chưa có dữ liệu'
                    : isDonchianNoTarget
                      ? 'Không áp dụng'
                      : formatPriceValue(o.target);
              const rLabel =
                typeof o.r_multiple === 'number'
                  ? `${o.r_multiple > 0 ? '+' : ''}${o.r_multiple.toFixed(2)}R`
                  : typeof o.floating_r === 'number'
                    ? `Tạm ${o.floating_r > 0 ? '+' : ''}${o.floating_r.toFixed(2)}R`
                    : '—';
              return (
                <article
                  key={o.id}
                  onClick={() => setSelectedOrder(o)}
                  onKeyDown={(e) => {
                    if (e.target !== e.currentTarget) return;
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      setSelectedOrder(o);
                    }
                  }}
                  role="button"
                  tabIndex={0}
                  className="flex min-w-0 cursor-pointer flex-col gap-2 rounded-xl border border-border-base bg-surface-1 p-3 text-left transition-colors hover:border-border-active hover:bg-surface-2"
                >
                  <div className="flex items-center justify-between gap-2">
                    <strong className="font-mono text-[13px] font-bold text-text-primary">
                      {o.ticket ?? o.id} · {o.symbol ?? '—'}
                    </strong>
                    <OrderEnvBadge env={o.environment} />
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <SideChip side={o.side} />
                      <StatusPill status={o.status} order={o} />
                    </div>
                    <strong
                      className={`font-mono text-[13px] font-bold tabular-nums ${
                        typeof o.net_pnl === 'number' && o.net_pnl > 0
                          ? 'text-[var(--bull-text)]'
                          : typeof o.net_pnl === 'number' && o.net_pnl < 0
                            ? 'text-[var(--bear-text)]'
                            : 'text-text-muted'
                      }`}
                    >
                      {o.environment === 'shadow'
                        ? 'Không đặt vốn'
                        : formatAccountMoney(o.net_pnl, o.market === 'futures' ? 'USDT' : 'USD', {
                            signed: true,
                          })}
                    </strong>
                  </div>

                  <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1 rounded-lg border border-border-subtle bg-surface-2 px-2.5 py-2 text-[11px]">
                    <div className="whitespace-nowrap">
                      <span className="text-text-muted">Entry: </span>
                      <span className="font-mono font-semibold text-text-primary tabular-nums">
                        {formatPriceValue(o.entry)}
                      </span>
                    </div>
                    <div className="whitespace-nowrap text-right">
                      <span className="text-text-muted">Exit/TP: </span>
                      <span className="font-mono font-semibold text-text-primary tabular-nums">
                        {exitTpLabel}
                      </span>
                    </div>
                  </div>

                  <div className="flex min-w-0 items-center justify-between gap-2">
                    <span
                      className="min-w-0 truncate font-mono text-[11px] text-text-muted"
                      title={o.strategy ?? undefined}
                    >
                      {o.strategy ?? '—'}
                    </span>
                    <span className="shrink-0 font-mono text-[11px] font-bold text-text-primary tabular-nums">
                      {rLabel}
                    </span>
                  </div>

                  {(o.split_parts?.length ?? 0) > 1 && <div className="text-[11px] text-text-muted">Tách {o.split_parts?.length} phần ({o.split_parts?.map((part) => part.status === 'closed' ? 'đã đóng' : part.status === 'unknown' || part.size == null ? 'chưa rõ' : `${part.size} ${part.unit}`).join(' + ')})</div>}
                  {o.status === 'closing' && !o.manual_close?.retry_pending && <div className="text-[11px] text-[var(--warn-text)]">{closeDetail(o)}</div>}

                  <div className="flex flex-wrap items-center justify-between gap-x-2.5 gap-y-1.5 border-t border-border-subtle pt-2 text-[11px]">
                    <span className="inline-flex items-center gap-1 whitespace-nowrap font-mono text-text-secondary tabular-nums">
                      <Clock size={12} aria-hidden="true" />
                      <span>{formatOrderTimestamp(o.opened_at, tzMode, activeTimeZone)}</span>
                    </span>
                    <div className="flex items-center gap-1.5">
                      {onOpenOrderOnChart && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            onOpenOrderOnChart(o);
                          }}
                          className="inline-flex min-h-11 items-center gap-1 rounded border border-border-base bg-surface-2 px-2 font-mono text-[11px] font-semibold text-text-secondary hover:border-border-active hover:bg-surface-3 hover:text-text-primary"
                        >
                          <CandlestickChart size={12} aria-hidden="true" />
                          <span>Chart</span>
                        </button>
                      )}
                      {closeAction(o)}
                    </div>
                  </div>
                </article>
              );
            })}
          </div>

          {/* Pagination */}
          {total > PAGE_SIZE && (
            <div className="flex items-center justify-between gap-2 rounded-xl border border-border-base bg-surface-1 px-3.5 py-2.5 text-xs text-text-secondary">
              <span className="font-mono tabular-nums">
                Hiển thị {pageStart}–{pageEnd} / {total}
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={offset === 0 || loading}
                  onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                  className="inline-flex min-h-[34px] items-center gap-1 rounded-md border border-border-base bg-surface-2 px-2.5 font-semibold text-text-primary hover:bg-surface-3 disabled:opacity-40"
                >
                  <ChevronLeft size={14} aria-hidden="true" />
                  <span>Trước</span>
                </button>
                <button
                  type="button"
                  disabled={offset + PAGE_SIZE >= total || loading}
                  onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
                  className="inline-flex min-h-[34px] items-center gap-1 rounded-md border border-border-base bg-surface-2 px-2.5 font-semibold text-text-primary hover:bg-surface-3 disabled:opacity-40"
                >
                  <span>Sau</span>
                  <ChevronRight size={14} aria-hidden="true" />
                </button>
              </div>
            </div>
          )}
        </>
      )}

      {selectedOrder && (
        <OrderReplayDrawer
          order={selectedOrder}
          demoMode={demoMode}
          onOpenOnChart={
            onOpenOrderOnChart
              ? (ord) => {
                  setSelectedOrder(null);
                  onOpenOrderOnChart(ord);
                }
              : undefined
          }
          onClose={() => setSelectedOrder(null)}
        />
      )}
      {closeOrder && (
        <CloseOrderModal
          order={items.find((item) => item.id === closeOrder.id) ?? closeOrder}
          retry={closeOrder.status === 'closing'}
          current={items.find((item) => item.id === closeOrder.id) ?? null}
          confirmedToken={closeOrder.manual_close?.recheck.token ?? null}
          onClose={closeModal}
          onSubmit={() => mutate(items.find((item) => item.id === closeOrder.id) ?? closeOrder, closeOrder.status === 'closing' ? 'retry' : 'close', closeOrder.manual_close?.recheck.token)}
        />
      )}
    </div>
  );
}
