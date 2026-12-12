import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Database,
  HardDrive,
  Inbox,
  RefreshCw,
  Search,
  ShieldAlert,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { ScrollReveal } from '../components/sen/ScrollReveal';
import { ShimmerText } from '../components/sen/ThinkingStatus';
import {
  fetchDataCoverage,
  type DataCoverageCandleItem,
  type DataCoverageResponse,
} from '../lib/c7-api';
import { type EnvFilter } from '../lib/shell-config';
import { useTimezone } from '../lib/timezone-context';
import type { UnavailableField } from '../types/brain';

interface DataCoveragePageProps {
  envFilter: EnvFilter;
}

function formatYearsSpan(minSec: number | null, maxSec: number | null): string {
  if (minSec == null || maxSec == null || maxSec <= minSec) return '—';
  const minMs = minSec > 1e12 ? minSec : minSec * 1000;
  const maxMs = maxSec > 1e12 ? maxSec : maxSec * 1000;
  const years = (maxMs - minMs) / (365.25 * 86400 * 1000);
  if (years < 0.1) {
    const days = Math.max(1, Math.round((maxMs - minMs) / 86400000));
    return `${days} ngày`;
  }
  return `${years.toFixed(1)} năm`;
}

function normalizeTf(tf: string): string {
  const lower = tf.toLowerCase();
  if (lower === '15m' || lower === 'm15') return 'M15';
  if (lower === '4h' || lower === 'h4') return 'H4';
  if (lower === '1d' || lower === 'd1') return 'D1';
  return tf.toUpperCase();
}

function isForexSource(item: DataCoverageCandleItem): boolean {
  const src = item.source.toLowerCase();
  return src.includes('exness') || src.includes('forex') || item.provenance === 'workspace_candles';
}

function CapabilityBadge({ field }: { field: UnavailableField | undefined }) {
  if (!field || field.status === 'unavailable') {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-warn-border bg-warn-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-[var(--warn-text)] whitespace-nowrap">
        <Clock size={11} aria-hidden="true" />
        <span>Thiếu (unavailable)</span>
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded border border-bull-border bg-bull-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-bull whitespace-nowrap">
      <CheckCircle2 size={11} aria-hidden="true" />
      <span>Đủ ({String(field.value ?? 'ok')})</span>
    </span>
  );
}

