import { ArrowRight, RefreshCw } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  CandlestickSeries,
  ColorType,
  LineSeries,
  LineStyle,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type Logical,
  type LogicalRange,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from 'lightweight-charts';
import type { Candle } from '../../types/trading';
import type { UnifiedPair } from '../../lib/shell-config';
import type {
  ChartTimeframe,
  GhostOrderLine,
  StrategyEvaluation,
  StrategyId,
  UnifiedOrderRow,
} from '../../types/brain';
import { formatAccountMoney, type LiveChartTick, type LiveFormingCandle } from '../../lib/c7-api';
import { takeProfitMetrics } from '../../lib/take-profits';
import { stopLabelData } from '../../lib/stop-label';
import {
  placeChartChip,
  priceLabelColors,
  resolveSlSemanticTone,
  type PriceLevelTag,
} from '../../lib/price-label-layout';
import { ChartPriceLabelRail } from './ChartPriceLabelRail';
import { formatPairPrice } from '../../lib/brain-data';
import { formatChartCrosshairTime, formatChartTickMark } from '../../lib/timezone';
import { useTimezone } from '../../lib/timezone-context';
import { clusterEntryTags } from '../../lib/chart-tags';
import {
  computeAtrBand,
  computeBbSqueezeSpans,
  computeConfluenceZone,
  computeFibZone,
  computeKeyPivotLevels,
  computeSwingPivots,
} from '../../lib/chart-overlays';
import { extractSetupQuality } from '../../lib/setup-quality';
import {
  ChartLayerPanel,
  DEFAULT_CHART_LAYERS,
  type ChartLayerGroupId,
  type ChartLayerKey,
  type ChartLayerToggles,
} from './ChartLayerPanel';
import { ChartPositionClusterTag } from './ChartPositionClusterTag';
import { computeLiveOrderMetrics } from '../../lib/forex-order-source';
import { SignalInspectPopover, type SignalInspectTarget } from './SignalInspectPopover';

export interface ChartPositionOverlay {
  env: 'paper' | 'demo' | 'live' | 'shadow';
  side: 'long' | 'short';
  sizeLabel: string | null;
  entry: number;
  stop: number;
  target: number | null;
  currentPrice: number | null;
  riskAmount: number | null;
  usdPerPriceUnit?: number | null;
  currency: 'USDT' | 'USD';
  isShadow: boolean;
  isLive: boolean;
}

export interface ChartOverlayToggles {
  entryZone: boolean;
  slTp: boolean;
  structureLevel: boolean;
  ema50200: boolean;
  botSignals: boolean;
}

interface WorkspaceChartCanvasProps {
  pair: UnifiedPair;
  timeframe?: ChartTimeframe;
  candles: Candle[];
  evaluation: StrategyEvaluation;
  overlays: ChartOverlayToggles;
  layers?: ChartLayerToggles;
  autoLayers?: Set<ChartLayerKey>;
  activePreset?: StrategyId | null;
  inspectTarget?: SignalInspectTarget | null;
  ghostLines?: GhostOrderLine[];
  activePositionOverlay?: ChartPositionOverlay | null;
  openPositions?: UnifiedOrderRow[];
  selectedOrderId?: string | null;
  focusTimestamp?: number | null;
  focusMarkerLabel?: string | null;
  heightClass?: string;
  expanded?: boolean;
  hasMore?: boolean;
  loadingMore?: boolean;
  liveTick?: LiveChartTick | null;
  accountMode?: 'demo' | 'real';
  onLiveBarUpdate?: (bar: LiveFormingCandle) => void;
  onLoadMore?: () => void;
  onSelectGhostOrder?: (orderId: string) => void;
  onSelectPosition?: (order: UnifiedOrderRow) => void;
  onInspectSignal?: () => void;
  onCloseInspect?: () => void;
  onToggleLayer?: (key: ChartLayerKey) => void;
  onToggleGroup?: (groupId: ChartLayerGroupId) => void;
  onSelectPreset?: (strategyId: StrategyId) => void;
  onClearPreset?: () => void;
  onResetLayers?: () => void;
}

function computeEma(candles: Candle[], period: number): { time: UTCTimestamp; value: number }[] {
  if (candles.length === 0) return [];
  const k = 2 / (period + 1);
  let ema = candles[0].close;
  const result: { time: UTCTimestamp; value: number }[] = [];
  for (const c of candles) {
    ema = c.close * k + ema * (1 - k);
    result.push({ time: c.time as UTCTimestamp, value: ema });
  }
  return result;
}

function readThemePalette() {
  const isLight = document.documentElement.getAttribute('data-theme') === 'light';
  return isLight
    ? {
        bg: '#ffffff',
        text: '#475569',
        grid: '#eef2f7',
        border: '#cbd5e1',
        up: '#059669',
        down: '#e11d48',
        ema50: '#0284c7',
        ema200: '#7c3aed',
        entry: '#d97706',
        sl: '#e11d48',
        tp: '#059669',
      }
    : {
        bg: '#090c12',
        text: '#94a3b8',
        grid: '#141b27',
        border: '#212c3f',
        up: '#10b981',
        down: '#f43f5e',
        ema50: '#38bdf8',
        ema200: '#a78bfa',
        entry: '#fbbf24',
        sl: '#fb7185',
        tp: '#34d399',
      };
}

