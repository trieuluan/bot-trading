import {
  AlertTriangle,
  ChevronDown,
  Inbox,
  Plus,
  RefreshCw,
  WifiOff,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { EnvironmentBadge } from '../components/shell/EnvironmentBadge';
import { EvalStateBadge } from '../components/chart/EvalStateBadge';
import {
  WorkspaceChartCanvas,
  type ChartOverlayToggles,
} from '../components/chart/WorkspaceChartCanvas';
import { PairSwitcherPopover } from '../components/chart/PairSwitcherPopover';
import { ManualOrderDrawer } from '../components/chart/ManualOrderDrawer';
import { EmbeddedBotBrain } from '../components/brain/EmbeddedBotBrain';
import {
  computeNextCandleClose,
  fetchBrainOverview,
  fetchPortfolioOverview,
  fetchServerTimeOffset,
  fetchUnifiedOrders,
  fetchWorkspaceCandles,
} from '../lib/c7-api';
import {
  buildIllustrativePairOverview,
  buildReferenceCandles,
  buildUnavailablePairOverview,
  formatPairPrice,
  getAllIllustrativePairs,
  mapBrainOverviewResponse,
} from '../lib/brain-data';
import { UNIFIED_PAIRS, findPair, type UnifiedPair } from '../lib/shell-config';
import type { Candle } from '../types/trading';
import type {
  BrainDataMode,
  BrainTimeframe,
  DiagnosticUiState,
  PairBrainOverview,
  StrategyId,
} from '../types/brain';

interface ChartWorkspacePageProps {
  symbol: string;
  haltedAll: boolean;
  apiConnected: boolean;
  onSelectPair: (pair: UnifiedPair) => void;
  onNavigateBrainOverview: () => void;
}

export function ChartWorkspacePage({
  symbol,
  haltedAll,
  apiConnected,
  onSelectPair,
  onNavigateBrainOverview,
}: ChartWorkspacePageProps) {
  const pair = useMemo(() => findPair(symbol), [symbol]);
  const [timeframe, setTimeframe] = useState<BrainTimeframe>('H4');
  const [switcherOpen, setSwitcherOpen] = useState(false);
  const [orderDrawerOpen, setOrderDrawerOpen] = useState(false);

  const [dataMode, setDataMode] = useState<BrainDataMode>(() => {
    const params = new URLSearchParams(window.location.search);
    return params.get('demo') === '1' ? 'demo_preview' : 'live';
  });

  const [forcedState, setForcedState] = useState<DiagnosticUiState>(() => {
    const params = new URLSearchParams(window.location.search);
    const s = params.get('state') as DiagnosticUiState | null;
    return s && ['loading', 'empty', 'error', 'unavailable', 'stale'].includes(s)
      ? s
      : 'normal';
  });

  const [candles, setCandles] = useState<Candle[]>([]);
  const [loading, setLoading] = useState(false);
  const [apiError, setApiError] = useState<string | null>(null);
  const [isStale, setIsStale] = useState(false);
  const [portfolioEquityUsd, setPortfolioEquityUsd] = useState(5691.02);

  const [overlays, setOverlays] = useState<ChartOverlayToggles>({
    entryZone: true,
    slTp: true,
    ema50200: true,
    botSignals: true,
  });

  const [serverOffsetMs, setServerOffsetMs] = useState(0);
  const [countdown, setCountdown] = useState(() =>
    computeNextCandleClose(timeframe, 0),
  );
  const [livePairs, setLivePairs] = useState<PairBrainOverview[] | null>(null);

  const overview: PairBrainOverview = useMemo(() => {
    if (dataMode === 'demo_preview') {
      return buildIllustrativePairOverview(pair);
    }
    const found = livePairs?.find((item) => item.pair.symbol === pair.symbol);
    if (found) return found;
    return buildUnavailablePairOverview(
      pair,
      apiError ?? 'Chưa có bản ghi evaluation_trace C7 cho cặp này',
    );
  }, [dataMode, pair, apiError, livePairs]);

  const [selectedStrategyId, setSelectedStrategyId] = useState<StrategyId>(
    overview.primaryStrategyId,
  );

  // Sync primary strategy when switching pair
  useEffect(() => {
    setSelectedStrategyId(overview.primaryStrategyId);
  }, [pair.symbol, overview.primaryStrategyId]);

  // Anchor countdown to server UTC time
  useEffect(() => {
    let cancelled = false;
    fetchServerTimeOffset().then(({ offsetMs }) => {
      if (!cancelled) {
        setServerOffsetMs(offsetMs);
        setCountdown(computeNextCandleClose(timeframe, offsetMs));
      }
    });
    return () => {
      cancelled = true;
    };
  }, [timeframe]);

  useEffect(() => {
    setCountdown(computeNextCandleClose(timeframe, serverOffsetMs));
    const id = window.setInterval(() => {
      setCountdown(computeNextCandleClose(timeframe, serverOffsetMs));
    }, 1000);
    return () => window.clearInterval(id);
  }, [timeframe, serverOffsetMs]);

  const loadData = useCallback(async () => {
    if (dataMode === 'demo_preview') {
      const refOverview = buildIllustrativePairOverview(pair);
      setCandles(
        buildReferenceCandles(
          pair,
          timeframe,
          refOverview.price ?? 100,
          48,
        ),
      );
      setApiError(null);
      setIsStale(false);
      setLoading(false);
      return;
    }

    setLoading(true);
    setApiError(null);
    try {
      const [candleRes, portfolioRes, , brainRes] = await Promise.all([
        fetchWorkspaceCandles(pair, timeframe, 240),
        fetchPortfolioOverview(pair.env).catch(() => null),
        fetchUnifiedOrders({ symbol: pair.symbol, limit: 10 }).catch(() => null),
        fetchBrainOverview().catch(() => null),
      ]);
      if (brainRes && Array.isArray(brainRes.pairs)) {
        setLivePairs(mapBrainOverviewResponse(brainRes.pairs));
      }
      setCandles(candleRes.candles);
      setIsStale(candleRes.isStale);
      if (portfolioRes && portfolioRes.accounts.length > 0) {
        const bal = portfolioRes.accounts[0].balance;
        if (typeof bal === 'number' && bal > 0) {
          setPortfolioEquityUsd(bal);
        }
      }
    } catch (err) {
      setCandles([]);
      setIsStale(false);
      setApiError(
        err instanceof Error ? err.message : 'Không tải được dữ liệu nến C7.',
      );
    } finally {
      setLoading(false);
    }
  }, [dataMode, pair, timeframe]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const allSwitcherPairs = useMemo(() => {
    if (dataMode === 'demo_preview') {
      return getAllIllustrativePairs();
    }
    return livePairs ?? UNIFIED_PAIRS.map((p) => buildUnavailablePairOverview(p));
  }, [dataMode, livePairs]);

  const activeEvaluation = overview.evaluations[selectedStrategyId];
  const latestCandle = candles.length > 0 ? candles[candles.length - 1] : null;
  const prevCandle = candles.length > 1 ? candles[candles.length - 2] : null;
  const changePct =
    latestCandle && prevCandle && prevCandle.close > 0
      ? ((latestCandle.close - prevCandle.close) / prevCandle.close) * 100
      : overview.change24hPct;

  const effectiveUiState: DiagnosticUiState = useMemo(() => {
    if (forcedState !== 'normal') return forcedState;
    if (loading) return 'loading';
    if (apiError) return 'error';
    if (candles.length === 0) return 'empty';
    if (isStale) return 'stale';
    return 'normal';
  }, [forcedState, loading, apiError, candles.length, isStale]);

  const displayPrice = latestCandle?.close ?? overview.price;

  return (
    <div className="flex flex-col gap-3.5">
      {/* Top Workspace Control Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setSwitcherOpen(true)}
            aria-label="Mở bộ chọn 21 cặp"
            className="inline-flex min-h-[40px] flex-wrap items-center gap-2 rounded-lg border border-border-base bg-surface-1 px-3 py-1.5 text-left transition-colors hover:border-border-active hover:bg-surface-2"
          >
            <span className="font-display text-sm font-bold text-text-primary">
              {pair.display}
            </span>
            <span className="font-mono text-xs font-semibold text-text-primary tabular-nums">
              {formatPairPrice(displayPrice, pair.decimals)}
            </span>
            <EnvironmentBadge env={pair.env} label={pair.envLabel} />
            <EvalStateBadge
              state={overview.evalState}
              label={overview.signalLabel}
            />
            <span className="hidden rounded border border-border-base bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-text-muted sm:inline">
              ⌘K
            </span>
            <ChevronDown size={14} className="text-text-muted" aria-hidden="true" />
          </button>

          <button
            type="button"
            onClick={() => {
              setForcedState('normal');
              setDataMode((m) => (m === 'demo_preview' ? 'live' : 'demo_preview'));
            }}
            className={`inline-flex min-h-[34px] items-center rounded-md border px-2.5 font-mono text-[11px] font-semibold transition-colors ${
              dataMode === 'demo_preview'
                ? 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
                : 'border-border-base bg-surface-2 text-text-secondary hover:bg-surface-3'
            }`}
          >
            {dataMode === 'demo_preview' ? 'DỮ LIỆU MINH HỌA' : 'Dữ liệu C7 thực'}
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* H4 / D1 Timeframe Switcher (No M15) */}
          <div
            role="group"
            aria-label="Chọn khung thời gian H4 hoặc D1"
            className="inline-flex rounded-lg border border-border-base bg-surface-1 p-0.5"
          >
            {(['H4', 'D1'] as BrainTimeframe[]).map((tf) => {
              const active = timeframe === tf;
              return (
                <button
                  key={tf}
                  type="button"
                  onClick={() => setTimeframe(tf)}
                  className={`min-h-[32px] rounded-md px-3 font-mono text-xs font-bold transition-colors ${
                    active
                      ? 'bg-surface-3 text-text-primary'
                      : 'text-text-muted hover:text-text-primary'
                  }`}
                >
                  {tf}
                </button>
              );
            })}
          </div>

          <button
            type="button"
            onClick={() => setOrderDrawerOpen(true)}
            className="inline-flex min-h-[36px] items-center gap-1.5 rounded-lg border border-border-base bg-surface-2 px-3 text-xs font-semibold text-text-primary transition-colors hover:border-border-active hover:bg-surface-3"
          >
            <Plus size={14} aria-hidden="true" />
            <span>Đặt lệnh (Thủ công)</span>
          </button>
        </div>
      </div>

      {/* Main Chart Card */}
      <section
        aria-label={`Biểu đồ ${pair.display} ${timeframe}`}
        className="flex flex-col gap-3 rounded-xl border border-border-base bg-surface-1 p-3.5"
      >
        {/* OHLCV + Overlay toggles */}
        <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-border-subtle pb-2.5">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-xs tabular-nums">
            <span className="font-semibold text-text-primary">
              {pair.display} · {timeframe} UTC
            </span>
            {latestCandle ? (
              <>
                <span className="text-text-muted">
                  O <strong className="text-text-primary">{formatPairPrice(latestCandle.open, pair.decimals)}</strong>
                </span>
                <span className="text-text-muted">
                  H <strong className="text-text-primary">{formatPairPrice(latestCandle.high, pair.decimals)}</strong>
                </span>
                <span className="text-text-muted">
                  L <strong className="text-text-primary">{formatPairPrice(latestCandle.low, pair.decimals)}</strong>
                </span>
                <span className="text-text-muted">
                  C{' '}
                  <strong
                    className={
                      (changePct ?? 0) >= 0 ? 'text-bull' : 'text-[var(--bear-text)]'
                    }
                  >
                    {formatPairPrice(latestCandle.close, pair.decimals)}
                    {changePct !== null &&
                      ` (${changePct >= 0 ? '+' : ''}${changePct.toFixed(2)}%)`}
                  </strong>
                </span>
              </>
            ) : (
              <span className="text-text-muted">Chưa có dữ liệu OHLC</span>
            )}
            <span className="text-text-muted">
              Spread{' '}
              {overview.spread !== null
                ? overview.spread.toFixed(pair.decimals)
                : '—'}
              {pair.market === 'futures' && overview.fundingRate !== null
                ? ` · +${(overview.fundingRate * 100).toFixed(4)}%`
                : ''}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                { key: 'entryZone', label: 'Vùng vào lệnh' },
                { key: 'slTp', label: 'SL (2 ATR) / TP' },
                { key: 'ema50200', label: 'EMA50/200' },
                { key: 'botSignals', label: 'Tín hiệu Bot' },
              ] as { key: keyof ChartOverlayToggles; label: string }[]
            ).map((chip) => {
              const active = overlays[chip.key];
              return (
                <button
                  key={chip.key}
                  type="button"
                  aria-pressed={active}
                  onClick={() =>
                    setOverlays((prev) => ({ ...prev, [chip.key]: !prev[chip.key] }))
                  }
                  className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                    active
                      ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)]'
                      : 'border-border-base bg-surface-2 text-text-muted hover:text-text-primary'
                  }`}
                >
                  {chip.label}
                </button>
              );
            })}
          </div>
        </div>

        {/* Diagnostic / API States */}
        {effectiveUiState === 'stale' && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-warn-border bg-warn-bg px-3 py-2 text-xs text-[var(--warn-text)]">
            <div className="flex items-center gap-2">
              <WifiOff size={15} className="shrink-0" aria-hidden="true" />
              <span>
                <strong>Dữ liệu nến {timeframe} đang stale:</strong> Tạm dừng phát tín hiệu mới cho đến khi nhận nến đóng hợp lệ.
              </span>
            </div>
            <button
              type="button"
              onClick={loadData}
              className="rounded border border-warn-border bg-surface-1 px-2 py-1 text-[11px] font-semibold text-text-primary hover:bg-surface-2"
            >
              Tải lại
            </button>
          </div>
        )}

        {effectiveUiState === 'loading' ? (
          <div
            role="status"
            aria-label="Đang tải dữ liệu biểu đồ"
            className="flex h-[340px] flex-col justify-between rounded-lg border border-border-subtle bg-canvas p-4 sm:h-[380px] lg:h-[400px]"
          >
            <div className="h-4 w-48 animate-pulse rounded bg-surface-3" />
            <div className="grid grid-cols-12 items-end gap-2 py-6">
              {Array.from({ length: 12 }).map((_, i) => (
                <div
                  key={i}
                  style={{ height: `${32 + ((i * 19) % 120)}px` }}
                  className="animate-pulse rounded bg-surface-2"
                />
              ))}
            </div>
            <div className="h-3 w-64 animate-pulse rounded bg-surface-3" />
          </div>
        ) : effectiveUiState === 'error' ? (
          <div className="flex min-h-[280px] flex-col items-center justify-center gap-3 rounded-lg border border-bear-border bg-bear-bg/50 p-6 text-center">
            <AlertTriangle size={24} className="text-[var(--bear-text)]" aria-hidden="true" />
            <div className="max-w-md space-y-1">
              <h3 className="text-sm font-bold text-[var(--bear-text)]">
                Không tải được dữ liệu nến từ API C7
              </h3>
              <p className="text-xs text-text-secondary">
                {apiError ?? 'Lỗi kết nối máy chủ. Hệ thống fail-closed, không tự giả lập kết quả thành công.'}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={loadData}
                className="inline-flex min-h-[36px] items-center gap-1.5 rounded-md border border-border-base bg-surface-1 px-3 text-xs font-semibold text-text-primary hover:bg-surface-2"
              >
                <RefreshCw size={13} aria-hidden="true" />
                <span>Thử lại</span>
              </button>
              <button
                type="button"
                onClick={() => {
                  setForcedState('normal');
                  setDataMode('demo_preview');
                }}
                className="inline-flex min-h-[36px] items-center rounded-md border border-warn-border bg-warn-bg px-3 text-xs font-semibold text-[var(--warn-text)] hover:opacity-90"
              >
                Xem dữ liệu minh họa
              </button>
            </div>
          </div>
        ) : effectiveUiState === 'unavailable' ? (
          <div className="flex min-h-[280px] flex-col items-center justify-center gap-3 rounded-lg border border-border-base bg-surface-2/60 p-6 text-center">
            <AlertTriangle size={24} className="text-text-muted" aria-hidden="true" />
            <div className="max-w-md space-y-1">
              <h3 className="text-sm font-bold text-text-primary">
                Trạng thái UNAVAILABLE · Thiếu capability bắt buộc
              </h3>
              <p className="text-xs text-text-muted">
                Thiếu chuỗi nến H4/D1 hoặc capability as-of (funding/swap). Không phát tín hiệu mới.
              </p>
            </div>
          </div>
        ) : effectiveUiState === 'empty' ? (
          <div className="flex min-h-[280px] flex-col items-center justify-center gap-3 rounded-lg border border-border-subtle bg-surface-2/40 p-6 text-center">
            <Inbox size={24} className="text-text-muted" aria-hidden="true" />
            <div className="max-w-md space-y-1">
              <h3 className="text-sm font-bold text-text-primary">
                Chưa có nến H4/D1 cho {pair.display}
              </h3>
              <p className="text-xs text-text-muted">
                Kho dữ liệu chưa có nến đóng cho cặp này. Chuyển sang cặp khác hoặc bật chế độ dữ liệu minh họa để xem cấu trúc.
              </p>
            </div>
          </div>
        ) : (
          <WorkspaceChartCanvas
            pair={pair}
            candles={candles}
            evaluation={activeEvaluation}
            overlays={overlays}
          />
        )}
      </section>

      {/* Embedded Bot Brain Panel */}
      <EmbeddedBotBrain
        overview={overview}
        selectedStrategyId={selectedStrategyId}
        timeframe={timeframe}
        countdown={countdown}
        onSelectStrategy={setSelectedStrategyId}
        onNavigateBrainOverview={onNavigateBrainOverview}
      />

      {/* Pair Switcher Popover */}
      <PairSwitcherPopover
        open={switcherOpen}
        pairs={allSwitcherPairs}
        selectedSymbol={pair.symbol}
        onClose={() => setSwitcherOpen(false)}
        onSelectPair={onSelectPair}
      />

      {/* Manual Order Drawer */}
      <ManualOrderDrawer
        open={orderDrawerOpen}
        pair={pair}
        evaluation={activeEvaluation}
        currentPrice={displayPrice}
        haltedAll={haltedAll}
        apiConnected={apiConnected}
        portfolioEquityUsd={portfolioEquityUsd}
        riskUsedPct={overview.riskUsedPct}
        riskCapPct={overview.riskCapPct}
        isStale={effectiveUiState === 'stale'}
        onClose={() => setOrderDrawerOpen(false)}
      />
    </div>
  );
}