export function DataCoveragePage({ envFilter }: DataCoveragePageProps) {
  const {
    activeOffsetLabel,
    formatDateOnly: fmtDateOnly,
    formatDateTime: fmtDateTime,
  } = useTimezone();
  const [data, setData] = useState<DataCoverageResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [venueFilter, setVenueFilter] = useState<'all' | 'mexc' | 'exness'>('all');
  const [tfFilter, setTfFilter] = useState<'all' | 'M15' | 'H4' | 'D1'>('all');
  const [search, setSearch] = useState('');

  const loadCoverage = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchDataCoverage();
      setData(res);
    } catch (err) {
      setData(null);
      setError(
        err instanceof Error ? err.message : 'Không tải được độ phủ dữ liệu từ /api/data/coverage',
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadCoverage();
  }, [loadCoverage]);

  const gapAuditMap = useMemo(() => {
    const map = new Map<string, { count: number; lastChecked: string | number | null }>();
    for (const audit of data?.gaps?.audits ?? []) {
      const existing = map.get(audit.symbol);
      if (!existing) {
        map.set(audit.symbol, { count: audit.count, lastChecked: audit.last_checked_at });
      } else {
        existing.count += audit.count;
      }
    }
    return map;
  }, [data]);

  const filteredCandles = useMemo(() => {
    const rows = data?.candles ?? [];
    const q = search.trim().toLowerCase();
    return rows.filter((item) => {
      const forex = isForexSource(item);
      if (envFilter === 'paper' && forex) return false;
      if ((envFilter === 'demo' || envFilter === 'shadow') && !forex) return false;

      if (venueFilter === 'mexc' && forex) return false;
      if (venueFilter === 'exness' && !forex) return false;

      if (tfFilter !== 'all' && normalizeTf(item.timeframe) !== tfFilter) return false;

      if (q && !item.symbol.toLowerCase().includes(q) && !item.source.toLowerCase().includes(q)) {
        return false;
      }
      return true;
    });
  }, [data, envFilter, venueFilter, tfFilter, search]);

  const coverageSummary = useMemo(() => {
    const rows = data?.candles ?? [];
    if (rows.length === 0) {
      return { spanLabel: 'Chưa có nến', subLabel: '0 chuỗi dữ liệu trong DB' };
    }
    let minSpan = Infinity;
    let maxSpan = 0;
    for (const r of rows) {
      if (r.min_time != null && r.max_time != null && r.max_time > r.min_time) {
        const minMs = r.min_time > 1e12 ? r.min_time : r.min_time * 1000;
        const maxMs = r.max_time > 1e12 ? r.max_time : r.max_time * 1000;
        const y = (maxMs - minMs) / (365.25 * 86400 * 1000);
        if (y < minSpan) minSpan = y;
        if (y > maxSpan) maxSpan = y;
      }
    }
    const spanText =
      Number.isFinite(minSpan) && maxSpan > 0
        ? `${minSpan.toFixed(1)} – ${maxSpan.toFixed(1)} năm`
        : `${rows.length} chuỗi`;
    return {
      spanLabel: spanText,
      subLabel: `${rows.length} chuỗi cặp × khung trong DB`,
    };
  }, [data]);

  return (
    <div className="flex flex-col gap-4">
      {/* Page Header */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="font-display text-xl font-bold leading-tight text-text-primary">
            Dữ liệu Lịch sử &amp; Độ phủ
          </h1>
          <p className="mt-1 text-xs text-text-muted">
            Độ phủ nến theo cặp × timeframe (M15/H4/D1), gap, funding/spread/swap, backfill và trạng
            thái Holdout
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadCoverage()}
          className="inline-flex min-h-[36px] items-center gap-1.5 rounded-md border border-border-base bg-surface-2 px-3 text-xs font-semibold text-text-primary hover:bg-surface-3"
        >
          <RefreshCw size={13} className={loading ? 'animate-spin' : ''} aria-hidden="true" />
          <span>Làm mới</span>
        </button>
      </div>

      {/* Warning Banner: DB Size & Holdout */}
      <div
        role="note"
        className="flex items-start gap-3 rounded-xl border border-warn-border bg-warn-bg px-4 py-3 text-xs text-[var(--warn-text)]"
      >
        <AlertTriangle size={18} className="mt-0.5 shrink-0" aria-hidden="true" />
        <div className="space-y-0.5">
          <strong className="block font-semibold">
            Dung lượng bảng/index thực tế: CHƯA ĐO (chờ chạy pg_total_relation_size khi được phép)
          </strong>
          <p className="opacity-90">
            Bộ 340d/93d cũ đã từng sử dụng — không dùng làm holdout. Holdout 6 tháng mới cần chứng
            minh chưa từng xem.
          </p>
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-xl border border-bear-border bg-bear-bg px-4 py-3 text-xs text-[var(--bear-text)]"
        >
          <AlertTriangle size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
          <div>
            <strong className="block">Không tải được dữ liệu độ phủ (fail-closed)</strong>
            <span className="mt-0.5 block opacity-90">{error}</span>
          </div>
        </div>
      )}

      {/* 4 Stat Strip */}
      <section
        aria-label="Tóm tắt độ phủ dữ liệu"
        className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4"
      >
        <article className="flex flex-col gap-1 rounded-xl border border-border-base bg-surface-1 p-4">
          <span className="text-[11px] font-semibold text-text-muted">Độ phủ lịch sử đo được</span>
          <div className="font-mono text-xl font-bold text-text-primary tabular-nums">
            {loading ? '—' : coverageSummary.spanLabel}
          </div>
          <span className="text-[11px] text-text-muted">
            {loading ? (
              <ShimmerText active>Đang truy vấn DB...</ShimmerText>
            ) : (
              coverageSummary.subLabel
            )}
          </span>
        </article>

        <article className="flex flex-col gap-1 rounded-xl border border-border-base bg-surface-1 p-4">
          <span className="text-[11px] font-semibold text-text-muted">
            Funding / Swap / Spread lịch sử
          </span>
          <div className="font-mono text-xl font-bold text-[var(--warn-text)]">
            {loading ? '—' : 'Thiếu chuỗi lịch sử'}
          </div>
          <span className="text-[11px] text-text-muted">
            Chặn kết luận hiệu năng khi thiếu provenance
          </span>
        </article>

        <article className="flex flex-col gap-1 rounded-xl border border-border-base bg-surface-1 p-4">
          <span className="text-[11px] font-semibold text-text-muted">Trạng thái Holdout</span>
          <div className="font-mono text-xl font-bold text-[var(--warn-text)]">Cần xác minh</div>
          <span className="text-[11px] text-text-muted">Bộ 340d/93d cũ đã từng sử dụng</span>
        </article>

        <article className="flex flex-col gap-1 rounded-xl border border-border-base bg-surface-1 p-4">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] font-semibold text-text-muted">Dung lượng DB đo thực</span>
            <HardDrive size={14} className="text-text-muted" aria-hidden="true" />
          </div>
          <div className="font-mono text-xl font-bold text-text-primary">Chưa đo</div>
          <span className="text-[11px] text-text-muted">
            Chạy pg_total_relation_size khi được phép
          </span>
        </article>
      </section>

      {/* Capability Status Cards (Funding / Spread / Swap) */}
      <ScrollReveal>
        <section
          aria-label="Tình trạng chuỗi chi phí lịch sử"
          className="grid grid-cols-1 gap-3 md:grid-cols-3"
        >
          {[
            { title: 'Funding lịch sử (MEXC)', field: data?.funding },
            { title: 'Tick Spread lịch sử', field: data?.spread },
            { title: 'Swap lịch sử (Exness)', field: data?.swap },
          ].map((cap) => (
            <article
              key={cap.title}
              className="flex flex-col gap-2 rounded-xl border border-border-base bg-surface-1 p-3.5"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-semibold text-text-primary">{cap.title}</span>
                <CapabilityBadge field={cap.field} />
              </div>
              <p className="text-[11px] leading-relaxed text-text-muted">
                {cap.field?.reason ?? 'Đang kiểm tra từ /api/data/coverage...'}
              </p>
              {cap.field?.source && (
                <span className="mt-auto font-mono text-[10px] text-text-muted">
                  Nguồn: {cap.field.source}
                </span>
              )}
            </article>
          ))}
        </section>
      </ScrollReveal>

      {/* Filter Bar & Candle Coverage Table */}
      <section className="overflow-hidden rounded-xl border border-border-base bg-surface-1">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border-base px-4 py-3">
          <div className="flex items-center gap-2">
            <Database size={15} className="text-text-muted" aria-hidden="true" />
            <h2 className="font-display text-sm font-bold text-text-primary">
              Độ phủ Nến theo Cặp × Timeframe ({filteredCandles.length})
            </h2>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {/* Search */}
            <label className="relative flex items-center">
              <Search
                size={13}
                className="pointer-events-none absolute left-2.5 text-text-muted"
                aria-hidden="true"
              />
              <input
                type="search"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Lọc cặp..."
                aria-label="Lọc cặp dữ liệu"
                className="min-h-[32px] w-36 rounded-md border border-border-base bg-surface-2 pl-7 pr-2 text-xs text-text-primary placeholder:text-text-muted"
              />
            </label>

            {/* Venue filter */}
            <div className="flex items-center rounded-md border border-border-base bg-surface-2 p-0.5 text-[11px]">
              {(
                [
                  { id: 'all', label: 'Tất cả' },
                  { id: 'mexc', label: 'MEXC' },
                  { id: 'exness', label: 'Exness' },
                ] as const
              ).map((v) => (
                <button
                  key={v.id}
                  type="button"
                  onClick={() => setVenueFilter(v.id)}
                  className={`rounded px-2 py-1 font-semibold transition-colors ${
                    venueFilter === v.id
                      ? 'bg-surface-1 text-text-primary shadow-xs'
                      : 'text-text-muted hover:text-text-primary'
                  }`}
                >
                  {v.label}
                </button>
              ))}
            </div>

            {/* Timeframe filter */}
            <div className="flex items-center rounded-md border border-border-base bg-surface-2 p-0.5 text-[11px]">
              {(['all', 'M15', 'H4', 'D1'] as const).map((tf) => (
                <button
                  key={tf}
                  type="button"
                  onClick={() => setTfFilter(tf)}
                  className={`rounded px-2 py-1 font-mono font-semibold transition-colors ${
                    tfFilter === tf
                      ? 'bg-surface-1 text-text-primary shadow-xs'
                      : 'text-text-muted hover:text-text-primary'
                  }`}
                >
                  {tf === 'all' ? 'All TF' : tf}
                </button>
              ))}
            </div>
          </div>
        </div>

        {loading ? (
          <div className="space-y-2 p-4" role="status" aria-label="Đang tải độ phủ dữ liệu">
            <div className="h-8 w-full animate-pulse rounded bg-surface-2" />
            <div className="h-8 w-full animate-pulse rounded bg-surface-2" />
            <div className="h-8 w-3/4 animate-pulse rounded bg-surface-2" />
          </div>
        ) : filteredCandles.length === 0 ? (
          <div className="flex items-start gap-3 p-6 text-xs text-text-secondary">
            <Inbox size={18} className="mt-0.5 shrink-0 text-text-muted" aria-hidden="true" />
            <div>
              <strong className="block text-text-primary">
                {(data?.candles?.length ?? 0) === 0
                  ? 'Chưa có dữ liệu nến trong cơ sở dữ liệu'
                  : 'Không có chuỗi dữ liệu nào khớp bộ lọc'}
              </strong>
              <span className="mt-0.5 block text-text-muted">
                {(data?.candles?.length ?? 0) === 0
                  ? 'Bảng market_candles và workspace_candles hiện trống. Cần chạy backfill hoặc bật feed thu dữ liệu trước khi kiểm chứng.'
                  : 'Thử đổi bộ lọc sàn, timeframe hoặc từ khóa tìm kiếm.'}
              </span>
            </div>
          </div>
        ) : (
          <>
            {/* Desktop Table */}
            <div className="hidden overflow-x-auto lg:block">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-border-base bg-surface-2 text-[11px] font-semibold text-text-muted">
                    <th className="px-4 py-2.5">Cặp / Sàn</th>
                    <th className="px-4 py-2.5">Khung</th>
                    <th className="px-4 py-2.5">Khoảng thời gian ({activeOffsetLabel})</th>
                    <th className="px-4 py-2.5 text-right">Số nến &amp; Độ phủ</th>
                    <th className="px-4 py-2.5">Gap Audit</th>
                    <th className="px-4 py-2.5">Funding / Swap</th>
                    <th className="px-4 py-2.5">Spread Source</th>
                    <th className="px-4 py-2.5 text-right">Backfill / Provenance</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-subtle">
                  {filteredCandles.map((row, idx) => {
                    const forex = isForexSource(row);
                    const tfLabel = normalizeTf(row.timeframe);
                    const audit = gapAuditMap.get(row.symbol);
                    const costLabel = forex
                      ? data?.swap?.status === 'unavailable'
                        ? 'Swap lịch sử: Thiếu'
                        : 'Swap: Có'
                      : data?.funding?.status === 'unavailable'
                        ? 'Funding lịch sử: Thiếu'
                        : 'Funding: Có';

                    return (
                      <tr
                        key={`${row.provenance}-${row.source}-${row.symbol}-${row.timeframe}-${row.price_type ?? ''}-${idx}`}
                        className="hover:bg-surface-2/60"
                      >
                        <td className="px-4 py-2.5">
                          <div className="font-mono font-bold text-text-primary">{row.symbol}</div>
                          <div className="text-[11px] text-text-muted">{row.source}</div>
                        </td>
                        <td className="px-4 py-2.5 font-mono text-text-secondary">
                          {tfLabel}
                          {row.price_type ? ` · ${row.price_type}` : ''}
                        </td>
                        <td
                          className="px-4 py-2.5 font-mono text-text-secondary tabular-nums"
                          title={`${fmtDateTime(row.min_time)} → ${fmtDateTime(row.max_time)}`}
                        >
                          {fmtDateOnly(row.min_time)} → {fmtDateOnly(row.max_time)}
                        </td>
                        <td className="px-4 py-2.5 text-right font-mono tabular-nums">
                          <div className="font-bold text-text-primary">
                            {row.count.toLocaleString('en-US')} nến
                          </div>
                          <div className="text-[11px] text-text-muted">
                            {formatYearsSpan(row.min_time, row.max_time)}
                          </div>
                        </td>
                        <td className="px-4 py-2.5 text-text-secondary">
                          {audit ? `${audit.count} bản ghi audit` : forex ? 'Chưa audit' : '—'}
                        </td>
                        <td className="px-4 py-2.5 text-[var(--warn-text)]">{costLabel}</td>
                        <td className="px-4 py-2.5 font-mono text-[11px] text-text-muted">
                          {row.provenance}
                        </td>
                        <td className="px-4 py-2.5 text-right">
                          <span className="inline-flex items-center gap-1 rounded border border-warn-border bg-warn-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-[var(--warn-text)] whitespace-nowrap">
                            <Clock size={11} aria-hidden="true" />
                            <span>Thiếu chi phí lịch sử</span>
                          </span>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {/* Mobile & Tablet Cards */}
            <div className="grid grid-cols-1 divide-y divide-border-subtle sm:grid-cols-2 sm:gap-px sm:divide-y-0 sm:bg-border-subtle lg:hidden">
              {filteredCandles.map((row, idx) => {
                const forex = isForexSource(row);
                const tfLabel = normalizeTf(row.timeframe);
                return (
                  <div
                    key={`m-${row.provenance}-${row.symbol}-${row.timeframe}-${idx}`}
                    className="flex flex-col gap-1.5 bg-surface-1 p-3.5 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div>
                        <span className="font-mono font-bold text-text-primary">{row.symbol}</span>
                        <span className="ml-2 text-[11px] text-text-muted">{row.source}</span>
                      </div>
                      <span className="rounded border border-border-base bg-surface-2 px-2 py-0.5 font-mono text-[11px] font-semibold text-text-secondary">
                        {tfLabel}
                        {row.price_type ? `·${row.price_type}` : ''}
                      </span>
                    </div>
                    <div className="flex items-center justify-between font-mono text-[11px] text-text-secondary tabular-nums">
                      <span title={`${fmtDateTime(row.min_time)} → ${fmtDateTime(row.max_time)}`}>
                        {fmtDateOnly(row.min_time)} → {fmtDateOnly(row.max_time)}
                      </span>
                      <span className="font-bold text-text-primary">
                        {row.count.toLocaleString('en-US')} nến (
                        {formatYearsSpan(row.min_time, row.max_time)})
                      </span>
                    </div>
                    <div className="flex items-center justify-between text-[11px] text-text-muted">
                      <span>{forex ? 'Swap lịch sử: Thiếu' : 'Funding lịch sử: Thiếu'}</span>
                      <span className="font-mono">{row.provenance}</span>
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        )}
      </section>

      {/* Gap Audits Footer Note */}
      <section className="flex items-start gap-2.5 rounded-xl border border-border-base bg-surface-1 px-4 py-3 text-xs text-text-muted">
        <ShieldAlert size={16} className="mt-0.5 shrink-0 text-text-secondary" aria-hidden="true" />
        <div>
          <strong className="text-text-primary">
            Ghi chú kiểm tra Gap ({data?.gaps?.source ?? 'forex_gap_audits'}):
          </strong>{' '}
          {data?.gaps?.note ??
            'Audit records, not a complete gap count; session calendars apply. Không suy gap cuối tuần Forex thành lỗi.'}
        </div>
      </section>
    </div>
  );
}