export function WorkspaceChartCanvas({
  pair,
  accountMode,
  timeframe = 'H4',
  candles,
  evaluation,
  overlays,
  layers = DEFAULT_CHART_LAYERS,
  autoLayers,
  activePreset = null,
  inspectTarget = null,
  ghostLines = [],
  activePositionOverlay = null,
  openPositions = [],
  selectedOrderId = null,
  focusTimestamp = null,
  focusMarkerLabel = null,
  heightClass,
  expanded = false,
  hasMore = false,
  loadingMore = false,
  liveTick = null,
  onLiveBarUpdate,
  onLoadMore,
  onSelectGhostOrder,
  onSelectPosition,
  onInspectSignal,
  onCloseInspect,
  onToggleLayer,
  onToggleGroup,
  onSelectPreset,
  onClearPreset,
  onResetLayers,
}: WorkspaceChartCanvasProps) {
  const { mode: tzMode, activeTimeZone } = useTimezone();
  const containerRef = useRef<HTMLDivElement>(null);
  const rtrChipRef = useRef<SVGGElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<'Candlestick'> | null>(null);
  const ema50SeriesRef = useRef<ISeriesApi<'Line'> | null>(null);
  const ema200SeriesRef = useRef<ISeriesApi<'Line'> | null>(null);
  const markersRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const priceLinesRef = useRef<IPriceLine[]>([]);
  const [coordTick, setCoordTick] = useState(0);
  const onLoadMoreRef = useRef(onLoadMore);
  const onLiveBarUpdateRef = useRef(onLiveBarUpdate);
  const onInspectSignalRef = useRef(onInspectSignal);
  const signalAnchorTimeRef = useRef<number | null>(null);
  const hasMoreRef = useRef(hasMore);
  const loadingMoreRef = useRef(loadingMore);
  const lastAutoLoadAtRef = useRef(0);
  const scrolledBackRef = useRef(false);
  const formingBarRef = useRef<{ key: string; bar: LiveFormingCandle } | null>(null);
  const emaPrefixRef = useRef<{
    key: string;
    lastClosedTime: number;
    prevEma50: number | null;
    prevEma200: number | null;
    lastEma50: number | null;
    lastEma200: number | null;
  } | null>(null);
  const datasetMetaRef = useRef<{ key: string; firstTime: number | null; count: number }>({
    key: '',
    firstTime: null,
    count: 0,
  });
  const [themeTick, setThemeTick] = useState(0);
  const [isScrolledBack, setIsScrolledBack] = useState(false);

  onLoadMoreRef.current = onLoadMore;
  onLiveBarUpdateRef.current = onLiveBarUpdate;
  onInspectSignalRef.current = onInspectSignal;
  hasMoreRef.current = hasMore;
  loadingMoreRef.current = loadingMore;

  const resolvedHeight =
    heightClass ??
    (expanded
      ? 'h-[520px] sm:h-[640px] lg:h-[72vh] lg:min-h-[620px] lg:max-h-[840px]'
      : 'h-[clamp(250px,40dvh,340px)] sm:h-[460px] lg:h-[540px] 2xl:h-[620px]');

  useEffect(() => {
    const observer = new MutationObserver(() => {
      setThemeTick((t) => t + 1);
    });
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme'],
    });
    return () => observer.disconnect();
  }, []);

  const ema50Data = useMemo(() => computeEma(candles, 50), [candles]);
  const ema200Data = useMemo(() => computeEma(candles, 200), [candles]);

  // Initialize chart instance
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const palette = readThemePalette();

    const chart = createChart(el, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: palette.bg },
        textColor: palette.text,
        attributionLogo: false,
      },
      grid: {
        vertLines: { color: palette.grid },
        horzLines: { color: palette.grid },
      },
      crosshair: {
        vertLine: { color: palette.border },
        horzLine: { color: palette.border },
      },
      localization: {
        timeFormatter: (time: Time) =>
          formatChartCrosshairTime(time as number | string, tzMode, activeTimeZone),
      },
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderColor: palette.border,
        rightOffset: 16,
        tickMarkFormatter: (time: Time, tickMarkType: number) =>
          formatChartTickMark(
            time as number | string,
            tickMarkType,
            tzMode,
            activeTimeZone,
            timeframe,
          ),
      },
      rightPriceScale: {
        borderColor: palette.border,
        scaleMargins: { top: 0.1, bottom: 0.1 },
      },
    });

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: palette.up,
      downColor: palette.down,
      wickUpColor: palette.up,
      wickDownColor: palette.down,
      borderVisible: false,
      priceFormat: {
        type: 'price',
        precision: pair.decimals,
        minMove: Number((1 / Math.pow(10, pair.decimals)).toFixed(pair.decimals)),
      },
    });

    const ema50Series = chart.addSeries(LineSeries, {
      color: palette.ema50,
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
    });

    const ema200Series = chart.addSeries(LineSeries, {
      color: palette.ema200,
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      priceLineVisible: false,
      lastValueVisible: false,
    });

    const markers = createSeriesMarkers(candleSeries, []);

    chartRef.current = chart;
    candleSeriesRef.current = candleSeries;
    ema50SeriesRef.current = ema50Series;
    ema200SeriesRef.current = ema200Series;
    markersRef.current = markers;

    const handleLogicalRange = (range: LogicalRange | null) => {
      if (!range) return;
      const count = datasetMetaRef.current.count;
      const nextBack = count > 0 && range.to < count - 15;
      if (nextBack !== scrolledBackRef.current) {
        scrolledBackRef.current = nextBack;
        setIsScrolledBack(nextBack);
      }
      if (range.from < 35 && hasMoreRef.current && !loadingMoreRef.current) {
        const now = Date.now();
        if (now - lastAutoLoadAtRef.current >= 2000) {
          lastAutoLoadAtRef.current = now;
          onLoadMoreRef.current?.();
        }
      }
      setCoordTick((t) => t + 1);
    };
    chart.timeScale().subscribeVisibleLogicalRangeChange(handleLogicalRange);

    let coordFrame = 0;
    const scheduleCoordinates = () => {
      cancelAnimationFrame(coordFrame);
      coordFrame = requestAnimationFrame(() => setCoordTick((tick) => tick + 1));
    };
    el.addEventListener('pointermove', scheduleCoordinates);
    el.addEventListener('wheel', scheduleCoordinates, { passive: true });

    const handleChartClick = (param: { time?: Time }) => {
      if (!param.time || !onInspectSignalRef.current) return;
      const clickedTs = typeof param.time === 'number' ? param.time : null;
      const anchorTs = signalAnchorTimeRef.current;
      if (clickedTs !== null && anchorTs !== null && Math.abs(clickedTs - anchorTs) <= 14400) {
        onInspectSignalRef.current();
      }
    };
    chart.subscribeClick(handleChartClick);

    const resizeObs = new ResizeObserver(() => {
      setCoordTick((t) => t + 1);
    });
    if (containerRef.current) resizeObs.observe(containerRef.current);

    return () => {
      cancelAnimationFrame(coordFrame);
      el.removeEventListener('pointermove', scheduleCoordinates);
      el.removeEventListener('wheel', scheduleCoordinates);
      resizeObs.disconnect();
      chart.unsubscribeClick(handleChartClick);
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(handleLogicalRange);
      chart.remove();
      chartRef.current = null;
      candleSeriesRef.current = null;
      ema50SeriesRef.current = null;
      ema200SeriesRef.current = null;
      markersRef.current = null;
      priceLinesRef.current = [];
      formingBarRef.current = null;
      emaPrefixRef.current = null;
      datasetMetaRef.current = { key: '', firstTime: null, count: 0 };
      scrolledBackRef.current = false;
      setIsScrolledBack(false);
    };
  }, [pair.decimals, pair.symbol]);

  // Sync theme colors without tearing down chart
  useEffect(() => {
    const chart = chartRef.current;
    const candleSeries = candleSeriesRef.current;
    const ema50Series = ema50SeriesRef.current;
    const ema200Series = ema200SeriesRef.current;
    if (!chart || !candleSeries || !ema50Series || !ema200Series) return;
    const palette = readThemePalette();
    chart.applyOptions({
      layout: {
        background: { type: ColorType.Solid, color: palette.bg },
        textColor: palette.text,
      },
      grid: {
        vertLines: { color: palette.grid },
        horzLines: { color: palette.grid },
      },
      timeScale: { borderColor: palette.border },
      rightPriceScale: { borderColor: palette.border },
    });
    candleSeries.applyOptions({
      upColor: palette.up,
      downColor: palette.down,
      wickUpColor: palette.up,
      wickDownColor: palette.down,
    });
    ema50Series.applyOptions({ color: palette.ema50 });
    ema200Series.applyOptions({ color: palette.ema200 });
  }, [themeTick]);

  // Update X-axis tick & crosshair time formatters in-place without shifting epochs or tearing down chart
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    chart.applyOptions({
      localization: {
        timeFormatter: (time: Time) =>
          formatChartCrosshairTime(time as number | string, tzMode, activeTimeZone),
      },
      timeScale: {
        tickMarkFormatter: (time: Time, tickMarkType: number) =>
          formatChartTickMark(
            time as number | string,
            tickMarkType,
            tzMode,
            activeTimeZone,
            timeframe,
          ),
      },
    });
  }, [tzMode, activeTimeZone, timeframe]);

  // Sync candles, EMA overlays, price lines (Entry/SL/TP/Channel), and bot signal markers
  useEffect(() => {
    const chart = chartRef.current;
    const candleSeries = candleSeriesRef.current;
    const ema50Series = ema50SeriesRef.current;
    const ema200Series = ema200SeriesRef.current;
    const markers = markersRef.current;
    if (!chart || !candleSeries || !ema50Series || !ema200Series || !markers) return;

    const palette = readThemePalette();
    const datasetKey = `${pair.symbol}:${timeframe}`;
    const prevMeta = datasetMetaRef.current;
    const prevRange = chart.timeScale().getVisibleLogicalRange();

    const formattedCandles = candles.map((c) => ({
      time: c.time as UTCTimestamp,
      open: c.open,
      high: c.high,
      low: c.low,
      close: c.close,
    }));
    candleSeries.setData(formattedCandles);

    ema50Series.setData(overlays.ema50200 ? ema50Data : []);
    ema200Series.setData(overlays.ema50200 ? ema200Data : []);

    // Clear previous price lines
    for (const line of priceLinesRef.current) {
      candleSeries.removePriceLine(line);
    }
    priceLinesRef.current = [];

    const posOvl = activePositionOverlay;
    const isShadowInspect = Boolean(posOvl?.isShadow);
    const activeEntryPx = posOvl?.entry ?? evaluation.entry;
    const activeStopPx = posOvl?.stop ?? evaluation.stop;
    const activeTargetPx = posOvl ? posOvl.target : evaluation.target;
    const riskDist =
      posOvl && Number.isFinite(posOvl.entry) && Number.isFinite(posOvl.stop)
        ? Math.abs(posOvl.entry - posOvl.stop)
        : evaluation.entry !== null && evaluation.stop !== null
          ? Math.abs(evaluation.entry - evaluation.stop)
          : 0;
    const posSign =
      (posOvl?.side ?? evaluation.side) === 'long'
        ? 1
        : (posOvl?.side ?? evaluation.side) === 'short'
          ? -1
          : 0;
    const moneyCcy = posOvl?.currency ?? (pair.market === 'futures' ? 'USDT' : 'USD');

    // Draw subtle colored ENTRY lines for other active orders first (max 4).
    const isLightTheme = document.documentElement.getAttribute('data-theme') === 'light';
    const boundedGhosts = ghostLines.slice(0, 4);
    if (overlays.entryZone && boundedGhosts.length > 0) {
      for (const g of boundedGhosts) {
        if (!Number.isFinite(g.price)) continue;
        const isShadow = g.environment === 'shadow';
        const lineColor = isShadow
          ? isLightTheme
            ? 'rgba(124, 58, 237, 0.78)'
            : 'rgba(167, 139, 250, 0.82)'
          : isLightTheme
            ? 'rgba(2, 132, 199, 0.82)'
            : 'rgba(56, 189, 248, 0.85)';
        priceLinesRef.current.push(
          candleSeries.createPriceLine({
            price: g.price,
            color: lineColor,
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: false,
            title: '',
          }),
        );
      }
    }

    if (overlays.entryZone && activeEntryPx !== null) {
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: activeEntryPx,
          color: isShadowInspect ? (isLightTheme ? '#7c3aed' : '#c4b5fd') : palette.entry,
          lineWidth: 2,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: '',
        }),
      );
    }

    if (overlays.slTp && activeStopPx !== null) {
      const exec = evaluation.execution;
      if (
        exec?.trail_activated &&
        exec.initial_stop != null &&
        Math.abs(exec.initial_stop - activeStopPx) > 1e-9
      ) {
        priceLinesRef.current.push(
          candleSeries.createPriceLine({
            price: exec.initial_stop,
            color: '#64748b',
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            axisLabelVisible: true,
            title: '',
          }),
        );
      }
      const slRiskDist =
        exec?.initial_stop != null && activeEntryPx !== null
          ? Math.abs(activeEntryPx - exec.initial_stop)
          : riskDist;
      const slData = stopLabelData(
        activeStopPx,
        exec?.initial_stop,
        exec?.trail_activated,
        activeEntryPx,
        slRiskDist,
        posSign,
        posOvl?.riskAmount ?? null,
        posOvl?.usdPerPriceUnit ?? null,
        moneyCcy,
        Boolean(posOvl && !posOvl.isShadow),
      );
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: activeStopPx,
          color:
            priceLabelColors[resolveSlSemanticTone(slData.slR)][isLightTheme ? 'light' : 'dark'][0],
          lineWidth: 2,
          lineStyle: isShadowInspect ? LineStyle.Dashed : LineStyle.Solid,
          axisLabelVisible: true,
          title: '',
        }),
      );
    }

    const tpParts = evaluation.execution?.take_profits ?? [];
    for (const part of overlays.slTp ? tpParts.slice(0, -1) : []) {
      if (part.not_opened || part.price == null) continue;
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: part.price,
          color: priceLabelColors.tp1[isLightTheme ? 'light' : 'dark'][0],
          lineWidth: 1,
          lineStyle: LineStyle.Dotted,
          axisLabelVisible: true,
          title: '',
        }),
      );
    }

    if (overlays.slTp && activeTargetPx !== null && !tpParts.at(-1)?.not_opened) {
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: activeTargetPx,
          color: palette.tp,
          lineWidth: 2,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: '',
        }),
      );
    } else if (overlays.slTp && activeTargetPx === null && evaluation.exitChannelLevel !== null) {
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: evaluation.exitChannelLevel,
          color: palette.tp,
          lineWidth: 1,
          lineStyle: LineStyle.Dotted,
          axisLabelVisible: true,
          title: '',
        }),
      );
    }

    if (overlays.structureLevel && evaluation.execution?.nearest_obstacle != null) {
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: evaluation.execution.nearest_obstacle,
          color: priceLabelColors.obstacle[isLightTheme ? 'light' : 'dark'][0],
          lineWidth: 1,
          lineStyle: LineStyle.LargeDashed,
          axisLabelVisible: true,
          title: '',
        }),
      );
    }

    if (overlays.botSignals && formattedCandles.length > 0) {
      const stepSec =
        timeframe === 'D1' ? 86400 : timeframe === 'H4' ? 14400 : timeframe === 'H1' ? 3600 : 900;
      const firstTime = formattedCandles[0].time as number;
      const snapToCandleTime = (ts: number | null | undefined): UTCTimestamp | null => {
        if (typeof ts !== 'number' || !Number.isFinite(ts) || ts <= 0) return null;
        if (ts < firstTime - stepSec) return null;
        if (ts <= firstTime) return formattedCandles[0].time;
        for (let i = formattedCandles.length - 1; i >= 0; i -= 1) {
          if ((formattedCandles[i].time as number) <= ts) {
            return formattedCandles[i].time;
          }
        }
        return formattedCandles[0].time;
      };

      const nextMarkers: SeriesMarker<Time>[] = [];
      for (const g of boundedGhosts) {
        const gTime = snapToCandleTime(g.openedAt);
        if (!gTime) continue;
        const isShadow = g.environment === 'shadow';
        nextMarkers.push({
          time: gTime,
          position: g.side === 'long' ? 'belowBar' : 'aboveBar',
          color: isShadow
            ? isLightTheme
              ? '#7c3aed'
              : '#a78bfa'
            : isLightTheme
              ? '#0284c7'
              : '#38bdf8',
          shape: 'circle',
          text: g.markerLabel,
        });
      }

      const focusTime = snapToCandleTime(focusTimestamp);
      if (focusTime) {
        nextMarkers.push({
          time: focusTime,
          position: evaluation.side === 'long' ? 'belowBar' : 'aboveBar',
          color:
            evaluation.side === 'long'
              ? palette.up
              : evaluation.side === 'short'
                ? palette.down
                : palette.ema50,
          shape:
            evaluation.side === 'long'
              ? 'arrowUp'
              : evaluation.side === 'short'
                ? 'arrowDown'
                : 'circle',
          text: focusMarkerLabel ?? (evaluation.side ? evaluation.side.toUpperCase() : 'TRACE'),
        });
      } else if (evaluation.state === 'ready' && evaluation.side) {
        const last = formattedCandles[formattedCandles.length - 1];
        nextMarkers.push({
          time: last.time,
          position: evaluation.side === 'long' ? 'belowBar' : 'aboveBar',
          color: evaluation.side === 'long' ? palette.up : palette.down,
          shape: evaluation.side === 'long' ? 'arrowUp' : 'arrowDown',
          text: evaluation.side === 'long' ? 'LONG' : 'SHORT',
        });
      }

      nextMarkers.sort((a, b) => (a.time as number) - (b.time as number));
      markers.setMarkers(nextMarkers);
    } else {
      markers.setMarkers([]);
    }

    if (formattedCandles.length > 0) {
      const lastClosed = formattedCandles[formattedCandles.length - 1];
      const lastClosedTime = lastClosed.time as number;
      emaPrefixRef.current = {
        key: datasetKey,
        lastClosedTime,
        prevEma50: ema50Data.length >= 2 ? ema50Data[ema50Data.length - 2].value : null,
        prevEma200: ema200Data.length >= 2 ? ema200Data[ema200Data.length - 2].value : null,
        lastEma50: ema50Data.length >= 1 ? ema50Data[ema50Data.length - 1].value : null,
        lastEma200: ema200Data.length >= 1 ? ema200Data[ema200Data.length - 1].value : null,
      };
      const existingLive = formingBarRef.current;
      if (
        existingLive &&
        existingLive.key === datasetKey &&
        existingLive.bar.time >= lastClosedTime
      ) {
        const b = existingLive.bar;
        candleSeries.update({
          time: b.time as UTCTimestamp,
          open: b.open,
          high: b.high,
          low: b.low,
          close: b.close,
        });
      } else {
        formingBarRef.current = {
          key: datasetKey,
          bar: {
            time: lastClosedTime,
            open: lastClosed.open,
            high: lastClosed.high,
            low: lastClosed.low,
            close: lastClosed.close,
          },
        };
      }

      const nextFirstTime = formattedCandles[0].time as number;
      if (prevMeta.key !== datasetKey || prevMeta.count === 0) {
        const visible = Math.min(140, Math.max(40, formattedCandles.length));
        const rightPaddingBars = Math.max(14, Math.round(visible * 0.12));
        chart.timeScale().setVisibleLogicalRange({
          from: (formattedCandles.length - visible) as Logical,
          to: (formattedCandles.length + rightPaddingBars) as Logical,
        });
      } else if (prevMeta.firstTime !== null && nextFirstTime < prevMeta.firstTime) {
        const foundIdx = formattedCandles.findIndex(
          (c) => (c.time as number) === prevMeta.firstTime,
        );
        const prepended =
          foundIdx > 0 ? foundIdx : Math.max(0, formattedCandles.length - prevMeta.count);
        if (prevRange && prepended > 0) {
          const shiftedFrom = prevRange.from + prepended;
          const shiftedTo = prevRange.to + prepended;
          chart.timeScale().setVisibleLogicalRange({
            from: shiftedFrom as Logical,
            to: shiftedTo as Logical,
          });
          if (shiftedFrom < 20 && hasMoreRef.current && !loadingMoreRef.current) {
            requestAnimationFrame(() => onLoadMoreRef.current?.());
          }
        }
      }
      const activeLive = formingBarRef.current;
      datasetMetaRef.current = {
        key: datasetKey,
        firstTime: nextFirstTime,
        count:
          formattedCandles.length + (activeLive && activeLive.bar.time > lastClosedTime ? 1 : 0),
      };
      requestAnimationFrame(() => setCoordTick((t) => t + 1));
    } else {
      formingBarRef.current = null;
      emaPrefixRef.current = null;
      datasetMetaRef.current = { key: datasetKey, firstTime: null, count: 0 };
    }
  }, [
    activePositionOverlay,
    candles,
    ema50Data,
    ema200Data,
    evaluation,
    focusMarkerLabel,
    focusTimestamp,
    ghostLines,
    overlays,
    pair.decimals,
    pair.symbol,
    timeframe,
  ]);

  // Incrementally update live forming candlestick without re-setting full series
  useEffect(() => {
    const candleSeries = candleSeriesRef.current;
    const ema50Series = ema50SeriesRef.current;
    const ema200Series = ema200SeriesRef.current;
    if (!candleSeries || candles.length === 0 || !liveTick || liveTick.symbol !== pair.symbol) {
      return;
    }

    const upstreamBar = liveTick.formingCandles[timeframe];
    const hasQuote = typeof liveTick.price === 'number' && typeof liveTick.time === 'number';
    if (!upstreamBar && !hasQuote) return;

    const stepSec =
      timeframe === 'D1' ? 86400 : timeframe === 'H4' ? 14400 : timeframe === 'H1' ? 3600 : 900;
    const bucketTime =
      upstreamBar?.time ?? Math.floor((liveTick.time as number) / stepSec) * stepSec;
    const datasetKey = `${pair.symbol}:${timeframe}`;
    const lastDbTime = candles[candles.length - 1].time;
    const currentForming =
      formingBarRef.current && formingBarRef.current.key === datasetKey
        ? formingBarRef.current.bar
        : null;
    const lastSeriesTime = Math.max(lastDbTime, currentForming ? currentForming.time : 0);

    // Lightweight Charts throws if update() receives an older timestamp than the latest bar
    if (bucketTime < lastSeriesTime) return;

    const tickPx = typeof liveTick.price === 'number' ? liveTick.price : upstreamBar!.close;
    const existingSameBucket =
      currentForming && currentForming.time === bucketTime
        ? currentForming
        : lastDbTime === bucketTime
          ? candles[candles.length - 1]
          : null;

    let nextBar: LiveFormingCandle;
    if (existingSameBucket) {
      const hasDbSameBucket = lastDbTime === bucketTime;
      nextBar = {
        time: bucketTime,
        open: !hasDbSameBucket && upstreamBar ? upstreamBar.open : existingSameBucket.open,
        high: Math.max(existingSameBucket.high, tickPx, upstreamBar ? upstreamBar.high : -Infinity),
        low: Math.min(existingSameBucket.low, tickPx, upstreamBar ? upstreamBar.low : Infinity),
        close: tickPx,
      };
    } else {
      const openPx = upstreamBar
        ? upstreamBar.open
        : (currentForming?.close ?? candles[candles.length - 1].close);
      nextBar = {
        time: bucketTime,
        open: openPx,
        high: Math.max(openPx, tickPx, upstreamBar ? upstreamBar.high : -Infinity),
        low: Math.min(openPx, tickPx, upstreamBar ? upstreamBar.low : Infinity),
        close: tickPx,
      };
      if (datasetMetaRef.current.key === datasetKey) {
        datasetMetaRef.current.count += 1;
      }
    }

    formingBarRef.current = { key: datasetKey, bar: nextBar };
    candleSeries.update({
      time: nextBar.time as UTCTimestamp,
      open: nextBar.open,
      high: nextBar.high,
      low: nextBar.low,
      close: nextBar.close,
    });

    const emaMeta = emaPrefixRef.current;
    if (overlays.ema50200 && emaMeta && emaMeta.key === datasetKey) {
      const base50 =
        nextBar.time === emaMeta.lastClosedTime ? emaMeta.prevEma50 : emaMeta.lastEma50;
      const base200 =
        nextBar.time === emaMeta.lastClosedTime ? emaMeta.prevEma200 : emaMeta.lastEma200;
      if (ema50Series && base50 !== null) {
        const k50 = 2 / 51;
        ema50Series.update({
          time: nextBar.time as UTCTimestamp,
          value: nextBar.close * k50 + base50 * (1 - k50),
        });
      }
      if (ema200Series && base200 !== null) {
        const k200 = 2 / 201;
        ema200Series.update({
          time: nextBar.time as UTCTimestamp,
          value: nextBar.close * k200 + base200 * (1 - k200),
        });
      }
    }

    onLiveBarUpdateRef.current?.(nextBar);
    setCoordTick((t) => t + 1);
  }, [candles, liveTick, overlays.ema50200, pair.symbol, timeframe]);

  const clusteredTags = useMemo(() => {
    void coordTick;
    const series = candleSeriesRef.current;
    const height = containerRef.current?.clientHeight ?? 0;
    if (!overlays.entryZone || !series || height <= 40 || openPositions.length === 0) {
      return [];
    }
    const rawTags = openPositions
      .map((ord) => {
        if (typeof ord.entry !== 'number' || !Number.isFinite(ord.entry)) return null;
        const y = series.priceToCoordinate(ord.entry);
        if (y === null || !Number.isFinite(y)) return null;
        return {
          id: ord.id,
          y: Number(y),
          metrics: computeLiveOrderMetrics(ord, pair, liveTick, accountMode),
        };
      })
      .filter((t): t is NonNullable<typeof t> => t !== null);
    return clusterEntryTags(rawTags, height, 42);
  }, [accountMode, coordTick, liveTick, openPositions, overlays.entryZone, pair]);

  const priceTags = useMemo(() => {
    void coordTick;
    const series = candleSeriesRef.current;
    if (!series) return [];
    const items: PriceLevelTag[] = [];
    const add = (
      id: string,
      price: number | null | undefined,
      title: string,
      tone: PriceLevelTag['tone'],
      priority: number,
      metric?: string,
    ) => {
      if (price == null || !Number.isFinite(price)) return;
      const y = series.priceToCoordinate(price);
      if (y !== null && Number.isFinite(y))
        items.push({
          id,
          trueY: Number(y),
          height: metric ? 36 : 22,
          title,
          tone,
          priority,
          metric,
        });
    };
    const pos = activePositionOverlay;
    const isShadowPos = Boolean(pos?.isShadow);
    const exec = evaluation.execution;
    const entry = pos?.entry ?? evaluation.entry;
    const stop = pos?.stop ?? evaluation.stop;
    const target = pos ? pos.target : evaluation.target;
    const sign =
      (pos?.side ?? evaluation.side) === 'long'
        ? 1
        : (pos?.side ?? evaluation.side) === 'short'
          ? -1
          : 0;
    const risk =
      entry != null && exec?.initial_stop != null
        ? Math.abs(entry - exec.initial_stop)
        : entry != null && stop != null
          ? Math.abs(entry - stop)
          : 0;
    const currency = pos?.currency ?? (pair.market === 'futures' ? 'USDT' : 'USD');
    if (overlays.entryZone)
      ghostLines
        .slice(0, 4)
        .forEach((ghost, index) =>
          add(
            `ghost-${index}`,
            ghost.price,
            ghost.label,
            ghost.environment === 'shadow' ? 'shadow' : 'ghost',
            20,
          ),
        );
    if (overlays.entryZone) {
      add(
        'entry',
        entry,
        isShadowPos
          ? `▸ SHADOW ENTRY${sign ? ` · ${sign > 0 ? 'LONG' : 'SHORT'}` : ''}`
          : `▸ ENTRY${sign ? ` · ${sign > 0 ? 'LONG' : 'SHORT'}` : ''}`,
        isShadowPos ? 'shadow' : 'entry',
        90,
      );
    }
    if (overlays.slTp && stop != null) {
      const data = stopLabelData(
        stop,
        exec?.initial_stop,
        exec?.trail_activated,
        entry,
        risk,
        sign,
        pos?.riskAmount ?? null,
        pos?.usdPerPriceUnit ?? null,
        currency,
        Boolean(pos && !pos.isShadow),
      );
      const tone = resolveSlSemanticTone(data.slR);
      add(
        'sl',
        stop,
        isShadowPos
          ? '▼ SHADOW SL'
          : `${tone === 'profit' ? '▣' : tone === 'breakeven' ? '◆' : '▼'} ${exec?.trail_activated ? 'SL SWING' : 'SL'}${tone === 'breakeven' ? ' · BE' : ''}`,
        isShadowPos ? 'shadow' : tone,
        100,
        data.suffix.trim() || undefined,
      );
      if (
        exec?.trail_activated &&
        exec.initial_stop != null &&
        Math.abs(exec.initial_stop - stop) > 1e-9
      )
        add('original', exec.initial_stop, '○ SL GỐC', 'original', 40);
    }
    const tpParts = exec?.take_profits ?? [];
    const metricParts = tpParts.map((part, index) => index === tpParts.length - 1 && target != null ? { ...part, price: target } : part);
    const metrics = takeProfitMetrics(metricParts, entry, risk, sign, pos && !isShadowPos ? pos.riskAmount : null);
    const tpMetric = (metric: { r: number | null; money: number | null }) => metric.r == null ? undefined
      : `${metric.r > 0 ? '+' : ''}${metric.r.toFixed(2)}R${metric.money != null ? ` · ${formatAccountMoney(metric.money, currency, { signed: true })}` : ''}`;
    if (overlays.slTp && !isShadowPos) for (const [index, part] of tpParts.slice(0, -1).entries()) {
      if (part.not_opened) continue;
      add(`tp-${part.name}`, part.price, `${part.done ? '✓' : '◐'} ${part.label} · ${(part.fraction * 100).toFixed(0)}%`, 'tp1', 70, tpMetric(metrics[index]));
    }
    const finalPart = tpParts.at(-1);
    if (overlays.slTp && target != null && !finalPart?.not_opened) {
      const fallback = { name: 'main', label: 'TP', price: target, fraction: 1, r: null, done: false, not_opened: false };
      const metric = tpMetric(finalPart ? metrics[metrics.length - 1] : takeProfitMetrics([fallback], entry, risk, sign, pos && !isShadowPos ? pos.riskAmount : null)[0]);
      add(
        'tp',
        target,
        isShadowPos
          ? '◎ SHADOW TP (KHÔNG VÀO TIỀN)'
          : `${finalPart?.done ? '✓' : '◎'} ${exec?.tp_source === 'structure' ? 'TP CẢN' : exec?.tp_source === 'fallback_2r' ? 'TP 2R' : 'TP'}`,
        isShadowPos ? 'shadow' : 'tp',
        80,
        metric,
      );
    } else if (overlays.slTp && target == null)
      add(
        'channel',
        evaluation.exitChannelLevel,
        evaluation.exitChannelLabel ?? 'TP Kênh 10',
        isShadowPos ? 'shadow' : 'tp',
        80,
      );
    if (overlays.structureLevel && exec?.nearest_obstacle != null)
      add(
        'obstacle',
        exec.nearest_obstacle,
        `═ CẢN H4/D1${exec.room_to_run_r != null ? ` | ${exec.room_to_run_r.toFixed(2)}R` : ''}`,
        'obstacle',
        60,
      );
    return items;
  }, [coordTick, activePositionOverlay, evaluation, overlays, pair, ghostLines]);

  const fibZoneData = useMemo(
    () =>
      layers.fibZone || layers.confluenceZone ? computeFibZone(candles, evaluation.side) : null,
    [candles, evaluation.side, layers.confluenceZone, layers.fibZone],
  );

  const keyPivotLevels = useMemo(
    () =>
      layers.keyLevel
        ? computeKeyPivotLevels(candles, evaluation.execution?.nearest_obstacle, pair.decimals)
        : [],
    [candles, evaluation.execution?.nearest_obstacle, layers.keyLevel, pair.decimals],
  );

  const swingPivots = useMemo(
    () => (layers.swingMarkers ? computeSwingPivots(candles, 3, 3, 10) : []),
    [candles, layers.swingMarkers],
  );

  const confluenceZoneData = useMemo(
    () => (layers.confluenceZone ? computeConfluenceZone(candles, fibZoneData, ema50Data) : null),
    [candles, ema50Data, fibZoneData, layers.confluenceZone],
  );

  const atrBandData = useMemo(
    () => (layers.atrBand ? computeAtrBand(candles, 14, 20, 1.5) : []),
    [candles, layers.atrBand],
  );

  const bbSqueezeSpans = useMemo(
    () => (layers.bbSqueeze ? computeBbSqueezeSpans(candles, 20, 2.0) : []),
    [candles, layers.bbSqueeze],
  );

  const setupQuality = useMemo(
    () => extractSetupQuality(evaluation.features),
    [evaluation.features],
  );

  const signalAnchor = useMemo(() => {
    if (candles.length === 0) return null;
    const stepSec =
      timeframe === 'D1' ? 86400 : timeframe === 'H4' ? 14400 : timeframe === 'H1' ? 3600 : 900;
    const firstTime = candles[0].time;
    const snapTs = (ts: number | null | undefined): number | null => {
      if (typeof ts !== 'number' || !Number.isFinite(ts) || ts <= 0) return null;
      if (ts < firstTime - stepSec) return null;
      for (let i = candles.length - 1; i >= 0; i -= 1) {
        if (candles[i].time <= ts) return candles[i].time;
      }
      return candles[0].time;
    };
    const snapped = snapTs(focusTimestamp);
    if (snapped !== null) {
      const c = candles.find((bar) => bar.time === snapped) ?? candles[candles.length - 1];
      return {
        time: snapped,
        price: activePositionOverlay?.entry ?? evaluation.entry ?? c.low,
        low: c.low,
        high: c.high,
        label: focusMarkerLabel ?? (evaluation.side ? evaluation.side.toUpperCase() : 'SIGNAL'),
      };
    }
    if (evaluation.state === 'ready' && evaluation.side) {
      const last = candles[candles.length - 1];
      return {
        time: last.time,
        price: activePositionOverlay?.entry ?? evaluation.entry ?? last.low,
        low: last.low,
        high: last.high,
        label: evaluation.side === 'long' ? 'LONG' : 'SHORT',
      };
    }
    return null;
  }, [
    activePositionOverlay?.entry,
    candles,
    evaluation.entry,
    evaluation.side,
    evaluation.state,
    focusMarkerLabel,
    focusTimestamp,
    timeframe,
  ]);

  signalAnchorTimeRef.current = signalAnchor?.time ?? null;

  const projectedOverlays = useMemo(() => {
    void coordTick;
    const chart = chartRef.current;
    const series = candleSeriesRef.current;
    const el = containerRef.current;
    if (!chart || !series || !el) return null;
    const width = el.clientWidth;
    const height = el.clientHeight;
    if (width <= 80 || height <= 40) return null;

    const plotRight = Math.max(80, width - 72);
    const ts = chart.timeScale();
    const toX = (t: number) => {
      const x = ts.timeToCoordinate(t as UTCTimestamp);
      return x !== null && Number.isFinite(x) ? Number(x) : null;
    };
    const toY = (p: number) => {
      const y = series.priceToCoordinate(p);
      return y !== null && Number.isFinite(y) ? Number(y) : null;
    };

    // 1. ATR Band
    let atrUpperPts = '';
    let atrLowerPts = '';
    let atrPolyPts = '';
    if (layers.atrBand && atrBandData.length > 1) {
      const ups: string[] = [];
      const lows: string[] = [];
      const lowsRev: string[] = [];
      for (const pt of atrBandData) {
        const x = toX(pt.time);
        const yu = toY(pt.upper);
        const yl = toY(pt.lower);
        if (x === null || yu === null || yl === null) continue;
        const xs = x.toFixed(1);
        ups.push(`${xs},${yu.toFixed(1)}`);
        lows.push(`${xs},${yl.toFixed(1)}`);
        lowsRev.unshift(`${xs},${yl.toFixed(1)}`);
      }
      if (ups.length > 1) {
        atrUpperPts = ups.join(' ');
        atrLowerPts = lows.join(' ');
        atrPolyPts = [...ups, ...lowsRev].join(' ');
      }
    }

    // 2. BB Squeeze bands
    const bbRects = layers.bbSqueeze
      ? bbSqueezeSpans
          .map((span) => {
            const x0 = toX(span.startTime);
            const x1 = toX(span.endTime);
            if (x0 === null && x1 === null) return null;
            const left = Math.max(0, (x0 ?? 0) - 6);
            const right = Math.min(plotRight, (x1 ?? plotRight) + 6);
            if (right <= left) return null;
            return {
              x: left,
              w: right - left,
              label: `BB Squeeze · ${span.barCount}n (${(span.minBandwidth * 100).toFixed(2)}%)`,
            };
          })
          .filter((r): r is NonNullable<typeof r> => r !== null)
      : [];

    // 3. Fib Zone
    let fibRect: {
      x: number;
      y: number;
      w: number;
      h: number;
      y50: number;
      y618: number;
      label: string;
    } | null = null;
    if (layers.fibZone && fibZoneData) {
      const y50 = toY(fibZoneData.fib50);
      const y618 = toY(fibZoneData.fib618);
      if (y50 !== null && y618 !== null) {
        const xStart = Math.max(0, toX(fibZoneData.startTime) ?? 20);
        const top = Math.min(y50, y618);
        const h = Math.max(4, Math.abs(y618 - y50));
        if (xStart < plotRight) {
          fibRect = {
            x: xStart,
            y: top,
            w: plotRight - xStart,
            h,
            y50,
            y618,
            label: `Fib 0.50–0.618 (${formatPairPrice(Math.min(fibZoneData.fib50, fibZoneData.fib618), pair.decimals)}–${formatPairPrice(Math.max(fibZoneData.fib50, fibZoneData.fib618), pair.decimals)})`,
          };
        }
      }
    }

    // 4. Key Levels
    const keyLines = layers.keyLevel
      ? keyPivotLevels
          .map((lvl) => {
            const y = toY(lvl.price);
            if (y === null || y < 8 || y > height - 26) return null;
            return { y, label: lvl.label, kind: lvl.kind };
          })
          .filter((l): l is NonNullable<typeof l> => l !== null)
      : [];

    // 5. Confluence Zone
    let confRect: { x: number; y: number; w: number; h: number; label: string } | null = null;
    if (layers.confluenceZone && confluenceZoneData) {
      const yTop = toY(confluenceZoneData.topPrice);
      const yBot = toY(confluenceZoneData.bottomPrice);
      const x0 = toX(confluenceZoneData.startTime);
      const x1 = toX(confluenceZoneData.endTime);
      if (yTop !== null && yBot !== null && (x0 !== null || x1 !== null)) {
        const left = Math.max(0, (x0 ?? 20) - 8);
        const right = Math.min(plotRight, (x1 ?? plotRight) + 8);
        if (right > left + 6) {
          confRect = {
            x: left,
            y: Math.min(yTop, yBot),
            w: right - left,
            h: Math.max(10, Math.abs(yBot - yTop)),
            label: confluenceZoneData.label,
          };
        }
      }
    }

    // 6. Trail Activate Level
    const exec = evaluation.execution;
    const activeEntryPx = activePositionOverlay?.entry ?? evaluation.entry;
    const activeStopPx = activePositionOverlay?.stop ?? evaluation.stop;
    const posSign =
      (activePositionOverlay?.side ?? evaluation.side) === 'long'
        ? 1
        : (activePositionOverlay?.side ?? evaluation.side) === 'short'
          ? -1
          : 0;
    const riskDist =
      activeEntryPx !== null && activeStopPx !== null
        ? Math.abs(activeEntryPx - activeStopPx)
        : (exec?.risk_dist ?? 0);
    let trailLine: { xStart: number; y: number; label: string } | null = null;
    if (layers.trailActivate && activeEntryPx !== null && riskDist > 0 && posSign !== 0) {
      const trailR = exec?.trail_activate_r ?? 1.5;
      const trailPrice = activeEntryPx + posSign * trailR * riskDist;
      const yTrail = toY(trailPrice);
      if (yTrail !== null && yTrail > 8 && yTrail < height - 26) {
        const xStart = Math.max(
          0,
          Math.min(
            plotRight - 80,
            (signalAnchor ? toX(signalAnchor.time) : null) ?? plotRight * 0.45,
          ),
        );
        trailLine = {
          xStart,
          y: yTrail,
          label: `Trail Activate +${trailR.toFixed(1)}R · ${formatPairPrice(trailPrice, pair.decimals)}`,
        };
      }
    }

    // 7. Room-to-Run Zone
    let rtrCorridor: { x: number; w: number; yEntry: number; yObs: number; label: string } | null =
      null;
    if (layers.roomToRun && activeEntryPx !== null) {
      const obstaclePx = exec?.nearest_obstacle ?? evaluation.target;
      if (obstaclePx !== null && Number.isFinite(obstaclePx)) {
        const yEntry = toY(activeEntryPx);
        const yObs = toY(obstaclePx);
        if (
          yEntry !== null &&
          yObs !== null &&
          Math.abs(yEntry - yObs) > 8 &&
          Math.max(yEntry, yObs) >= 8 &&
          Math.min(yEntry, yObs) <= height - 26
        ) {
          const corridorW = 10;
          const x = Math.max(12, plotRight - (width < 520 ? 150 : 200) - 34);
          const rVal =
            exec?.room_to_run_r ??
            (riskDist > 0 ? Math.abs(obstaclePx - activeEntryPx) / riskDist : null);
          rtrCorridor = {
            x,
            w: corridorW,
            yEntry,
            yObs,
            label: rVal !== null ? `RTR ${rVal.toFixed(2)}R` : 'RTR',
          };
        }
      }
    }

    // 8. Swing High/Low markers
    const swingDots = layers.swingMarkers
      ? swingPivots
          .map((p) => {
            const x = toX(p.time);
            const y = toY(p.price);
            if (x === null || y === null || x < 10 || x > plotRight - 10) return null;
            return {
              x,
              y,
              type: p.type,
              label: `${p.type === 'high' ? 'SH' : 'SL'} ${formatPairPrice(p.price, pair.decimals)}`,
            };
          })
          .filter((d): d is NonNullable<typeof d> => d !== null)
      : [];

    // 9. Signal marker & Q Score annotation coordinates
    let markerCoord: { x: number; y: number } | null = null;
    if (signalAnchor) {
      const mx = toX(signalAnchor.time);
      const my = toY(evaluation.side === 'short' ? signalAnchor.high : signalAnchor.low);
      if (mx !== null && my !== null && mx >= 12 && mx <= plotRight - 12) {
        markerCoord = {
          x: mx,
          y: evaluation.side === 'short' ? Math.max(24, my - 28) : Math.min(height - 46, my + 24),
        };
      }
    }

    return {
      width,
      height,
      plotRight,
      atrUpperPts,
      atrLowerPts,
      atrPolyPts,
      bbRects,
      fibRect,
      keyLines,
      confRect,
      trailLine,
      rtrCorridor,
      swingDots,
      markerCoord,
    };
  }, [
    activePositionOverlay?.entry,
    activePositionOverlay?.side,
    activePositionOverlay?.stop,
    atrBandData,
    bbSqueezeSpans,
    confluenceZoneData,
    coordTick,
    evaluation.entry,
    evaluation.execution,
    evaluation.side,
    evaluation.stop,
    evaluation.target,
    fibZoneData,
    keyPivotLevels,
    layers,
    pair.decimals,
    signalAnchor,
    swingPivots,
  ]);

  useEffect(() => {
    const corridor = projectedOverlays?.rtrCorridor;
    if (!corridor || !projectedOverlays) return;
    let frame = 0;
    const update = () => {
      const chart = containerRef.current;
      const chip = rtrChipRef.current;
      if (chart && chip) {
        const rect = chart.getBoundingClientRect();
        const obstacles = Array.from(
          chart.parentElement?.querySelectorAll(
            '[data-price-label], [aria-label="Thẻ vị thế trên biểu đồ"] button, [aria-label="Bảng điều khiển lớp biểu đồ"]',
          ) ?? [],
        )
          .map((element) => element.getBoundingClientRect())
          .filter((item) => item.width > 0 && item.height > 0)
          .map((item) => ({
            x: item.left - rect.left,
            y: item.top - rect.top,
            width: item.width,
            height: item.height,
          }));
        const anchor = {
          x: Math.max(0, corridor.x - 78),
          y: Math.max(
            0,
            Math.abs(corridor.yEntry - corridor.yObs) < 22
              ? Math.min(corridor.yEntry, corridor.yObs) - 21
              : (corridor.yEntry + corridor.yObs) / 2 - 9,
          ),
        };
        const point = placeChartChip(
          anchor,
          { width: projectedOverlays.plotRight - 4, height: projectedOverlays.height - 26 },
          obstacles,
        );
        const position = point ?? anchor;
        chip.setAttribute('transform', `translate(${position.x}, ${position.y})`);
        chip.style.visibility = 'visible';
      }
      frame = requestAnimationFrame(update);
    };
    frame = requestAnimationFrame(update);
    return () => cancelAnimationFrame(frame);
  }, [projectedOverlays]);

  return (
    <div className="relative z-0 w-full">
      <div
        ref={containerRef}
        className={`w-full overflow-hidden rounded-lg border border-border-subtle bg-canvas transition-[height] duration-200 ${resolvedHeight}`}
        aria-label={`Biểu đồ nến ${pair.display}`}
      />
      {projectedOverlays && (
        <ChartPriceLabelRail
          items={priceTags}
          width={projectedOverlays.width}
          height={projectedOverlays.height}
          plotRight={projectedOverlays.plotRight}
          light={document.documentElement.getAttribute('data-theme') === 'light'}
        />
      )}
      {projectedOverlays && (
        <svg
          className="pointer-events-none absolute inset-0 z-[5] h-full w-full overflow-hidden"
          viewBox={`0 0 ${projectedOverlays.width} ${projectedOverlays.height}`}
          aria-hidden="true"
        >
          <defs>
            <linearGradient id="rtrBearToBullGrad" x1="0" y1="1" x2="0" y2="0">
              <stop offset="0%" stopColor="rgba(251, 113, 133, 0.18)" />
              <stop offset="100%" stopColor="rgba(52, 211, 153, 0.24)" />
            </linearGradient>
          </defs>

          {/* 1. BB Squeeze vertical bands */}
          {projectedOverlays.bbRects.map((b, idx) => (
            <g key={`bb-${idx}`}>
              <rect
                x={b.x}
                y={8}
                width={b.w}
                height={Math.max(20, projectedOverlays.height - 34)}
                rx={4}
                fill="rgba(167, 139, 250, 0.14)"
                stroke="#a78bfa"
                strokeWidth={1}
                strokeDasharray="4 3"
              />
              <rect
                x={b.x + 4}
                y={14}
                width={Math.min(200, b.label.length * 6.2 + 14)}
                height={18}
                rx={4}
                fill="#1e1338"
                stroke="#a78bfa"
                strokeWidth={1}
                opacity={0.94}
              />
              <text
                x={b.x + 11}
                y={26}
                fill="#ddd6fe"
                fontFamily="JetBrains Mono, monospace"
                fontSize={10}
                fontWeight={700}
              >
                {b.label}
              </text>
            </g>
          ))}

          {/* 2. ATR Band (±1.5 ATR around EMA20) */}
          {projectedOverlays.atrPolyPts && (
            <g>
              <polygon points={projectedOverlays.atrPolyPts} fill="rgba(56, 189, 248, 0.08)" />
              <polyline
                points={projectedOverlays.atrUpperPts}
                fill="none"
                stroke="#38bdf8"
                strokeWidth={1.2}
                strokeDasharray="4 3"
                opacity={0.68}
              />
              <polyline
                points={projectedOverlays.atrLowerPts}
                fill="none"
                stroke="#38bdf8"
                strokeWidth={1.2}
                strokeDasharray="4 3"
                opacity={0.68}
              />
            </g>
          )}

          {/* 3. Fib Zone (0.50–0.618, info/20%) */}
          {projectedOverlays.fibRect &&
            (() => {
              const fibPillW = Math.ceil(projectedOverlays.fibRect.label.length * 6.2 + 16);
              const fibPillX = Math.max(
                8,
                Math.min(
                  projectedOverlays.fibRect.x + 8,
                  projectedOverlays.plotRight - fibPillW - 6,
                ),
              );
              const fibPillY = projectedOverlays.fibRect.y + projectedOverlays.fibRect.h / 2 - 9;
              return (
                <g>
                  <title>{projectedOverlays.fibRect.label}</title>
                  <rect
                    x={projectedOverlays.fibRect.x}
                    y={projectedOverlays.fibRect.y}
                    width={projectedOverlays.fibRect.w}
                    height={projectedOverlays.fibRect.h}
                    fill="rgba(56, 189, 248, 0.20)"
                  />
                  <line
                    x1={projectedOverlays.fibRect.x}
                    y1={projectedOverlays.fibRect.y50}
                    x2={projectedOverlays.plotRight}
                    y2={projectedOverlays.fibRect.y50}
                    stroke="#38bdf8"
                    strokeWidth={1.2}
                    strokeDasharray="5 3"
                    opacity={0.85}
                  />
                  <line
                    x1={projectedOverlays.fibRect.x}
                    y1={projectedOverlays.fibRect.y618}
                    x2={projectedOverlays.plotRight}
                    y2={projectedOverlays.fibRect.y618}
                    stroke="#38bdf8"
                    strokeWidth={1.2}
                    strokeDasharray="5 3"
                    opacity={0.85}
                  />
                  <rect
                    x={fibPillX}
                    y={fibPillY}
                    width={fibPillW}
                    height={18}
                    rx={4}
                    fill="#082f49"
                    stroke="#16496e"
                    strokeWidth={1}
                    opacity={0.95}
                  />
                  <text
                    x={fibPillX + 7}
                    y={fibPillY + 12.5}
                    fill="#7dd3fc"
                    fontFamily="JetBrains Mono, monospace"
                    fontSize={10}
                    fontWeight={700}
                  >
                    {projectedOverlays.fibRect.label}
                  </text>
                </g>
              );
            })()}

          {/* 4. Confluence Zone (violet/15%) */}
          {projectedOverlays.confRect &&
            (() => {
              const confPillW = Math.ceil(projectedOverlays.confRect.label.length * 6.2 + 16);
              const confPillX = Math.max(
                8,
                Math.min(
                  projectedOverlays.confRect.x + 6,
                  projectedOverlays.plotRight - confPillW - 6,
                ),
              );
              const confPillY = Math.max(8, projectedOverlays.confRect.y - 22);
              return (
                <g>
                  <title>{projectedOverlays.confRect.label}</title>
                  <rect
                    x={projectedOverlays.confRect.x}
                    y={projectedOverlays.confRect.y}
                    width={projectedOverlays.confRect.w}
                    height={projectedOverlays.confRect.h}
                    rx={5}
                    fill="rgba(167, 139, 250, 0.15)"
                    stroke="#a78bfa"
                    strokeWidth={1.4}
                    strokeDasharray="4 2"
                  />
                  <rect
                    x={confPillX}
                    y={confPillY}
                    width={confPillW}
                    height={18}
                    rx={4}
                    fill="#1e1338"
                    stroke="#a78bfa"
                    strokeWidth={1}
                    opacity={0.96}
                  />
                  <text
                    x={confPillX + 7}
                    y={confPillY + 12.5}
                    fill="#ede9fe"
                    fontFamily="JetBrains Mono, monospace"
                    fontSize={10}
                    fontWeight={700}
                  >
                    {projectedOverlays.confRect.label}
                  </text>
                </g>
              );
            })()}

          {/* 5. Key Level / Structure Pivot (warn dashed) */}
          {projectedOverlays.keyLines.map((lvl, idx) => (
            <g key={`key-${idx}`}>
              <line
                x1={8}
                y1={lvl.y}
                x2={projectedOverlays.plotRight}
                y2={lvl.y}
                stroke={lvl.kind === 'obstacle' ? '#a78bfa' : '#fbbf24'}
                strokeWidth={1.3}
                strokeDasharray="7 4"
                opacity={0.9}
              />
              <rect
                x={12}
                y={lvl.y - 9}
                width={Math.min(230, lvl.label.length * 6.2 + 14)}
                height={18}
                rx={4}
                fill="#451a03"
                stroke="#5a3c0c"
                strokeWidth={1}
                opacity={0.95}
              />
              <text
                x={19}
                y={lvl.y + 3.5}
                fill="#fde68a"
                fontFamily="JetBrains Mono, monospace"
                fontSize={10}
                fontWeight={700}
              >
                {lvl.label}
              </text>
            </g>
          ))}

          {/* 6. Room-to-Run Zone (gradient bear -> bull) */}
          {projectedOverlays.rtrCorridor && (
            <g>
              <rect
                x={projectedOverlays.rtrCorridor.x}
                y={Math.min(
                  projectedOverlays.rtrCorridor.yEntry,
                  projectedOverlays.rtrCorridor.yObs,
                )}
                width={projectedOverlays.rtrCorridor.w}
                height={Math.abs(
                  projectedOverlays.rtrCorridor.yEntry - projectedOverlays.rtrCorridor.yObs,
                )}
                rx={4}
                fill="url(#rtrBearToBullGrad)"
                stroke="#10b981"
                strokeWidth={1.1}
                strokeDasharray="3 3"
              />
              <g ref={rtrChipRef} data-rtr-chip style={{ visibility: 'hidden' }}>
                <rect
                  x={0}
                  y={0}
                  width={74}
                  height={18}
                  rx={4}
                  fill="#022c22"
                  stroke="#17523b"
                  strokeWidth={1}
                  opacity={0.96}
                />
                <text
                  x={37}
                  y={12.5}
                  textAnchor="middle"
                  fill="#6ee7b7"
                  fontFamily="JetBrains Mono, monospace"
                  fontSize={10}
                  fontWeight={700}
                >
                  {projectedOverlays.rtrCorridor.label}
                </text>
              </g>
            </g>
          )}

          {/* 7. Trail Activate Level (info dashed) */}
          {projectedOverlays.trailLine && (
            <g>
              <line
                x1={projectedOverlays.trailLine.xStart}
                y1={projectedOverlays.trailLine.y}
                x2={projectedOverlays.plotRight}
                y2={projectedOverlays.trailLine.y}
                stroke="#38bdf8"
                strokeWidth={1.5}
                strokeDasharray="6 3"
              />
              <circle
                cx={projectedOverlays.trailLine.xStart}
                cy={projectedOverlays.trailLine.y}
                r={3.5}
                fill="#38bdf8"
              />
              <rect
                x={Math.max(8, projectedOverlays.trailLine.xStart - 178)}
                y={projectedOverlays.trailLine.y - 9}
                width={172}
                height={18}
                rx={4}
                fill="#082f49"
                stroke="#16496e"
                strokeWidth={1}
                opacity={0.96}
              />
              <text
                x={Math.max(8, projectedOverlays.trailLine.xStart - 178) + 86}
                y={projectedOverlays.trailLine.y + 3.5}
                textAnchor="middle"
                fill="#7dd3fc"
                fontFamily="JetBrains Mono, monospace"
                fontSize={10}
                fontWeight={700}
              >
                {projectedOverlays.trailLine.label}
              </text>
            </g>
          )}

          {/* 8. Swing High / Low Triangle Markers */}
          {projectedOverlays.swingDots.map((sw, idx) =>
            sw.type === 'high' ? (
              <g key={`sw-${idx}`}>
                <polygon
                  points={`${sw.x},${sw.y - 4} ${sw.x - 4.5},${sw.y - 12} ${sw.x + 4.5},${sw.y - 12}`}
                  fill="#fb7185"
                />
                <text
                  x={sw.x}
                  y={sw.y - 15}
                  textAnchor="middle"
                  fill="#fda4af"
                  fontFamily="JetBrains Mono, monospace"
                  fontSize={9}
                  fontWeight={700}
                >
                  {sw.label}
                </text>
              </g>
            ) : (
              <g key={`sw-${idx}`}>
                <polygon
                  points={`${sw.x},${sw.y + 4} ${sw.x - 4.5},${sw.y + 12} ${sw.x + 4.5},${sw.y + 12}`}
                  fill="#34d399"
                />
                <text
                  x={sw.x}
                  y={sw.y + 22}
                  textAnchor="middle"
                  fill="#6ee7b7"
                  fontFamily="JetBrains Mono, monospace"
                  fontSize={9}
                  fontWeight={700}
                >
                  {sw.label}
                </text>
              </g>
            ),
          )}
        </svg>
      )}

      {/* 9. Q Score Annotation + Interactive Click-to-Inspect Trigger on Entry Candle */}
      {projectedOverlays?.markerCoord && signalAnchor && (layers.qScore || onInspectSignal) && (
        <button
          type="button"
          data-signal-inspect-trigger
          onClick={() => onInspectSignal?.()}
          title="Bấm để xem chi tiết Q Score 4 trụ và tự bật layers liên quan"
          style={{
            left: `${Math.max(12, Math.min(projectedOverlays.plotRight - 148, projectedOverlays.markerCoord.x - 68))}px`,
            top: `${projectedOverlays.markerCoord.y}px`,
          }}
          className={`absolute z-20 flex flex-col items-center gap-1 rounded-md border px-2 py-1 font-mono text-[10px] font-bold shadow-lg transition-colors ${
            inspectTarget
              ? 'border-[var(--bull)] bg-[var(--bull-bg)] text-[var(--bull-text)]'
              : layers.qScore
                ? 'border-[var(--warn-border)] bg-[var(--bg-surface-1)]/95 text-[var(--text-primary)] hover:border-[var(--bull)]'
                : 'border-[var(--border-base)] bg-[var(--bg-surface-1)]/90 text-[var(--text-secondary)] hover:border-[var(--info-border)] hover:text-[var(--text-primary)]'
          }`}
        >
          <span>
            {signalAnchor.label}
            {setupQuality.q !== null
              ? ` · Q ${setupQuality.q.toFixed(2)} ${setupQuality.style.compactGradeLabel}`
              : ' · Inspect'}
          </span>
          {layers.qScore && (
            <span className="flex items-center gap-1" aria-hidden="true">
              {setupQuality.pillars.map((p) => (
                <span
                  key={p.id}
                  className="h-[3.5px] w-4 rounded-full"
                  style={{ backgroundColor: p.style.barColor }}
                  title={`${p.label}: ${p.score !== null ? p.score.toFixed(2) : '—'}`}
                />
              ))}
            </span>
          )}
        </button>
      )}

      {/* Floating Chart Layer Panel */}
      {onToggleLayer && onToggleGroup && onSelectPreset && onResetLayers && (
        <ChartLayerPanel
          layers={layers}
          autoLayers={autoLayers}
          activePreset={activePreset}
          inspectedLabel={inspectTarget?.badgeLabel ?? null}
          onToggleLayer={onToggleLayer}
          onToggleGroup={onToggleGroup}
          onSelectPreset={onSelectPreset}
          onClearPreset={onClearPreset}
          onReset={onResetLayers}
        />
      )}

      {/* Click-to-Inspect Q Score Popover */}
      {inspectTarget && onCloseInspect && (
        <SignalInspectPopover target={inspectTarget} onClose={onCloseInspect} />
      )}
      {activePositionOverlay?.isShadow && (
        <div
          data-shadow-inspect-banner
          role="status"
          className="pointer-events-none absolute top-2.5 left-1/2 z-20 max-w-[calc(100%-2rem)] -translate-x-1/2 truncate rounded-md border border-dashed border-[var(--env-shadow-border)] bg-[var(--env-shadow-bg)] px-2.5 py-1 font-mono text-[10.5px] font-bold tracking-wide text-[var(--env-shadow-fg)] shadow-md backdrop-blur-xs"
        >
          CHẾ ĐỘ ĐỐI CHỨNG SHADOW · KHÔNG VÀO TIỀN THẬT
        </div>
      )}
      {loadingMore && (
        <div
          role="status"
          className="pointer-events-none absolute top-2.5 left-2.5 z-10 inline-flex items-center gap-1.5 rounded-md border border-border-base bg-surface-1/90 px-2.5 py-1 font-mono text-[11px] font-medium text-text-secondary shadow-md"
        >
          <RefreshCw
            size={12}
            className="animate-spin text-[var(--env-demo-fg)]"
            aria-hidden="true"
          />
          <span>Đang tải thêm nến cũ…</span>
        </div>
      )}
      {overlays.entryZone && clusteredTags.length === 0 && ghostLines.length > 0 && (
        <div
          aria-label="Chú giải các vạch mờ lệnh đang chạy khác"
          className={`absolute left-2.5 z-10 flex max-w-[calc(100%-5.5rem)] flex-wrap items-center gap-1.5 ${
            loadingMore ? 'top-11' : 'top-2.5'
          }`}
        >
          {ghostLines.slice(0, 4).map((g) => {
            const isShadow = g.environment === 'shadow';
            const nearActiveEntry =
              evaluation.entry !== null &&
              Math.abs(g.price - evaluation.entry) / Math.max(1e-9, Math.abs(evaluation.entry)) <
                0.003;
            return (
              <button
                key={`hud-${g.id}`}
                type="button"
                onClick={() => onSelectGhostOrder?.(g.id)}
                title="Bấm để chuyển sang xem chi tiết lệnh này trên Chart và Bot Brain"
                className="inline-flex items-center gap-1.5 rounded-md border border-border-base bg-surface-1/90 px-2 py-1 font-mono text-[11px] font-medium text-text-primary shadow-md backdrop-blur-xs transition-colors hover:border-border-active hover:bg-surface-2"
              >
                <span
                  aria-hidden="true"
                  className={`size-2 shrink-0 rounded-full ${
                    isShadow ? 'bg-[#a78bfa]' : 'bg-[#38bdf8]'
                  }`}
                />
                <span>{g.label}</span>
                <span className="text-text-muted">@ {formatPairPrice(g.price, pair.decimals)}</span>
                {nearActiveEntry && (
                  <span className="rounded bg-surface-2 px-1 py-0.5 text-[10px] text-text-secondary">
                    sát Entry
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}
      {overlays.entryZone && clusteredTags.length > 0 && (
        <div
          className="pointer-events-none absolute inset-0 overflow-hidden"
          aria-label="Thẻ vị thế trên biểu đồ"
        >
          <svg
            className="pointer-events-none absolute inset-0 h-full w-full stroke-text-muted opacity-60 [stroke-dasharray:2_3]"
            aria-hidden="true"
          >
            {clusteredTags
              .filter((tag) => Math.abs(tag.y - tag.displayY) > 2)
              .map((tag) => (
                <line
                  key={`leader-${tag.id}`}
                  x1={4}
                  y1={tag.y}
                  x2={10 + tag.column * 235}
                  y2={tag.displayY}
                />
              ))}
          </svg>
          {clusteredTags.map((tag) => (
            <ChartPositionClusterTag
              accountMode={accountMode}
              key={tag.id}
              pair={pair}
              members={tag.members.map((m) => m.metrics)}
              displayY={tag.displayY}
              column={tag.column}
              selectedOrderId={selectedOrderId}
              onSelectOrder={onSelectPosition}
            />
          ))}
        </div>
      )}
      {isScrolledBack && (
        <button
          type="button"
          onClick={() => chartRef.current?.timeScale().scrollToRealTime()}
          className="absolute right-16 bottom-9 z-10 inline-flex items-center gap-1.5 rounded-md border border-border-active bg-surface-1/95 px-2.5 py-1.5 text-[11px] font-semibold text-text-primary shadow-md transition-colors hover:bg-surface-2"
        >
          <span>Về nến mới nhất</span>
          <ArrowRight size={12} aria-hidden="true" />
        </button>
      )}
    </div>
  );
}
