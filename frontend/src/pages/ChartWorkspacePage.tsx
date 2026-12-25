import {
  AlertTriangle,
  ChevronDown,
  ClipboardList,
  History,
  Inbox,
  Maximize2,
  Minimize2,
  MoreHorizontal,
  Plus,
  RefreshCw,
  WifiOff,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { formatTimeOnly } from '../lib/timezone';
import { useTimezone } from '../lib/timezone-context';
import { updateForexMode } from '../lib/forex-mode';
import { takeProfitText } from '../lib/take-profits';
import { EnvironmentBadge } from '../components/shell/EnvironmentBadge';
import { EvalStateBadge } from '../components/chart/EvalStateBadge';
import {
  OrderQuickSwitcherBar,
  classifyPairOrders,
  formatShortUtcTime,
  isOrderCurrentlyDisplayed,
  resolveOrderLiveR,
  shortStrategyName,
  type PinnedExternalChip,
} from '../components/chart/OrderQuickSwitcherBar';
import { fmtR } from '../components/chart/ChartPositionClusterTag';
import { computeLiveOrderMetrics, matchesChartSource } from '../lib/forex-order-source';
import {
  WorkspaceChartCanvas,
  type ChartOverlayToggles,
  type ChartPositionOverlay,
} from '../components/chart/WorkspaceChartCanvas';
import {
  CHART_LAYER_GROUPS,
  DEFAULT_CHART_LAYERS,
  INSPECT_AUTO_LAYERS,
  buildPresetLayers,
  type ChartLayerGroupId,
  type ChartLayerKey,
  type ChartLayerToggles,
} from '../components/chart/ChartLayerPanel';
import type { SignalInspectTarget } from '../components/chart/SignalInspectPopover';
import { PairSwitcherPopover } from '../components/chart/PairSwitcherPopover';
import { ManualOrderDrawer } from '../components/chart/ManualOrderDrawer';
import { EmbeddedBotBrain } from '../components/brain/EmbeddedBotBrain';
import {
  aggregateH4ToD1,
  computeNextCandleClose,
  fetchBrainOverview,
  fetchBrainTraceDetail,
  fetchForexAccountMode,
  fetchPortfolioOverview,
  fetchServerTimeOffset,
  fetchUnifiedOrders,
  fetchWorkspaceCandles,
  formatAccountMoney,
  mergeSortedCandles,
  subscribeLiveChartStream,
  type AccountCapitalsMap,
  type BrainTraceDetailResponse,
  type LiveChartTick,
  type LiveFormingCandle,
  type RuntimeEnvId,
} from '../lib/c7-api';
import {
  buildFallbackOrderEvaluation,
  buildUnavailablePairOverview,
  formatPairPrice,
  mapBrainOverviewResponse,
  mapSingleStrategyEvaluation,
} from '../lib/brain-data';
import {
  formatFillReasonVi,
  formatTpSourceVi,
  isShadowOrderRow,
  resolveActiveOverlayOrder,
  resolveBrainPositionBadge,
  type ShadowTraceSummary,
} from '../lib/brain-explain';
import { normalizeOrderStatusGroup } from '../lib/f4-data';
import { UNIFIED_PAIRS, findPair, type UnifiedPair } from '../lib/shell-config';
import type { Candle } from '../types/trading';
import type {
  ChartTimeframe,
  DiagnosticUiState,
  EvaluationTraceItem,
  GhostOrderLine,
  PairBrainOverview,
  PortfolioAccountSummary,
  StrategyEvaluation,
  StrategyId,
  UnifiedOrderRow,
} from '../types/brain';

const STRATEGY_ID_SET = new Set<string>([
  'donchian_ts_momentum',
  'ema_pullback',
  'bb_squeeze_breakout',
  'rsi2_mean_reversion',
]);

function isShadowOrder(o: UnifiedOrderRow): boolean {
  return isShadowOrderRow(o);
}

function compactGhostStratLabel(strategyRaw: string | null | undefined): string {
  const base = (strategyRaw ?? '').split(' ')[0];
  switch (base) {
    case 'ema_pullback':
      return 'EMA';
    case 'donchian_ts_momentum':
      return 'Donchian';
    case 'bb_squeeze_breakout':
      return 'BB';
    case 'rsi2_mean_reversion':
      return 'RSI-2';
    default:
      return shortStrategyName(strategyRaw);
  }
}

interface ChartWorkspacePageProps {
  symbol: string;
  haltedAll: boolean;
  apiConnected: boolean;
  activeForexEnv?: 'forex_demo' | 'forex_live';
  accountCapitals?: AccountCapitalsMap;
  focusedOrder?: UnifiedOrderRow | null;
  onClearFocusedOrder?: () => void;
  onSelectPair: (pair: UnifiedPair) => void;
  onNavigateBrainOverview: () => void;
  onNavigateOrdersForSymbol?: (symbol: string) => void;
}

interface InspectedFocusState {
  selectionKey: string;
  kind: 'order' | 'trace';
  strategyId: StrategyId;
  order: UnifiedOrderRow | null;
  traceItem: EvaluationTraceItem | null;
  traceId: string | null;
  asOfLabel: string;
  asOfTs: number | null;
  isClosed: boolean;
  isShadow: boolean;
  loading: boolean;
  resolvedEval: StrategyEvaluation | null;
}

export function ChartWorkspacePage(props: ChartWorkspacePageProps) {
  const [source, setSource] = useState<{ mode: 'demo' | 'real' | null; failed: boolean }>({ mode: null, failed: false });
  const { mode } = source;
  const forex = findPair(props.symbol).market === 'forex';
  useEffect(() => {
    if (!forex) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const next = await fetchForexAccountMode(props.symbol);
        setSource(current => updateForexMode(current, next, cancelled));
      } catch {
        setSource(current => updateForexMode(current, null, cancelled));
      } finally {
        if (!cancelled) timer = setTimeout(poll, 5000);
      }
    };
    void poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [forex, props.symbol]);
  if (forex && mode === null) return <div role="status">{source.failed ? 'Không tải được nguồn Forex, đang thử lại...' : 'Đang xác định nguồn Forex...'}</div>;
  return <ChartWorkspaceContent key={forex ? mode : 'futures'} {...props}
    activeForexEnv={forex ? (mode === 'real' ? 'forex_live' : 'forex_demo') : props.activeForexEnv}
    accountMode={forex ? mode! : undefined} />;
}

function ChartWorkspaceContent({
  symbol,
  haltedAll,
  apiConnected,
  activeForexEnv = 'forex_demo',
  accountCapitals,
  focusedOrder = null,
  onClearFocusedOrder,
  onSelectPair,
  onNavigateBrainOverview,
  onNavigateOrdersForSymbol,
  accountMode,
}: ChartWorkspacePageProps & { accountMode?: 'demo' | 'real' }) {
  const { mode: tzMode, activeTimeZone, activeOffsetLabel } = useTimezone();
  const pair = useMemo(() => findPair(symbol), [symbol]);
  const [timeframe, setTimeframe] = useState<ChartTimeframe>('H4');
  const [switcherOpen, setSwitcherOpen] = useState(false);
  const [orderDrawerOpen, setOrderDrawerOpen] = useState(false);

  const [forcedState, setForcedState] = useState<DiagnosticUiState>(() => {
    const params = new URLSearchParams(window.location.search);
    const s = params.get('state') as DiagnosticUiState | null;
    return s && ['loading', 'empty', 'error', 'unavailable', 'stale'].includes(s) ? s : 'normal';
  });

  const [candles, setCandles] = useState<Candle[]>([]);
  const [loading, setLoading] = useState(false);
  const [hasMoreCandles, setHasMoreCandles] = useState(false);
  const [loadingMoreCandles, setLoadingMoreCandles] = useState(false);
  const [olderError, setOlderError] = useState(false);
  const blockedCursorRef = useRef<number | null>(null);
  const [chartExpanded, setChartExpanded] = useState<boolean>(() => {
    try {
      return localStorage.getItem('sd_chart_expanded') === 'true';
    } catch {
      return false;
    }
  });
  const [apiError, setApiError] = useState<string | null>(null);
  const [isStale, setIsStale] = useState(false);
  const [fetchedAccount, setFetchedAccount] = useState<PortfolioAccountSummary | null>(null);

  const isFutures = pair.market === 'futures';
  const walletEnvKey: RuntimeEnvId = isFutures
    ? 'futures_paper'
    : activeForexEnv === 'forex_live'
      ? 'forex_live'
      : 'forex_demo';
  const portfolioQueryEnv = isFutures ? 'paper' : walletEnvKey === 'forex_live' ? 'live' : 'demo';

  const rawCandlesRef = useRef<Candle[]>([]);
  const nextBeforeRef = useRef<number | null>(null);
  const loadingMoreRef = useRef(false);
  const requestSeqRef = useRef(0);

  const [overlays, setOverlays] = useState<ChartOverlayToggles>({
    entryZone: true,
    slTp: true,
    structureLevel: true,
    ema50200: true,
    botSignals: true,
  });
  const [layers, setLayers] = useState<ChartLayerToggles>(DEFAULT_CHART_LAYERS);
  const [autoLayers, setAutoLayers] = useState<Set<ChartLayerKey>>(() => new Set());
  const [activePreset, setActivePreset] = useState<StrategyId | null>(null);
  const [inspectOpen, setInspectOpen] = useState(false);

  const [serverOffsetMs, setServerOffsetMs] = useState(0);
  const [countdown, setCountdown] = useState(() => computeNextCandleClose(timeframe, 0));
  const [livePairs, setLivePairs] = useState<PairBrainOverview[] | null>(null);
  const [liveTick, setLiveTick] = useState<LiveChartTick | null>(null);
  const [liveBar, setLiveBar] = useState<LiveFormingCandle | null>(null);
  const lastBucketRef = useRef<number | null>(null);
  const [pairOrders, setPairOrders] = useState<UnifiedOrderRow[]>([]);
  const [allOpenOrders, setAllOpenOrders] = useState<UnifiedOrderRow[]>([]);
  const [pairOrdersTotal, setPairOrdersTotal] = useState<number>(0);
  const [showGhostLines, setShowGhostLines] = useState<boolean>(true);
  const [inspectedFocus, setInspectedFocus] = useState<InspectedFocusState | null>(null);
  const inspectSeqRef = useRef(0);
  const pendingJumpOrderRef = useRef<UnifiedOrderRow | null>(null);
  const traceDetailCacheRef = useRef<Map<string, BrainTraceDetailResponse>>(new Map());
  const [openOrdersPopoverOpen, setOpenOrdersPopoverOpen] = useState(false);
  const openOrdersWrapRef = useRef<HTMLDivElement>(null);
  const [moreOverlaysOpen, setMoreOverlaysOpen] = useState(false);
  const moreOverlaysWrapRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!openOrdersPopoverOpen && !moreOverlaysOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (openOrdersWrapRef.current && !openOrdersWrapRef.current.contains(target)) {
        setOpenOrdersPopoverOpen(false);
      }
      if (moreOverlaysWrapRef.current && !moreOverlaysWrapRef.current.contains(target)) {
        setMoreOverlaysOpen(false);
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    return () => document.removeEventListener('mousedown', onPointerDown);
  }, [moreOverlaysOpen, openOrdersPopoverOpen]);

  const overview: PairBrainOverview = useMemo(() => {
    const found = livePairs?.find((item) => item.pair.symbol === pair.symbol);
    if (found) return found;
    return buildUnavailablePairOverview(
      pair,
      apiError ?? 'Chưa có bản ghi evaluation_trace C7 cho cặp này',
    );
  }, [pair, apiError, livePairs]);

  const [selectedStrategyId, setSelectedStrategyId] = useState<StrategyId>(
    overview.primaryStrategyId,
  );
  const prevStrategyIdRef = useRef<StrategyId>(selectedStrategyId);

  const handleSelectPreset = useCallback((strategyId: StrategyId) => {
    const next = buildPresetLayers(strategyId);
    const nextAuto = new Set<ChartLayerKey>(
      (Object.keys(next) as ChartLayerKey[]).filter((k) => next[k]),
    );
    setLayers(next);
    setAutoLayers(nextAuto);
    setActivePreset(strategyId);
    setInspectOpen(false);
  }, []);

  const handleClearPreset = useCallback(() => {
    setActivePreset(null);
  }, []);

  const handleToggleLayer = useCallback((key: ChartLayerKey) => {
    setLayers((prev) => ({ ...prev, [key]: !prev[key] }));
    setActivePreset(null);
  }, []);

  const handleToggleGroup = useCallback((groupId: ChartLayerGroupId) => {
    const group = CHART_LAYER_GROUPS.find((g) => g.id === groupId);
    if (!group) return;
    setLayers((prev) => {
      const allOn = group.layers.every((l) => prev[l.key]);
      const next = { ...prev };
      for (const l of group.layers) {
        next[l.key] = !allOn;
      }
      return next;
    });
    setActivePreset(null);
  }, []);

  const handleResetLayers = useCallback(() => {
    setLayers(DEFAULT_CHART_LAYERS);
    setAutoLayers(new Set());
    setActivePreset(null);
    setInspectOpen(false);
  }, []);

  const handleInspectSignal = useCallback(() => {
    setInspectOpen((prevOpen) => {
      if (prevOpen) return false;
      setLayers((prev) => {
        const next = { ...prev };
        for (const k of INSPECT_AUTO_LAYERS) {
          next[k] = true;
        }
        return next;
      });
      setAutoLayers((prev) => {
        const next = new Set(prev);
        for (const k of INSPECT_AUTO_LAYERS) {
          next.add(k);
        }
        return next;
      });
      return true;
    });
  }, []);

  const handleCloseInspect = useCallback(() => {
    // Keep enabled layers ON when closing popover
    setInspectOpen(false);
  }, []);

  // Auto-switch preset layers when active strategy changes
  useEffect(() => {
    if (prevStrategyIdRef.current !== selectedStrategyId) {
      prevStrategyIdRef.current = selectedStrategyId;
      handleSelectPreset(selectedStrategyId);
    }
  }, [handleSelectPreset, selectedStrategyId]);

  // Sync primary strategy & reset inspection when switching pair
  useEffect(() => {
    inspectSeqRef.current += 1;
    setInspectedFocus(null);
    setInspectOpen(false);
    setPairOrders([]);
    setPairOrdersTotal(0);
  }, [pair.symbol]);

  useEffect(() => {
    if (inspectedFocus) {
      setSelectedStrategyId(inspectedFocus.strategyId);
      return;
    }
    if (focusedOrder && focusedOrder.symbol === pair.symbol && focusedOrder.strategy) {
      const baseStrat = focusedOrder.strategy.split(' ')[0];
      if (STRATEGY_ID_SET.has(baseStrat)) {
        setSelectedStrategyId(baseStrat as StrategyId);
        return;
      }
    }
    setSelectedStrategyId(overview.primaryStrategyId);
  }, [pair.symbol, overview.primaryStrategyId, focusedOrder, inspectedFocus]);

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

  const toggleChartExpanded = useCallback(() => {
    setChartExpanded((prev) => {
      const next = !prev;
      try {
        localStorage.setItem('sd_chart_expanded', next ? 'true' : 'false');
      } catch {
        // ignore storage errors
      }
      return next;
    });
  }, []);

  const loadData = useCallback(async () => {
    const seq = ++requestSeqRef.current;
    loadingMoreRef.current = false;
    blockedCursorRef.current = null;
    setOlderError(false);
    setLoadingMoreCandles(false);
    setLoading(true);
    setApiError(null);
    try {
      const [candleRes, portfolioRes, ordersRes, openOrdersRes, brainRes] = await Promise.all([
        fetchWorkspaceCandles(pair, timeframe, 360, undefined, accountMode),
        fetchPortfolioOverview(portfolioQueryEnv).catch(() => null),
        fetchUnifiedOrders({ symbol: pair.symbol, limit: 60 }).catch(() => null),
        fetchUnifiedOrders({ status: 'open', limit: 200 }).catch(() => null),
        fetchBrainOverview().catch(() => null),
      ]);
      if (seq !== requestSeqRef.current) return;
      if (ordersRes && Array.isArray(ordersRes.items)) {
        setPairOrders(ordersRes.items);
        setPairOrdersTotal(
          typeof ordersRes.total === 'number' ? ordersRes.total : ordersRes.items.length,
        );
      }
      if (openOrdersRes && Array.isArray(openOrdersRes.items)) {
        setAllOpenOrders(openOrdersRes.items);
      }
      if (brainRes && Array.isArray(brainRes.pairs)) {
        setLivePairs(mapBrainOverviewResponse(brainRes.pairs));
      }
      rawCandlesRef.current = candleRes.rawCandles;
      nextBeforeRef.current = candleRes.nextBefore ?? candleRes.rawCandles[0]?.time ?? null;
      setHasMoreCandles(
        candleRes.rawCandles.length > 0 && (candleRes.hasMore || candleRes.backfillAvailable),
      );
      setCandles(candleRes.candles);
      setIsStale(candleRes.isStale);
      if (portfolioRes && portfolioRes.accounts.length > 0) {
        const expectedId = accountCapitals?.[walletEnvKey]?.account_id;
        const picked =
          (expectedId
            ? portfolioRes.accounts.find((a) => a.account_id === expectedId)
            : undefined) ??
          portfolioRes.accounts.find((a) => a.is_active_account !== false) ??
          portfolioRes.accounts[0];
        setFetchedAccount(picked);
      } else {
        setFetchedAccount(null);
      }
    } catch (err) {
      if (seq !== requestSeqRef.current) return;
      rawCandlesRef.current = [];
      nextBeforeRef.current = null;
      setHasMoreCandles(false);
      setCandles([]);
      setIsStale(false);
      setFetchedAccount(null);
      setApiError(err instanceof Error ? err.message : 'Không tải được dữ liệu nến C7.');
    } finally {
      if (seq === requestSeqRef.current) {
        setLoading(false);
      }
    }
  }, [accountCapitals, accountMode, pair, portfolioQueryEnv, timeframe, walletEnvKey]);

  const loadOlderCandles = useCallback(
    async (manual = false) => {
      const cursor = nextBeforeRef.current ?? rawCandlesRef.current[0]?.time ?? null;
      if (
        loadingMoreRef.current ||
        loading ||
        cursor === null ||
        !hasMoreCandles ||
        (!manual && blockedCursorRef.current === cursor)
      )
        return;
      const seq = requestSeqRef.current;
      loadingMoreRef.current = true;
      setLoadingMoreCandles(true);
      try {
        const olderRes = await fetchWorkspaceCandles(pair, timeframe, 360, cursor, accountMode);
        if (seq !== requestSeqRef.current) return;
        const prevLen = rawCandlesRef.current.length;
        const mergedRaw = mergeSortedCandles(olderRes.rawCandles, rawCandlesRef.current);
        const grew = mergedRaw.length > prevLen;
        rawCandlesRef.current = mergedRaw;
        if (grew) {
          setCandles(timeframe === 'D1' ? aggregateH4ToD1(mergedRaw) : mergedRaw);
        }
        const oldestMerged = mergedRaw[0]?.time ?? null;
        const nextCursor =
          olderRes.nextBefore !== null && olderRes.nextBefore < cursor
            ? olderRes.nextBefore
            : oldestMerged !== null && oldestMerged < cursor
              ? oldestMerged
              : cursor;
        const canContinue = olderRes.hasMore || olderRes.backfillAvailable;
        nextBeforeRef.current = canContinue ? nextCursor : null;
        setHasMoreCandles(canContinue);
        blockedCursorRef.current = canContinue && nextCursor === cursor ? cursor : null;
        setOlderError(canContinue && nextCursor === cursor);
      } catch {
        if (seq !== requestSeqRef.current) return;
        blockedCursorRef.current = cursor;
        setOlderError(true);
      } finally {
        if (seq === requestSeqRef.current) {
          loadingMoreRef.current = false;
          setLoadingMoreCandles(false);
        }
      }
    },
    [accountMode, hasMoreCandles, loading, pair, timeframe],
  );

  useEffect(() => {
    loadData();
  }, [loadData]);

  // Silent background refresh when crossing closed-candle boundaries (updates closed bar + Bot Brain trace)
  const refreshClosedState = useCallback(async () => {
    const seq = requestSeqRef.current;
    try {
      const [candleRes, portfolioRes, ordersRes, openOrdersRes, brainRes] = await Promise.all([
        fetchWorkspaceCandles(pair, timeframe, 360, undefined, accountMode),
        fetchPortfolioOverview(portfolioQueryEnv).catch(() => null),
        fetchUnifiedOrders({ symbol: pair.symbol, limit: 60 }).catch(() => null),
        fetchUnifiedOrders({ status: 'open', limit: 200 }).catch(() => null),
        fetchBrainOverview().catch(() => null),
      ]);
      if (seq !== requestSeqRef.current) return;
      if (ordersRes && Array.isArray(ordersRes.items)) {
        setPairOrders(ordersRes.items);
        setPairOrdersTotal(
          typeof ordersRes.total === 'number' ? ordersRes.total : ordersRes.items.length,
        );
      }
      if (openOrdersRes && Array.isArray(openOrdersRes.items)) {
        setAllOpenOrders(openOrdersRes.items);
      }
      if (brainRes && Array.isArray(brainRes.pairs)) {
        setLivePairs(mapBrainOverviewResponse(brainRes.pairs));
      }
      const mergedRaw = mergeSortedCandles(rawCandlesRef.current, candleRes.rawCandles);
      rawCandlesRef.current = mergedRaw;
      setCandles(timeframe === 'D1' ? aggregateH4ToD1(mergedRaw) : mergedRaw);
      setIsStale(candleRes.isStale);
      if (portfolioRes && portfolioRes.accounts.length > 0) {
        const expectedId = accountCapitals?.[walletEnvKey]?.account_id;
        const picked =
          (expectedId
            ? portfolioRes.accounts.find((a) => a.account_id === expectedId)
            : undefined) ??
          portfolioRes.accounts.find((a) => a.is_active_account !== false) ??
          portfolioRes.accounts[0];
        setFetchedAccount(picked);
      }
    } catch {
      // keep active live chart intact if silent refresh fails transiently
    }
  }, [accountCapitals, accountMode, pair, portfolioQueryEnv, timeframe, walletEnvKey]);

  // Subscribe to real-time quote / forming-candle SSE stream
  useEffect(() => {
    setLiveTick(null);
    setLiveBar(null);
    if (forcedState !== 'normal' || apiError) return;
    return subscribeLiveChartStream(pair, timeframe, setLiveTick, accountMode);
  }, [pair, timeframe, forcedState, apiError, accountMode]);

  // Trigger silent candle & evaluation refresh shortly after a new closed bar lands
  useEffect(() => {
    const stepSec =
      timeframe === 'D1' ? 86400 : timeframe === 'H4' ? 14400 : timeframe === 'H1' ? 3600 : 900;
    const currentBucket = Math.floor((Date.now() + serverOffsetMs) / 1000 / stepSec);
    if (lastBucketRef.current === null) {
      lastBucketRef.current = currentBucket;
      return;
    }
    if (currentBucket !== lastBucketRef.current) {
      lastBucketRef.current = currentBucket;
      const t1 = window.setTimeout(() => void refreshClosedState(), 4000);
      const t2 = window.setTimeout(() => void refreshClosedState(), 20000);
      return () => {
        window.clearTimeout(t1);
        window.clearTimeout(t2);
      };
    }
  }, [countdown.remainingSeconds, serverOffsetMs, timeframe, refreshClosedState]);

  const allSwitcherPairs = useMemo(() => {
    return livePairs ?? UNIFIED_PAIRS.map((p) => buildUnavailablePairOverview(p));
  }, [livePairs]);

  const { activeOrders: pairActiveOrders, closedOrders: pairClosedOrders } = useMemo(
    () => classifyPairOrders(pairOrders),
    [pairOrders],
  );

  const inspectOrder = useCallback(
    async (order: UnifiedOrderRow, clearParentPin = false) => {
      if (clearParentPin) {
        onClearFocusedOrder?.();
      }
      const baseStrat = (order.strategy ?? '').split(' ')[0];
      const resolvedSid: StrategyId = STRATEGY_ID_SET.has(baseStrat)
        ? (baseStrat as StrategyId)
        : overview.primaryStrategyId;
      const isClosed =
        order.closed_at !== null || normalizeOrderStatusGroup(order.status, order) === 'closed';
      const fallbackEval = buildFallbackOrderEvaluation(
        pair,
        order,
        overview.evaluations[resolvedSid],
      );
      const isShadow = isShadowOrder(order);
      const timeTxt = formatShortUtcTime(order.opened_at, tzMode, activeTimeZone);
      const envTag = isShadow ? 'Shadow' : (order.environment ?? 'ORDER').toUpperCase();
      const label = isShadow
        ? isClosed
          ? `kèo đối chứng đã đóng (Shadow) · ${timeTxt}`
          : `kèo đối chứng (Shadow · không vào lệnh thật) · ${timeTxt}`
        : `${isClosed ? 'Lệnh đã đóng' : envTag} #${order.ticket ?? order.id.slice(0, 6)} (${timeTxt})`;

      const cacheKey = order.trace_id ? `tid:${order.trace_id}` : `oid:${order.id}`;
      const cached = traceDetailCacheRef.current.get(cacheKey);
      if (cached) {
        const mapped =
          cached.found && cached.evaluation
            ? mapSingleStrategyEvaluation(
                pair,
                cached.strategy_id ?? resolvedSid,
                cached.evaluation,
              )
            : fallbackEval;
        setSelectedStrategyId(cached.strategy_id ?? resolvedSid);
        setInspectedFocus({
          selectionKey: order.id,
          kind: 'order',
          strategyId: cached.strategy_id ?? resolvedSid,
          order,
          traceItem: null,
          traceId: cached.trace_id ?? order.trace_id ?? null,
          asOfLabel: label,
          asOfTs: cached.as_of_ts ?? order.opened_at,
          isClosed,
          isShadow,
          loading: false,
          resolvedEval: mapped,
        });
        return;
      }

      const seq = ++inspectSeqRef.current;
      setSelectedStrategyId(resolvedSid);
      setInspectedFocus({
        selectionKey: order.id,
        kind: 'order',
        strategyId: resolvedSid,
        order,
        traceItem: null,
        traceId: order.trace_id ?? null,
        asOfLabel: label,
        asOfTs: order.opened_at,
        isClosed,
        isShadow,
        loading: true,
        resolvedEval: fallbackEval,
      });

      try {
        const res = await fetchBrainTraceDetail({
          traceId: order.trace_id ?? undefined,
          orderId: order.id,
          symbol: pair.symbol,
          strategy: STRATEGY_ID_SET.has(baseStrat) ? baseStrat : undefined,
          asOf: order.opened_at,
        });
        traceDetailCacheRef.current.set(cacheKey, res);
        if (res.trace_id) {
          traceDetailCacheRef.current.set(`tid:${res.trace_id}`, res);
        }
        if (seq !== inspectSeqRef.current) return;
        const nextSid = res.strategy_id ?? resolvedSid;
        const mapped =
          res.found && res.evaluation
            ? mapSingleStrategyEvaluation(pair, nextSid, res.evaluation)
            : fallbackEval;
        setSelectedStrategyId(nextSid);
        setInspectedFocus({
          selectionKey: order.id,
          kind: 'order',
          strategyId: nextSid,
          order,
          traceItem: null,
          traceId: res.trace_id ?? order.trace_id ?? null,
          asOfLabel: label,
          asOfTs: res.as_of_ts ?? order.opened_at,
          isClosed,
          isShadow,
          loading: false,
          resolvedEval: mapped,
        });
      } catch {
        if (seq !== inspectSeqRef.current) return;
        setInspectedFocus((prev) =>
          prev && prev.selectionKey === order.id ? { ...prev, loading: false } : prev,
        );
      }
    },
    [
      activeTimeZone,
      onClearFocusedOrder,
      overview.evaluations,
      overview.primaryStrategyId,
      pair,
      tzMode,
    ],
  );

  const inspectTrace = useCallback(
    async (tr: EvaluationTraceItem) => {
      onClearFocusedOrder?.();
      // If this trace maps directly to a tracked order on the pair, select that order so chips highlight 1:1
      const matchingOrder = pairOrders.find(
        (o) =>
          o.trace_id &&
          ((tr.trace_id && o.trace_id === tr.trace_id) ||
            o.trace_id === tr.evaluation_id ||
            o.trace_id.startsWith(tr.evaluation_id)),
      );
      if (matchingOrder) {
        void inspectOrder(matchingOrder, false);
        return;
      }

      const traceKey = tr.trace_id ?? tr.evaluation_id;
      const selKey = `trace:${traceKey}`;
      const resolvedSid: StrategyId = STRATEGY_ID_SET.has(tr.strategy)
        ? tr.strategy
        : selectedStrategyId;
      const timeTxt = formatTimeOnly(tr.as_of_ts ?? tr.as_of, tzMode, {
        timeZone: activeTimeZone,
        includeTz: true,
        fallback: tr.as_of.replace(/^\d{4}-\d{2}-\d{2}\s*/, ''),
      });
      const label = `Trace #${tr.evaluation_id.slice(0, 8)} (${timeTxt})`;
      const cacheKey = `tid:${traceKey}`;
      const cached = traceDetailCacheRef.current.get(cacheKey);
      if (cached && cached.found && cached.evaluation) {
        const mapped = mapSingleStrategyEvaluation(
          pair,
          cached.strategy_id ?? resolvedSid,
          cached.evaluation,
        );
        setSelectedStrategyId(cached.strategy_id ?? resolvedSid);
        setInspectedFocus({
          selectionKey: selKey,
          kind: 'trace',
          strategyId: cached.strategy_id ?? resolvedSid,
          order: null,
          traceItem: tr,
          traceId: cached.trace_id ?? traceKey,
          asOfLabel: label,
          asOfTs: cached.as_of_ts ?? tr.as_of_ts ?? null,
          isClosed: false,
          isShadow: false,
          loading: false,
          resolvedEval: mapped,
        });
        return;
      }

      const seq = ++inspectSeqRef.current;
      setSelectedStrategyId(resolvedSid);
      setInspectedFocus({
        selectionKey: selKey,
        kind: 'trace',
        strategyId: resolvedSid,
        order: null,
        traceItem: tr,
        traceId: traceKey,
        asOfLabel: label,
        asOfTs: tr.as_of_ts ?? null,
        isClosed: false,
        isShadow: false,
        loading: true,
        resolvedEval: overview.evaluations[resolvedSid],
      });

      try {
        const res = await fetchBrainTraceDetail({
          traceId: traceKey,
          symbol: pair.symbol,
          strategy: resolvedSid,
          asOf: tr.as_of_ts ?? null,
        });
        traceDetailCacheRef.current.set(cacheKey, res);
        if (seq !== inspectSeqRef.current) return;
        const nextSid = res.strategy_id ?? resolvedSid;
        const mapped =
          res.found && res.evaluation
            ? mapSingleStrategyEvaluation(pair, nextSid, res.evaluation)
            : overview.evaluations[nextSid];
        setSelectedStrategyId(nextSid);
        setInspectedFocus({
          selectionKey: selKey,
          kind: 'trace',
          strategyId: nextSid,
          order: null,
          traceItem: tr,
          traceId: res.trace_id ?? traceKey,
          asOfLabel: label,
          asOfTs: res.as_of_ts ?? tr.as_of_ts ?? null,
          isClosed: false,
          isShadow: false,
          loading: false,
          resolvedEval: mapped,
        });
      } catch {
        if (seq !== inspectSeqRef.current) return;
        setInspectedFocus((prev) =>
          prev && prev.selectionKey === selKey ? { ...prev, loading: false } : prev,
        );
      }
    },
    [
      activeTimeZone,
      inspectOrder,
      onClearFocusedOrder,
      overview.evaluations,
      pair,
      pairOrders,
      selectedStrategyId,
      tzMode,
    ],
  );

  const resetInspection = useCallback(() => {
    inspectSeqRef.current += 1;
    setInspectedFocus(null);
    onClearFocusedOrder?.();
  }, [onClearFocusedOrder]);

  // Automatically inspect focusedOrder when jumping from Sổ lệnh & Lịch sử or PairSwitcherPopover
  useEffect(() => {
    if (pendingJumpOrderRef.current && pendingJumpOrderRef.current.symbol === pair.symbol) {
      const target = pendingJumpOrderRef.current;
      pendingJumpOrderRef.current = null;
      void inspectOrder(target, false);
      return;
    }
    if (focusedOrder && focusedOrder.symbol === pair.symbol) {
      void inspectOrder(focusedOrder, false);
    }
    // Intentionally triggers only when focusedOrder identity or active pair changes
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusedOrder, pair.symbol]);

  const activeEvaluation = inspectedFocus?.resolvedEval ?? overview.evaluations[selectedStrategyId];

  const activeSelectionKey = inspectedFocus?.selectionKey ?? null;

  const pinnedExternalChip = useMemo<PinnedExternalChip | null>(() => {
    if (!inspectedFocus) return null;
    if (inspectedFocus.kind === 'order' && inspectedFocus.order) {
      const o = inspectedFocus.order;
      const inActiveStrip = pairActiveOrders.some((a) => a.id === o.id);
      if (inActiveStrip) return null; // Active orders appear directly in Row 1 or overflow
      const { value } = resolveOrderLiveR(o);
      const rTxt = value !== null ? ` (${value > 0 ? '+' : ''}${value.toFixed(2)}R)` : '';
      const isClosed = pairClosedOrders.some((c) => c.id === o.id) || inspectedFocus.isClosed;
      if (isShadowOrder(o)) {
        const sideTxt = o.side ? ` ${o.side.toUpperCase()}` : '';
        return {
          key: o.id,
          label: `${isClosed ? 'Đối chứng đã đóng' : 'Shadow'} · ${shortStrategyName(o.strategy)}${sideTxt}${rTxt}`,
          tone: 'info',
          isShadow: true,
        };
      }
      const prefix = isClosed ? 'Đã đóng' : (o.environment ?? 'ORDER').toUpperCase();
      return {
        key: o.id,
        label: `${prefix} #${o.ticket ?? o.id.slice(0, 6)} · ${shortStrategyName(o.strategy)}${rTxt}`,
        tone: value === null ? 'info' : value >= 0 ? 'ok' : 'err',
      };
    }
    if (inspectedFocus.kind === 'trace' && inspectedFocus.traceItem) {
      const tr = inspectedFocus.traceItem;
      const timeTxt = formatTimeOnly(tr.as_of_ts ?? tr.as_of, tzMode, {
        timeZone: activeTimeZone,
        includeTz: true,
        fallback: tr.as_of.replace(/^\d{4}-\d{2}-\d{2}\s*/, ''),
      });
      return {
        key: inspectedFocus.selectionKey,
        label: `Trace #${tr.evaluation_id.slice(0, 8)} (${timeTxt})`,
        tone: 'warn',
      };
    }
    return {
      key: inspectedFocus.selectionKey,
      label: inspectedFocus.asOfLabel,
      tone: 'warn',
    };
  }, [activeTimeZone, inspectedFocus, pairActiveOrders, pairClosedOrders, tzMode]);

  const activeTraceHighlight = useMemo(() => {
    if (inspectedFocus?.traceId) return inspectedFocus.traceId;
    return (
      activeEvaluation.traces?.[0]?.trace_id ?? activeEvaluation.traces?.[0]?.evaluation_id ?? null
    );
  }, [activeEvaluation.traces, inspectedFocus?.traceId]);

  const ghostLines = useMemo<GhostOrderLine[]>(() => {
    if (!showGhostLines) return [];
    const candidates = pairActiveOrders.filter(
      (o) =>
        !isOrderCurrentlyDisplayed(o, activeSelectionKey, activeTraceHighlight) &&
        typeof o.entry === 'number' &&
        Number.isFinite(o.entry),
    );
    // Prioritize Shadow counterfactual orders matching the selected strategy
    candidates.sort((a, b) => {
      const aScore =
        (isShadowOrder(a) ? 2 : 0) +
        ((a.strategy ?? '').split(' ')[0] === selectedStrategyId ? 1 : 0);
      const bScore =
        (isShadowOrder(b) ? 2 : 0) +
        ((b.strategy ?? '').split(' ')[0] === selectedStrategyId ? 1 : 0);
      return bScore - aScore;
    });
    return candidates.slice(0, 4).map((o) => {
      const shadow = isShadowOrder(o);
      const timeTxt = formatShortUtcTime(o.opened_at, tzMode, activeTimeZone);
      const sideTxt = o.side ? ` ${o.side.toUpperCase()}` : '';
      const rVal = resolveOrderLiveR(o);
      const rText =
        rVal.value !== null
          ? `${rVal.isFloating ? 'Tạm ' : ''}${rVal.value > 0 ? '+' : ''}${rVal.value.toFixed(2)}R`
          : null;
      if (shadow) {
        return {
          id: o.id,
          price: o.entry as number,
          side: o.side === 'long' || o.side === 'short' ? o.side : null,
          environment: 'shadow',
          label: `Shadow · ${compactGhostStratLabel(o.strategy)}${sideTxt}${rText ? ` (${rText})` : ''}`,
          markerLabel: `Shadow · ${timeTxt}`,
          rText,
          openedAt: o.opened_at,
        };
      }
      const shortTag = `${(o.environment ?? '').toUpperCase()} #${o.ticket ?? ''}`.trim();
      return {
        id: o.id,
        price: o.entry as number,
        side: o.side === 'long' || o.side === 'short' ? o.side : null,
        environment: o.environment ?? 'order',
        label: `${shortTag} · ${timeTxt}${rText ? ` (${rText})` : ''}`,
        markerLabel: `#${(o.ticket ?? o.id).slice(0, 4)} · ${timeTxt}`,
        rText,
        openedAt: o.opened_at,
      };
    });
  }, [
    activeSelectionKey,
    activeTimeZone,
    activeTraceHighlight,
    pairActiveOrders,
    selectedStrategyId,
    showGhostLines,
    tzMode,
  ]);

  const activeTick = liveTick && liveTick.symbol === pair.symbol ? liveTick : null;
  const activeOhlc = liveBar ?? (candles.length > 0 ? candles[candles.length - 1] : null);
  const prevOhlc = candles.length > 1 ? candles[candles.length - 2] : null;
  const displayPrice = activeTick?.price ?? activeOhlc?.close ?? overview.price;
  const liveSpread = activeTick?.spread ?? overview.spread;
  const liveFunding = activeTick?.fundingRate ?? overview.fundingRate;
  const changePct =
    activeOhlc && prevOhlc && prevOhlc.close > 0
      ? ((activeOhlc.close - prevOhlc.close) / prevOhlc.close) * 100
      : overview.change24hPct;

  const effectiveUiState: DiagnosticUiState = useMemo(() => {
    if (forcedState !== 'normal') return forcedState;
    if (loading) return 'loading';
    if (apiError) return 'error';
    if (candles.length === 0) return 'empty';
    if (isStale) return 'stale';
    return 'normal';
  }, [forcedState, loading, apiError, candles.length, isStale]);
  const shellCap = accountCapitals?.[walletEnvKey];
  const expectedApiEnv = isFutures ? 'paper' : walletEnvKey === 'forex_live' ? 'live' : 'demo';
  const matchedFetchedAccount =
    fetchedAccount && fetchedAccount.environment === expectedApiEnv ? fetchedAccount : null;
  const activeCurrency =
    matchedFetchedAccount?.currency ?? shellCap?.currency ?? (isFutures ? 'USDT' : 'USD');
  const activeEquity =
    matchedFetchedAccount?.equity ??
    matchedFetchedAccount?.balance ??
    shellCap?.equity ??
    shellCap?.balance ??
    null;
  const activeBalance = matchedFetchedAccount?.balance ?? shellCap?.balance ?? null;
  const activeAccountId = matchedFetchedAccount?.account_id ?? shellCap?.account_id ?? null;
  const activeRiskPct =
    matchedFetchedAccount?.risk_per_trade_pct ??
    shellCap?.risk_per_trade_pct ??
    (overview.orderRiskPct > 0 ? overview.orderRiskPct : 0.5);
  const activeRiskBudget =
    typeof activeEquity === 'number' && Number.isFinite(activeEquity) && activeEquity > 0
      ? (activeEquity * activeRiskPct) / 100
      : null;
  const walletTag = isFutures
    ? 'PAPER'
    : walletEnvKey === 'forex_live'
      ? `LIVE${activeAccountId ? ` #${activeAccountId}` : ''}`
      : `DEMO${activeAccountId ? ` #${activeAccountId}` : ''}`;

  const activeUnrealizedPnl =
    typeof matchedFetchedAccount?.unrealized_pnl === 'number' &&
    Number.isFinite(matchedFetchedAccount.unrealized_pnl)
      ? matchedFetchedAccount.unrealized_pnl
      : typeof shellCap?.unrealized_pnl === 'number' && Number.isFinite(shellCap.unrealized_pnl)
        ? shellCap.unrealized_pnl
        : null;
  const activeUsedMargin = shellCap?.used_margin ?? null;
  const activeFreeMargin = shellCap?.free_margin ?? null;
  const activeOpenCount = shellCap?.open_positions ?? null;
  const contextOpenOrders = useMemo(
    () =>
      allOpenOrders.filter(
        (order) =>
          order.environment === expectedApiEnv &&
          !order.is_shadow_tracking &&
          (!order.market || order.market === pair.market),
      ),
    [allOpenOrders, expectedApiEnv, pair.market],
  );
  const chipOpenCount = activeOpenCount ?? contextOpenOrders.length;
  const activeUnrealizedPct =
    activeUnrealizedPnl !== null && typeof activeBalance === 'number' && activeBalance > 0
      ? (activeUnrealizedPnl / activeBalance) * 100
      : null;

  const pairPnlSummary = useMemo(() => {
    const metrics = pairActiveOrders.map((o) => computeLiveOrderMetrics(o, pair, activeTick, accountMode));
    const realOrders = metrics.filter((m) => !m.isShadow && matchesChartSource(pair.market, m.env, accountMode));
    const shadowOrders = metrics.filter((m) => m.isShadow);

    const realMoneyValues = realOrders
      .map((m) => m.pnlMoney)
      .filter((v): v is number => v !== null && Number.isFinite(v));
    const realPnlMoney =
      realMoneyValues.length > 0 ? realMoneyValues.reduce((acc, v) => acc + v, 0) : null;

    const realRValues = realOrders
      .map((m) => m.pnlR)
      .filter((v): v is number => v !== null && Number.isFinite(v));
    const realPnlR = realRValues.length > 0 ? realRValues.reduce((acc, v) => acc + v, 0) : null;

    const shadowRValues = shadowOrders
      .map((m) => m.pnlR)
      .filter((v): v is number => v !== null && Number.isFinite(v));
    const shadowPnlR =
      shadowRValues.length > 0 ? shadowRValues.reduce((acc, v) => acc + v, 0) : null;

    return {
      realCount: realOrders.length,
      shadowCount: shadowOrders.length,
      realPnlMoney,
      realPnlR,
      shadowPnlR,
      primaryOrder: realOrders[0]?.order ?? shadowOrders[0]?.order ?? null,
    };
  }, [accountMode, activeTick, pair, pairActiveOrders]);

  const shadowByTraceId = useMemo<Record<string, ShadowTraceSummary>>(() => {
    const map: Record<string, ShadowTraceSummary> = {};
    for (const o of pairOrders) {
      if (!isShadowOrder(o) || !o.trace_id) continue;
      const isClosed = o.closed_at !== null || normalizeOrderStatusGroup(o.status, o) === 'closed';
      const { value: rValue, isFloating } = resolveOrderLiveR(o);
      const summary: ShadowTraceSummary = {
        orderId: o.id,
        traceId: o.trace_id,
        side: o.side === 'long' || o.side === 'short' ? o.side : null,
        entry: typeof o.entry === 'number' && Number.isFinite(o.entry) ? o.entry : null,
        stop: typeof o.stop === 'number' && Number.isFinite(o.stop) ? o.stop : null,
        target: typeof o.target === 'number' && Number.isFinite(o.target) ? o.target : null,
        rValue,
        isFloating,
        isClosed,
        openedAt: o.opened_at,
      };
      const fullKey = o.trace_id;
      const prefixKey = o.trace_id.slice(0, 12);
      if (!map[fullKey] || (map[fullKey].isClosed && !isClosed)) {
        map[fullKey] = summary;
      }
      if (!map[prefixKey] || (map[prefixKey].isClosed && !isClosed)) {
        map[prefixKey] = summary;
      }
    }
    return map;
  }, [pairOrders]);

  const inspectedShadowSummary = useMemo<ShadowTraceSummary | null>(() => {
    if (!inspectedFocus?.isShadow || !inspectedFocus.order) return null;
    const o = inspectedFocus.order;
    const { value: rValue, isFloating } = resolveOrderLiveR(o);
    return {
      orderId: o.id,
      traceId: o.trace_id ?? '',
      side: o.side === 'long' || o.side === 'short' ? o.side : null,
      entry: typeof o.entry === 'number' && Number.isFinite(o.entry) ? o.entry : null,
      stop: typeof o.stop === 'number' && Number.isFinite(o.stop) ? o.stop : null,
      target: typeof o.target === 'number' && Number.isFinite(o.target) ? o.target : null,
      rValue,
      isFloating,
      isClosed: inspectedFocus.isClosed,
      openedAt: o.opened_at,
    };
  }, [inspectedFocus]);

  const handleSelectStrategy = useCallback(
    (sid: StrategyId) => {
      if (inspectedFocus) {
        inspectSeqRef.current += 1;
        setInspectedFocus(null);
        onClearFocusedOrder?.();
      }
      setSelectedStrategyId(sid);
    },
    [inspectedFocus, onClearFocusedOrder],
  );

  const handleSelectTrace = useCallback(
    (tr: EvaluationTraceItem) => {
      void inspectTrace(tr);
    },
    [inspectTrace],
  );

  const activePositionOverlay = useMemo<ChartPositionOverlay | null>(() => {
    const inspectedOrder =
      inspectedFocus?.kind === 'order' && inspectedFocus.order ? inspectedFocus.order : null;
    const isInspectedClosed = Boolean(
      inspectedFocus?.isClosed ||
      (inspectedOrder &&
        (inspectedOrder.closed_at !== null ||
          normalizeOrderStatusGroup(inspectedOrder.status, inspectedOrder) === 'closed')),
    );
    if (inspectedOrder && isInspectedClosed) return null;

    // Rule 2: At latest candle (!inspectedFocus), ONLY show a real position belonging to selectedStrategyId.
    // Never render a Shadow counterfactual as the primary position overlay or fall back to another strategy.
    const matchedOpen = resolveActiveOverlayOrder({
      inspectedOrder,
      hasInspectedFocus: Boolean(inspectedFocus),
      pairActiveOrders,
      selectedStrategyId,
    });

    if (!matchedOpen) return null;

    const entry = matchedOpen.entry ?? activeEvaluation.entry;
    const stop = matchedOpen.stop ?? activeEvaluation.stop;
    const target = matchedOpen.target ?? activeEvaluation.target;
    const side =
      matchedOpen.side === 'long' || matchedOpen.side === 'short'
        ? matchedOpen.side
        : activeEvaluation.side;
    if (
      typeof entry !== 'number' ||
      !Number.isFinite(entry) ||
      typeof stop !== 'number' ||
      !Number.isFinite(stop) ||
      !side
    ) {
      return null;
    }

    const rawEnv = (matchedOpen.environment ?? 'paper').toLowerCase();
    const isShadow = rawEnv === 'shadow' || Boolean(matchedOpen.is_shadow_tracking);
    const env: ChartPositionOverlay['env'] = isShadow
      ? 'shadow'
      : rawEnv === 'live' || rawEnv === 'demo'
        ? rawEnv
        : 'paper';
    const isLive = env === 'live';
    const currency: 'USDT' | 'USD' = pair.market === 'futures' ? 'USDT' : 'USD';

    let sizeLabel: string | null = null;
    if (!isShadow && typeof matchedOpen.size === 'number' && Number.isFinite(matchedOpen.size)) {
      sizeLabel =
        pair.market === 'futures'
          ? `${Number(matchedOpen.size.toFixed(3))} ${pair.symbol.split('_')[0]}`
          : `${matchedOpen.size.toFixed(2)} lot`;
    }

    const riskAmount =
      !isShadow &&
      typeof matchedOpen.risk_amount === 'number' &&
      Number.isFinite(matchedOpen.risk_amount)
        ? matchedOpen.risk_amount
        : !isShadow && activeRiskBudget !== null
          ? activeRiskBudget
          : null;

    return {
      env,
      side,
      sizeLabel,
      entry,
      stop,
      target: typeof target === 'number' && Number.isFinite(target) ? target : null,
      currentPrice:
        typeof matchedOpen.current_price === 'number' && Number.isFinite(matchedOpen.current_price)
          ? matchedOpen.current_price
          : null,
      riskAmount,
      usdPerPriceUnit:
        typeof matchedOpen.usd_per_price_unit === 'number' &&
        Number.isFinite(matchedOpen.usd_per_price_unit) &&
        matchedOpen.usd_per_price_unit > 0
          ? matchedOpen.usd_per_price_unit
          : pair.market === 'futures' &&
              typeof matchedOpen.size === 'number' &&
              Number.isFinite(matchedOpen.size) &&
              matchedOpen.size > 0
            ? matchedOpen.size
            : null,
      currency,
      isShadow,
      isLive,
    };
  }, [
    activeEvaluation.entry,
    activeEvaluation.side,
    activeEvaluation.stop,
    activeEvaluation.target,
    activeRiskBudget,
    inspectedFocus,
    pair.market,
    pair.symbol,
    pairActiveOrders,
    selectedStrategyId,
  ]);

  const pairPnlText =
    pairPnlSummary.realCount > 0
      ? [
          pairPnlSummary.realPnlMoney !== null
            ? formatAccountMoney(pairPnlSummary.realPnlMoney, activeCurrency, { signed: true })
            : null,
          pairPnlSummary.realPnlR !== null ? `(${fmtR(pairPnlSummary.realPnlR)})` : null,
        ]
          .filter(Boolean)
          .join(' ') || `${pairPnlSummary.realCount} lệnh mở`
      : pairPnlSummary.shadowCount > 0
        ? `Shadow ${pairPnlSummary.shadowPnlR !== null ? fmtR(pairPnlSummary.shadowPnlR) : `${pairPnlSummary.shadowCount} lệnh`}`
        : null;

  const pairPnlIsPositive =
    pairPnlSummary.realCount > 0
      ? pairPnlSummary.realPnlMoney !== null
        ? pairPnlSummary.realPnlMoney >= 0
        : pairPnlSummary.realPnlR !== null
          ? pairPnlSummary.realPnlR >= 0
          : true
      : pairPnlSummary.shadowPnlR !== null
        ? pairPnlSummary.shadowPnlR >= 0
        : true;

  return (
    <div className="flex flex-col gap-3">
      {/* Top Workspace Control Bar — Row 1: Pair & Timeframe Actions (always compact single line on desktop) */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setSwitcherOpen(true)}
            aria-label="Mở bộ chọn 21 cặp"
            className="inline-flex min-h-[38px] flex-wrap items-center gap-2 rounded-lg border border-border-base bg-surface-1 px-3 py-1.5 text-left transition-colors hover:border-border-active hover:bg-surface-2"
          >
            <span className="font-display text-sm font-bold text-text-primary">{pair.display}</span>
            <span className="font-mono text-xs font-semibold text-text-primary tabular-nums">
              {formatPairPrice(displayPrice, pair.decimals)}
            </span>
            <EnvironmentBadge
              env={!isFutures ? (accountMode === 'real' ? 'live' : 'demo') : pair.env}
              label={!isFutures ? (accountMode === 'real' ? 'LIVE' : 'DEMO') : overview.pair.envLabel}
            />
            {resolveBrainPositionBadge(
              activeEvaluation,
              inspectedFocus?.isClosed,
              inspectedFocus?.isShadow,
            ) ? (
              <span className="rounded border border-info-border bg-info-bg px-1.5 py-0.5 font-mono text-[11px] text-[var(--info-text)]">
                {
                  resolveBrainPositionBadge(
                    activeEvaluation,
                    inspectedFocus?.isClosed,
                    inspectedFocus?.isShadow,
                  )?.label
                }
              </span>
            ) : (
              <EvalStateBadge state={activeEvaluation.state} />
            )}
            <span className="hidden rounded border border-border-base bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-text-muted sm:inline">
              ⌘K
            </span>
            <ChevronDown size={14} className="text-text-muted" aria-hidden="true" />
          </button>

          {pairPnlText && (
            <button
              type="button"
              onClick={() => {
                if (pairPnlSummary.primaryOrder) {
                  void inspectOrder(pairPnlSummary.primaryOrder, true);
                }
              }}
              title={`Tổng PnL tạm tính của riêng ${pair.display} (${pairPnlSummary.realCount} lệnh thật, ${pairPnlSummary.shadowCount} shadow) — khác với PnL toàn ví ở dải Vốn bên dưới`}
              className={`inline-flex min-h-[38px] items-center gap-1.5 rounded-lg border px-2.5 py-1 font-mono text-xs tabular-nums transition-colors ${
                pairPnlSummary.realCount === 0
                  ? 'border-dashed border-border-base bg-surface-1 text-text-secondary hover:border-border-active hover:bg-surface-2'
                  : pairPnlIsPositive
                    ? 'border-bull-border bg-bull-bg/60 text-bull hover:bg-bull-bg'
                    : 'border-bear-border bg-bear-bg/60 text-[var(--bear-text)] hover:bg-bear-bg'
              }`}
            >
              <span className="font-sans text-xs font-semibold text-text-secondary">
                Lệnh {pair.display}:
              </span>
              <strong className="font-bold">{pairPnlText}</strong>
            </button>
          )}
        </div>

        <div className="flex min-w-0 flex-wrap items-center gap-2 sm:shrink-0">
          {/* M15 / H1 / H4 / D1 Timeframe Switcher */}
          <div
            role="group"
            aria-label="Chọn khung thời gian M15, H1, H4 hoặc D1"
            className="inline-flex rounded-lg border border-border-base bg-surface-1 p-0.5"
          >
            {(['M15', 'H1', 'H4', 'D1'] as ChartTimeframe[]).map((tf) => {
              const active = timeframe === tf;
              return (
                <button
                  key={tf}
                  type="button"
                  onClick={() => setTimeframe(tf)}
                  className={`min-h-[44px] rounded-md px-2 font-mono text-xs font-bold transition-colors sm:min-h-[32px] sm:px-2.5 ${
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
            onClick={toggleChartExpanded}
            aria-pressed={chartExpanded}
            title={chartExpanded ? 'Thu chiều cao biểu đồ về chuẩn' : 'Mở rộng chiều cao biểu đồ'}
            className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center gap-1.5 rounded-lg border border-border-base bg-surface-1 px-2.5 text-xs font-semibold text-text-secondary transition-colors hover:border-border-active hover:bg-surface-2 hover:text-text-primary sm:min-h-[36px]"
          >
            {chartExpanded ? (
              <Minimize2 size={14} aria-hidden="true" />
            ) : (
              <Maximize2 size={14} aria-hidden="true" />
            )}
            <span className="hidden sm:inline">{chartExpanded ? 'Thu chuẩn' : 'Mở rộng'}</span>
          </button>

          <button
            type="button"
            onClick={() => setOrderDrawerOpen(true)}
            className="inline-flex min-h-[44px] items-center gap-1.5 rounded-lg border border-border-base bg-surface-2 px-3 text-xs font-semibold text-text-primary transition-colors hover:border-border-active hover:bg-surface-3 sm:min-h-[36px]"
          >
            <Plus size={14} aria-hidden="true" />
            <span>
              Đặt lệnh<span className="hidden sm:inline"> (Thủ công)</span>
            </span>
          </button>
        </div>
      </div>

      {/* Top Workspace Bar — Row 2: Dedicated Full-Width Capital Strip & Compact Open Orders Chip */}
      <div
        title={`Ví áp dụng: ${walletTag} · Equity ${formatAccountMoney(activeEquity, activeCurrency, { fallback: 'Chưa đồng bộ' })}`}
        className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5 rounded-lg border border-border-base bg-surface-1 px-3 py-1.5 font-mono text-xs tabular-nums xl:flex-nowrap"
      >
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 xl:flex-nowrap">
          <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
            <span className="font-sans text-xs font-semibold text-text-muted">
              Vốn {walletTag}:
            </span>
            <strong className="font-semibold text-text-primary">
              {formatAccountMoney(activeEquity, activeCurrency, { fallback: 'Chưa đồng bộ' })}
            </strong>
          </span>

          {activeUnrealizedPnl !== null && (
            <>
              <span className="text-text-muted">·</span>
              <span className="shrink-0 whitespace-nowrap text-xs text-text-secondary">
                PnL toàn ví{' '}
                <strong
                  className={`font-semibold ${
                    activeUnrealizedPnl > 0
                      ? 'text-bull'
                      : activeUnrealizedPnl < 0
                        ? 'text-[var(--bear-text)]'
                        : 'text-text-primary'
                  }`}
                >
                  {formatAccountMoney(activeUnrealizedPnl, activeCurrency, { signed: true })}
                  {activeUnrealizedPct !== null
                    ? ` (${activeUnrealizedPct > 0 ? '+' : ''}${activeUnrealizedPct.toFixed(2)}%)`
                    : ''}
                </strong>
              </span>
            </>
          )}

          {activeBalance !== null && (
            <span className="hidden shrink-0 items-center gap-1.5 whitespace-nowrap text-xs text-text-secondary sm:inline-flex">
              <span className="text-text-muted">·</span>
              <span>
                Số dư{' '}
                <strong className="font-semibold text-text-primary">
                  {formatAccountMoney(activeBalance, activeCurrency)}
                </strong>
              </span>
            </span>
          )}

          {activeUsedMargin !== null && (
            <span className="hidden shrink-0 items-center gap-1.5 whitespace-nowrap text-xs text-text-secondary lg:inline-flex">
              <span className="text-text-muted">·</span>
              <span>
                Ký quỹ{' '}
                <strong className="font-semibold text-text-primary">
                  {formatAccountMoney(activeUsedMargin, activeCurrency)}
                </strong>
              </span>
            </span>
          )}

          {activeFreeMargin !== null && (
            <span className="hidden shrink-0 items-center gap-1.5 whitespace-nowrap text-xs text-text-secondary lg:inline-flex">
              <span className="text-text-muted">·</span>
              <span>
                Khả dụng{' '}
                <strong className="font-semibold text-text-primary">
                  {formatAccountMoney(activeFreeMargin, activeCurrency)}
                </strong>
              </span>
            </span>
          )}

          {activeRiskBudget !== null && (
            <span className="hidden shrink-0 items-center gap-1.5 whitespace-nowrap text-xs text-text-secondary md:inline-flex">
              <span className="text-text-muted">·</span>
              <span>
                {activeRiskPct.toFixed(1)}% Risk:{' '}
                <strong className="font-semibold text-text-primary">
                  {formatAccountMoney(activeRiskBudget, activeCurrency)}
                </strong>
              </span>
            </span>
          )}
        </div>

        <div
          ref={openOrdersWrapRef}
          onMouseEnter={() => setOpenOrdersPopoverOpen(true)}
          onMouseLeave={() => setOpenOrdersPopoverOpen(false)}
          className="relative shrink-0"
        >
          <button
            type="button"
            aria-expanded={openOrdersPopoverOpen}
            aria-haspopup="dialog"
            onClick={() => setOpenOrdersPopoverOpen(true)}
            className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-md border border-border-base bg-surface-2 px-2 py-0.5 text-xs transition-colors hover:border-border-active hover:bg-surface-3"
          >
            <ClipboardList size={12} className="shrink-0 text-text-muted" aria-hidden="true" />
            <span className="font-semibold text-text-primary">{chipOpenCount} lệnh</span>
            {pairPnlText && (
              <>
                <span className="text-text-muted">·</span>
                <strong
                  className={`font-semibold ${
                    pairPnlSummary.realCount === 0
                      ? 'text-text-secondary'
                      : pairPnlIsPositive
                        ? 'text-bull'
                        : 'text-[var(--bear-text)]'
                  }`}
                >
                  {pairPnlText}
                </strong>
              </>
            )}
          </button>

          {openOrdersPopoverOpen && (
            <div
              role="dialog"
              aria-label="Chi tiết các lệnh đang mở"
              className="absolute left-0 top-[calc(100%+6px)] z-50 flex w-[340px] max-w-[calc(100vw-2rem)] flex-col gap-2 rounded-lg border border-border-strong bg-surface-1 p-2.5 shadow-2xl before:absolute before:inset-x-0 before:-top-2 before:h-2 before:content-[''] sm:left-auto sm:right-0"
            >
              <div className="flex items-center justify-between gap-2 border-b border-border-subtle pb-1.5">
                <span className="shrink-0 whitespace-nowrap font-sans text-xs font-bold text-text-primary">
                  Lệnh đang mở ({chipOpenCount})
                </span>
                <span className="text-[11px] text-text-muted">
                  Riêng {pair.display}:{' '}
                  <strong
                    className={
                      pairPnlText
                        ? pairPnlIsPositive
                          ? 'text-bull'
                          : 'text-[var(--bear-text)]'
                        : 'text-text-secondary'
                    }
                  >
                    {pairPnlText ?? 'Chưa có lệnh'}
                  </strong>
                </span>
              </div>

              {contextOpenOrders.length > 0 ? (
                <div className="flex max-h-[220px] flex-col gap-1 overflow-y-auto">
                  {contextOpenOrders.map((order) => {
                    const isCurrentPair = order.symbol === pair.symbol;
                    const liveMetrics = isCurrentPair
                      ? computeLiveOrderMetrics(order, pair, activeTick, accountMode)
                      : null;
                    const liveR = liveMetrics?.pnlR ?? resolveOrderLiveR(order).value;
                    const liveMoney =
                      liveMetrics?.pnlMoney ??
                      (typeof order.floating_pnl === 'number' && Number.isFinite(order.floating_pnl)
                        ? order.floating_pnl
                        : null);
                    const isPositive =
                      liveMoney !== null ? liveMoney >= 0 : liveR !== null ? liveR >= 0 : true;
                    const rowCurrency =
                      liveMetrics?.currency ??
                      ((order.symbol ?? '').includes('USDT') ? 'USDT' : 'USD');

                    return (
                      <div
                        key={order.id}
                        className={`flex items-center justify-between gap-2 rounded border px-2 py-1 text-[11px] ${
                          isCurrentPair
                            ? 'border-[var(--info-border)] bg-[var(--info-bg)]/40'
                            : 'border-border-subtle bg-surface-2/60'
                        }`}
                      >
                        <div className="flex min-w-0 items-center gap-1.5">
                          <span className="font-semibold text-text-primary">{order.symbol}</span>
                          <span
                            className={`rounded px-1 py-0 text-[9.5px] font-bold uppercase ${
                              order.side === 'long'
                                ? 'bg-bull-bg text-bull'
                                : 'bg-bear-bg text-[var(--bear-text)]'
                            }`}
                          >
                            {order.side}
                          </span>
                          <span className="truncate font-sans text-[10.5px] text-text-muted">
                            {shortStrategyName(order.strategy)}
                          </span>
                        </div>
                        <span
                          className={`shrink-0 font-semibold ${
                            isPositive ? 'text-bull' : 'text-[var(--bear-text)]'
                          }`}
                        >
                          {liveMoney !== null
                            ? formatAccountMoney(liveMoney, rowCurrency, { signed: true })
                            : ''}
                          {liveR !== null
                            ? `${liveMoney !== null ? ' ' : ''}(${fmtR(liveR)})`
                            : liveMoney === null
                              ? '—'
                              : ''}
                        </span>
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="py-1 font-sans text-[11px] text-text-muted">
                  Chưa có lệnh đang mở nào trong phiên này.
                </div>
              )}

              {onNavigateOrdersForSymbol && (
                <div className="flex items-center justify-end border-t border-border-subtle pt-1.5">
                  <button
                    type="button"
                    onClick={() => {
                      setOpenOrdersPopoverOpen(false);
                      onNavigateOrdersForSymbol('');
                    }}
                    className="inline-flex items-center gap-1 font-sans text-[11px] font-medium text-accent transition-colors hover:underline"
                  >
                    Xem tất cả
                    {allOpenOrders.length > chipOpenCount ? ` (${allOpenOrders.length})` : ''} →
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Main Chart Card */}
      <section
        aria-label={`Biểu đồ ${pair.display} ${timeframe}`}
        className={`flex flex-col gap-3 rounded-xl border bg-surface-1 p-3.5 ${
          activePositionOverlay?.isShadow
            ? 'border-dashed border-[var(--env-shadow-border)]'
            : 'border-border-base'
        }`}
      >
        {/* OHLCV + Overlay toggles */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-2.5 xl:flex-nowrap">
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 font-mono text-xs tabular-nums xl:flex-nowrap">
            <span className="shrink-0 whitespace-nowrap font-semibold text-text-primary">
              {pair.display} · {timeframe} UTC
            </span>
            {tzMode === 'local' && (
              <span
                title={`Đang hiển thị trục thời gian & nhãn theo giờ máy (${activeTimeZone})`}
                className="shrink-0 whitespace-nowrap rounded border border-[var(--info-border)] bg-[var(--info-bg)] px-1.5 py-0.5 font-mono text-[10px] font-semibold text-[var(--info-text)]"
              >
                Hiển thị: {activeOffsetLabel}
              </span>
            )}
            {activeTick?.status === 'live' ? (
              <span
                title="Đang nhận giá tick realtime qua WebSocket/SSE (Bot Brain vẫn chỉ vào lệnh theo nến đóng)"
                className="inline-flex items-center gap-1 rounded border border-bull-border bg-bull-bg px-1.5 py-0.5 font-mono text-[10px] font-bold text-bull"
              >
                <span className="size-1.5 rounded-full bg-bull animate-pulse" aria-hidden="true" />
                LIVE
              </span>
            ) : activeTick?.status === 'stale' || activeTick?.status === 'disconnected' ? (
              <span
                title="Kết nối stream giá đang nghỉ phiên hoặc tạm ngắt — tự nối lại"
                className="inline-flex items-center gap-1 rounded border border-warn-border bg-warn-bg px-1.5 py-0.5 font-mono text-[10px] font-semibold text-[var(--warn-text)]"
              >
                Tạm ngắt
              </span>
            ) : activeTick ? (
              <span className="inline-flex items-center gap-1 rounded border border-border-subtle bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-text-muted">
                Chờ tick
              </span>
            ) : null}
            {activeOhlc ? (
              <>
                <span className="text-text-muted">
                  O{' '}
                  <strong className="text-text-primary">
                    {formatPairPrice(activeOhlc.open, pair.decimals)}
                  </strong>
                </span>
                <span className="text-text-muted">
                  H{' '}
                  <strong className="text-text-primary">
                    {formatPairPrice(activeOhlc.high, pair.decimals)}
                  </strong>
                </span>
                <span className="text-text-muted">
                  L{' '}
                  <strong className="text-text-primary">
                    {formatPairPrice(activeOhlc.low, pair.decimals)}
                  </strong>
                </span>
                <span className="text-text-muted">
                  C{' '}
                  <strong
                    className={(changePct ?? 0) >= 0 ? 'text-bull' : 'text-[var(--bear-text)]'}
                  >
                    {formatPairPrice(displayPrice ?? activeOhlc.close, pair.decimals)}
                    {changePct !== null &&
                      ` (${changePct >= 0 ? '+' : ''}${changePct.toFixed(2)}%)`}
                  </strong>
                </span>
              </>
            ) : (
              <span className="text-text-muted">Chưa có dữ liệu OHLC</span>
            )}
            <span className="text-text-muted">
              Spread {liveSpread !== null ? liveSpread.toFixed(pair.decimals) : '—'}
              {pair.market === 'futures' && liveFunding !== null
                ? ` · +${(liveFunding * 100).toFixed(4)}%`
                : ''}
            </span>
            {candles.length > 0 && (
              <span className="rounded border border-border-subtle bg-surface-2 px-1.5 py-0.5 text-[11px] text-text-secondary">
                {candles.length.toLocaleString('en-US')} nến
              </span>
            )}
            {candles.length > 0 && (
              <button
                type="button"
                disabled={loadingMoreCandles || !hasMoreCandles}
                onClick={() => void loadOlderCandles(true)}
                title="Tải thêm dữ liệu nến cũ hơn (hoặc kéo biểu đồ sang trái)"
                className="inline-flex items-center gap-1 rounded border border-border-base bg-surface-2 px-2 py-0.5 font-sans text-[11px] font-semibold text-text-primary transition-colors hover:border-border-active hover:bg-surface-3 disabled:opacity-60"
              >
                {loadingMoreCandles ? (
                  <RefreshCw size={11} className="animate-spin" aria-hidden="true" />
                ) : (
                  <History size={11} aria-hidden="true" />
                )}
                <span>
                  {loadingMoreCandles
                    ? 'Đang tải…'
                    : !hasMoreCandles
                      ? 'Không có thêm dữ liệu'
                      : olderError
                        ? 'Thử tải lại'
                        : '← Tải thêm'}
                </span>
              </button>
            )}
          </div>

          <div className="flex shrink-0 flex-wrap items-center gap-1.5 xl:flex-nowrap">
            {(
              [
                { key: 'entryZone', label: 'Vùng vào' },
                { key: 'slTp', label: 'SL/TP' },
                { key: 'structureLevel', label: 'Cản H4/D1' },
              ] as { key: keyof ChartOverlayToggles; label: string }[]
            ).map((chip) => {
              const active = overlays[chip.key];
              return (
                <button
                  key={chip.key}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setOverlays((prev) => ({ ...prev, [chip.key]: !prev[chip.key] }))}
                  className={`whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-semibold transition-colors ${
                    active
                      ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)]'
                      : 'border-border-base bg-surface-2 text-text-muted hover:text-text-primary'
                  }`}
                >
                  {chip.label}
                </button>
              );
            })}

            <div ref={moreOverlaysWrapRef} className="relative">
              <button
                type="button"
                aria-expanded={moreOverlaysOpen}
                aria-haspopup="menu"
                aria-label="Thêm lớp overlay (EMA50/200, Tín hiệu Bot)"
                onClick={() => setMoreOverlaysOpen((prev) => !prev)}
                className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-semibold transition-colors ${
                  overlays.ema50200 || overlays.botSignals
                    ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)]'
                    : 'border-border-base bg-surface-2 text-text-muted hover:text-text-primary'
                }`}
              >
                <MoreHorizontal size={13} aria-hidden="true" />
                {(overlays.ema50200 || overlays.botSignals) && (
                  <span className="font-mono text-[10px] font-bold">
                    {Number(overlays.ema50200) + Number(overlays.botSignals)}
                  </span>
                )}
              </button>

              {moreOverlaysOpen && (
                <div
                  role="menu"
                  aria-label="Overlay bổ sung"
                  className="absolute right-0 top-[calc(100%+6px)] z-40 flex w-[180px] flex-col gap-1 rounded-lg border border-border-strong bg-surface-1 p-1.5 shadow-xl"
                >
                  {(
                    [
                      { key: 'ema50200', label: 'EMA50/200' },
                      { key: 'botSignals', label: 'Tín hiệu Bot' },
                    ] as { key: keyof ChartOverlayToggles; label: string }[]
                  ).map((item) => {
                    const active = overlays[item.key];
                    return (
                      <button
                        key={item.key}
                        type="button"
                        role="menuitemcheckbox"
                        aria-checked={active}
                        onClick={() =>
                          setOverlays((prev) => ({ ...prev, [item.key]: !prev[item.key] }))
                        }
                        className={`flex items-center justify-between rounded px-2 py-1.5 text-left text-[11.5px] font-medium transition-colors ${
                          active
                            ? 'bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)]'
                            : 'text-text-secondary hover:bg-surface-2 hover:text-text-primary'
                        }`}
                      >
                        <span>{item.label}</span>
                        <span
                          className={`size-2 rounded-full ${
                            active ? 'bg-bull' : 'bg-border-strong'
                          }`}
                          aria-hidden="true"
                        />
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Diagnostic / API States */}
        {effectiveUiState === 'stale' && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-warn-border bg-warn-bg px-3 py-2 text-xs text-[var(--warn-text)]">
            <div className="flex items-center gap-2">
              <WifiOff size={15} className="shrink-0" aria-hidden="true" />
              <span>
                <strong>Dữ liệu nến {timeframe} đang stale:</strong> Tạm dừng phát tín hiệu mới cho
                đến khi nhận nến đóng hợp lệ.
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
            className={`flex flex-col justify-between rounded-lg border border-border-subtle bg-canvas p-4 ${
              chartExpanded
                ? 'h-[520px] sm:h-[640px] lg:h-[72vh] lg:min-h-[620px] lg:max-h-[840px]'
                : 'h-[380px] sm:h-[460px] lg:h-[540px] 2xl:h-[620px]'
            }`}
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
                {apiError ??
                  'Lỗi kết nối máy chủ. Hệ thống fail-closed, không tự giả lập kết quả thành công.'}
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
                Thiếu chuỗi nến {timeframe} hoặc capability as-of (funding/swap). Không phát tín
                hiệu mới.
              </p>
            </div>
          </div>
        ) : effectiveUiState === 'empty' ? (
          <div className="flex min-h-[280px] flex-col items-center justify-center gap-3 rounded-lg border border-border-subtle bg-surface-2/40 p-6 text-center">
            <Inbox size={24} className="text-text-muted" aria-hidden="true" />
            <div className="max-w-md space-y-1">
              <h3 className="text-sm font-bold text-text-primary">
                Chưa có nến {timeframe} cho {pair.display}
              </h3>
              <p className="text-xs text-text-muted">
                Kho dữ liệu chưa có nến đóng cho cặp này. Chuyển sang cặp khác hoặc bật chế độ dữ
                liệu minh họa để xem cấu trúc.
              </p>
            </div>
          </div>
        ) : (
          <>
            <WorkspaceChartCanvas
              accountMode={accountMode}
              pair={pair}
              timeframe={timeframe}
              candles={candles}
              evaluation={activeEvaluation}
              overlays={overlays}
              layers={layers}
              autoLayers={autoLayers}
              activePreset={activePreset}
              inspectTarget={
                inspectOpen
                  ? ({
                      badgeLabel: inspectedFocus?.order
                        ? `${(inspectedFocus.order.environment ?? 'SIGNAL').toUpperCase()} #${inspectedFocus.order.ticket ?? ''}`
                        : activeEvaluation.strategyId,
                      side: activePositionOverlay?.side ?? activeEvaluation.side,
                      entryPrice:
                        (activePositionOverlay?.entry ?? activeEvaluation.entry) !== null
                          ? formatPairPrice(
                              (activePositionOverlay?.entry ?? activeEvaluation.entry) as number,
                              pair.decimals,
                            )
                          : null,
                      features: activeEvaluation.features,
                      autoEnabledLayers: INSPECT_AUTO_LAYERS,
                    } satisfies SignalInspectTarget)
                  : null
              }
              ghostLines={ghostLines}
              activePositionOverlay={activePositionOverlay}
              openPositions={pairActiveOrders}
              selectedOrderId={inspectedFocus?.order?.id ?? null}
              focusTimestamp={inspectedFocus?.asOfTs ?? null}
              focusMarkerLabel={
                inspectedFocus
                  ? inspectedFocus.order?.environment === 'shadow'
                    ? `SHADOW ${formatShortUtcTime(inspectedFocus.asOfTs, tzMode, activeTimeZone)}`
                    : inspectedFocus.order
                      ? `${(inspectedFocus.order.environment ?? '').toUpperCase()} #${inspectedFocus.order.ticket ?? ''}`
                      : `TRACE ${formatShortUtcTime(inspectedFocus.asOfTs, tzMode, activeTimeZone)}`
                  : null
              }
              expanded={chartExpanded}
              hasMore={candles.length > 0}
              loadingMore={loadingMoreCandles}
              liveTick={activeTick}
              onLiveBarUpdate={setLiveBar}
              onLoadMore={() => void loadOlderCandles()}
              onSelectGhostOrder={(orderId) => {
                const found = pairActiveOrders.find((o) => o.id === orderId);
                if (found) void inspectOrder(found, true);
              }}
              onSelectPosition={(ord) => void inspectOrder(ord, true)}
              onInspectSignal={handleInspectSignal}
              onCloseInspect={handleCloseInspect}
              onToggleLayer={handleToggleLayer}
              onToggleGroup={handleToggleGroup}
              onSelectPreset={handleSelectPreset}
              onClearPreset={handleClearPreset}
              onResetLayers={handleResetLayers}
            />
            <OrderQuickSwitcherBar
              pair={pair}
              latestClosedUtcIso={countdown.lastClosedUtcIso}
              orders={pairOrders}
              totalPairOrdersCount={pairOrdersTotal}
              activeSelectionKey={activeSelectionKey}
              activeDisplayedTraceId={activeTraceHighlight}
              pinnedExternalChip={pinnedExternalChip}
              showGhostLines={showGhostLines}
              onToggleGhostLines={setShowGhostLines}
              onSelectLatest={resetInspection}
              onSelectOrder={(order) => void inspectOrder(order, true)}
              onClearPinned={resetInspection}
              onOpenAllPairOrders={
                onNavigateOrdersForSymbol ? () => onNavigateOrdersForSymbol(pair.symbol) : undefined
              }
            />
            {activeEvaluation.execution && (
              <div className="mt-2.5 grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
                <div className="rounded-lg border border-border-subtle bg-surface-2/60 p-2.5">
                  <div className="text-[11px] text-text-muted">Vào lệnh M15/H1</div>
                  <div className="mt-0.5 font-mono font-semibold text-text-primary tabular-nums">
                    {activeEvaluation.execution.fill_entry != null
                      ? `${formatPairPrice(activeEvaluation.execution.fill_entry, pair.decimals)} (${formatFillReasonVi(activeEvaluation.execution.fill_reason)})`
                      : activeEvaluation.execution.position_status === 'staging'
                        ? `Canh nến ${activeEvaluation.execution.bars_waited ?? 0}/${activeEvaluation.execution.max_wait_bars ?? 6}`
                        : formatPairPrice(activeEvaluation.entry, pair.decimals)}
                  </div>
                </div>
                <div className="rounded-lg border border-border-subtle bg-surface-2/60 p-2.5">
                  <div className="text-[11px] text-text-muted">SL H4 / Trailing</div>
                  <div className="mt-0.5 font-mono font-semibold text-text-primary tabular-nums">
                    {formatPairPrice(activeEvaluation.stop, pair.decimals)}{' '}
                    <span className="text-[11px] text-text-muted">
                      {activeEvaluation.execution.trail_activated
                        ? activeEvaluation.execution.trail_swing_only === true
                          ? `(Đã trail Swing ${activeEvaluation.timeframe})`
                          : '(Đã dời SL)'
                        : '(SL hiện tại)'}
                    </span>
                  </div>
                </div>
                {(() => {
                  const isDonchianNoTp =
                    activeEvaluation.strategyId === 'donchian_ts_momentum' &&
                    activeEvaluation.target == null &&
                    !activeEvaluation.execution.take_profits?.length;
                  const parts = activeEvaluation.execution.take_profits ?? [];
                  const hasAnyTp = parts.length > 0 || activeEvaluation.target != null;
                  const tpBadgeTone = isDonchianNoTp
                    ? 'border-info-border bg-info-bg text-[var(--info-text)]'
                    : hasAnyTp
                      ? 'border-bull-border bg-bull-bg text-bull'
                      : 'border-warn-border bg-warn-bg text-[var(--warn-text)]';
                  const tpLabel = isDonchianNoTp
                    ? 'Không áp dụng TP cố định'
                    : takeProfitText(parts, activeEvaluation.target, !!activeEvaluation.execution.single_leg_fallback, (price) => formatPairPrice(price, pair.decimals));
                  const tpSubNote = isDonchianNoTp
                    ? 'Thoát động khi nến H4 đóng vượt Kênh 10'
                    : hasAnyTp
                      ? `TP cố định theo ${formatTpSourceVi(activeEvaluation.execution.tp_source)}`
                      : 'Chiến thuật dùng TP cố định nhưng API chưa trả target';
                  return (
                    <div className="rounded-lg border border-info-border/70 bg-info-bg/35 p-2.5">
                      <div className="text-[11px] font-medium text-[var(--info-text)]">
                        Chốt lời
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-1.5">
                        <span
                          className={`inline-flex max-w-full items-center whitespace-normal break-words rounded border px-[7px] py-0.5 font-mono text-[11px] font-semibold ${tpBadgeTone}`}
                        >
                          {tpLabel}
                        </span>
                      </div>
                      <div className="mt-1 text-[11px] text-text-muted">{tpSubNote}</div>
                    </div>
                  );
                })()}
                <div className="rounded-lg border border-border-subtle bg-surface-2/60 p-2.5">
                  <div className="text-[11px] text-text-muted">Cản H4/D1 &amp; Room-to-Run</div>
                  <div className="mt-0.5 font-mono font-semibold text-text-primary tabular-nums">
                    {activeEvaluation.execution.nearest_obstacle != null
                      ? `${formatPairPrice(activeEvaluation.execution.nearest_obstacle, pair.decimals)} (${activeEvaluation.execution.room_to_run_r?.toFixed(2) ?? '—'}R)`
                      : 'Chưa có dữ liệu cản'}
                  </div>
                </div>
              </div>
            )}
          </>
        )}
      </section>

      {/* Embedded Bot Brain Panel */}
      <EmbeddedBotBrain
        overview={overview}
        selectedStrategyId={selectedStrategyId}
        timeframe={timeframe}
        countdown={countdown}
        evaluationOverride={inspectedFocus ? activeEvaluation : null}
        inspectionNotice={
          inspectedFocus
            ? {
                label: `Đang xem ${inspectedFocus.asOfLabel}`,
                isClosed: inspectedFocus.isClosed,
                isShadow: inspectedFocus.isShadow,
                shadowSummary: inspectedShadowSummary,
                loading: inspectedFocus.loading,
              }
            : null
        }
        activeTraceId={activeTraceHighlight}
        shadowByTraceId={shadowByTraceId}
        onSelectStrategy={handleSelectStrategy}
        onSelectTrace={handleSelectTrace}
        onResetInspection={resetInspection}
        onNavigateBrainOverview={onNavigateBrainOverview}
      />

      {/* Pair Switcher Popover */}
      <PairSwitcherPopover
        open={switcherOpen}
        pairs={allSwitcherPairs}
        openOrders={allOpenOrders}
        selectedSymbol={pair.symbol}
        onClose={() => setSwitcherOpen(false)}
        onSelectPair={onSelectPair}
        onSelectOrder={(targetPair, targetOrder) => {
          if (targetPair.symbol === pair.symbol) {
            void inspectOrder(targetOrder, false);
          } else {
            pendingJumpOrderRef.current = targetOrder;
            onSelectPair(targetPair);
          }
        }}
      />

      {/* Manual Order Drawer */}
      <ManualOrderDrawer
        open={orderDrawerOpen}
        pair={pair}
        evaluation={overview.evaluations[selectedStrategyId]}
        currentPrice={displayPrice}
        haltedAll={haltedAll}
        apiConnected={apiConnected}
        accountCapital={{
          venueLabel: isFutures
            ? 'MEXC Futures Paper'
            : walletEnvKey === 'forex_live'
              ? 'Exness Forex Live'
              : 'Exness Forex Demo',
          envBadge: isFutures ? 'paper' : walletEnvKey === 'forex_live' ? 'live' : 'demo',
          envLabel: walletTag,
          accountId: activeAccountId,
          currency: activeCurrency,
          equity: activeEquity,
          balance: activeBalance,
          riskPerTradePct: activeRiskPct,
        }}
        riskUsedPct={overview.riskUsedPct}
        riskCapPct={overview.riskCapPct}
        isStale={effectiveUiState === 'stale'}
        onClose={() => setOrderDrawerOpen(false)}
      />
    </div>
  );
}
