import { ArrowRight, Lock, RefreshCw } from 'lucide-react';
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
import type { ChartTimeframe, GhostOrderLine, StrategyEvaluation } from '../../types/brain';
import { formatAccountMoney, type LiveChartTick, type LiveFormingCandle } from '../../lib/c7-api';
import { formatPairPrice } from '../../lib/brain-data';

export interface ChartPositionOverlay {
  env: 'paper' | 'demo' | 'live' | 'shadow';
  side: 'long' | 'short';
  sizeLabel: string | null;
  entry: number;
  stop: number;
  target: number | null;
  currentPrice: number | null;
  riskAmount: number | null;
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
  ghostLines?: GhostOrderLine[];
  activePositionOverlay?: ChartPositionOverlay | null;
  focusTimestamp?: number | null;
  focusMarkerLabel?: string | null;
  heightClass?: string;
  expanded?: boolean;
  hasMore?: boolean;
  loadingMore?: boolean;
  liveTick?: LiveChartTick | null;
  onLiveBarUpdate?: (bar: LiveFormingCandle) => void;
  onLoadMore?: () => void;
  onSelectGhostOrder?: (orderId: string) => void;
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
  timeframe = 'H4',
  candles,
  evaluation,
  overlays,
  ghostLines = [],
  activePositionOverlay = null,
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
}: WorkspaceChartCanvasProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<'Candlestick'> | null>(null);
  const ema50SeriesRef = useRef<ISeriesApi<'Line'> | null>(null);
  const ema200SeriesRef = useRef<ISeriesApi<'Line'> | null>(null);
  const markersRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const priceLinesRef = useRef<IPriceLine[]>([]);
  const currentLineRef = useRef<IPriceLine | null>(null);
  const onLoadMoreRef = useRef(onLoadMore);
  const onLiveBarUpdateRef = useRef(onLiveBarUpdate);
  const hasMoreRef = useRef(hasMore);
  const loadingMoreRef = useRef(loadingMore);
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
  hasMoreRef.current = hasMore;
  loadingMoreRef.current = loadingMore;

  const resolvedHeight =
    heightClass ??
    (expanded
      ? 'h-[520px] sm:h-[640px] lg:h-[72vh] lg:min-h-[620px] lg:max-h-[840px]'
      : 'h-[380px] sm:h-[460px] lg:h-[540px] 2xl:h-[620px]');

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
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderColor: palette.border,
        rightOffset: 6,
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
        onLoadMoreRef.current?.();
      }
    };
    chart.timeScale().subscribeVisibleLogicalRangeChange(handleLogicalRange);

    return () => {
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
    if (currentLineRef.current) {
      candleSeries.removePriceLine(currentLineRef.current);
      currentLineRef.current = null;
    }

    const posOvl = activePositionOverlay;
    const fmtSignedR = (r: number) => `${r > 0 ? '+' : r < 0 ? '-' : ''}${Math.abs(r).toFixed(2)}R`;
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
    const showMoney = Boolean(posOvl && !posOvl.isShadow && posOvl.riskAmount !== null && posOvl.riskAmount > 0);
    const moneyCcy = posOvl?.currency ?? (pair.market === 'futures' ? 'USDT' : 'USD');

    // Draw subtle colored ENTRY lines for other active orders first (max 4).
    // Lightweight Charts requires axisLabelVisible: true to render the `title` label on the pane.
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
        const axisBg = isShadow
          ? isLightTheme
            ? '#ede9fe'
            : '#2e1065'
          : isLightTheme
            ? '#e0f2fe'
            : '#0c4a6e';
        const axisFg = isShadow
          ? isLightTheme
            ? '#5b21b6'
            : '#ddd6fe'
          : isLightTheme
            ? '#075985'
            : '#bae6fd';
        priceLinesRef.current.push(
          candleSeries.createPriceLine({
            price: g.price,
            color: lineColor,
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: true,
            axisLabelColor: axisBg,
            axisLabelTextColor: axisFg,
            title: g.label,
          }),
        );
      }
    }

    if (overlays.entryZone && evaluation.entry !== null) {
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: evaluation.entry,
          color: palette.entry,
          lineWidth: 2,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: `ENTRY ${formatPairPrice(evaluation.entry, pair.decimals)}`,
        }),
      );
    }

    if (overlays.slTp && evaluation.stop !== null) {
      const exec = evaluation.execution;
      if (exec?.trail_activated && exec.initial_stop != null && Math.abs(exec.initial_stop - evaluation.stop) > 1e-9) {
        priceLinesRef.current.push(
          candleSeries.createPriceLine({
            price: exec.initial_stop,
            color: palette.border,
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            axisLabelVisible: true,
            title: `SL GỐC ${formatPairPrice(exec.initial_stop, pair.decimals)}`,
          }),
        );
      }
      const slBaseLabel = exec?.trail_activated
        ? `SL SWING H4 ${formatPairPrice(evaluation.stop, pair.decimals)}`
        : `SL ${formatPairPrice(evaluation.stop, pair.decimals)}`;
      const slSuffix = posOvl
        ? ` · -1.00R${showMoney && posOvl.riskAmount ? ` · ${formatAccountMoney(-posOvl.riskAmount, moneyCcy, { signed: true })}` : ''}`
        : exec?.trail_activated
          ? ''
          : ' (2 ATR)';
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: evaluation.stop,
          color: palette.sl,
          lineWidth: 2,
          lineStyle: exec?.trail_activated ? LineStyle.Solid : LineStyle.Dashed,
          axisLabelVisible: true,
          title: `${slBaseLabel}${slSuffix}`,
        }),
      );
    }

    if (overlays.slTp && evaluation.execution?.tp1 != null) {
      const tp1Px = evaluation.execution.tp1;
      const tp1Money =
        showMoney && posOvl?.riskAmount
          ? ` · ${formatAccountMoney(1.5 * posOvl.riskAmount * 0.5, moneyCcy, { signed: true })}`
          : '';
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: tp1Px,
          color: palette.tp,
          lineWidth: 1,
          lineStyle: LineStyle.Dotted,
          axisLabelVisible: true,
          title: `TP1 50% ${formatPairPrice(tp1Px, pair.decimals)} · +1.50R${tp1Money}`,
        }),
      );
    }

    if (overlays.slTp && evaluation.target !== null) {
      const tpTag =
        evaluation.execution?.tp_source === 'structure'
          ? 'TP CẢN'
          : evaluation.execution?.tp_source === 'fallback_2r'
            ? 'TP 2R'
            : 'TP';
      const tpR =
        riskDist > 0 && posSign !== 0 && evaluation.entry !== null
          ? (posSign * (evaluation.target - evaluation.entry)) / riskDist
          : null;
      const tpMoney =
        showMoney && posOvl?.riskAmount && tpR !== null
          ? ` · ${formatAccountMoney(tpR * posOvl.riskAmount, moneyCcy, { signed: true })}`
          : '';
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: evaluation.target,
          color: palette.tp,
          lineWidth: 2,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: `${tpTag} ${formatPairPrice(evaluation.target, pair.decimals)}${tpR !== null ? ` · ${fmtSignedR(tpR)}` : ''}${tpMoney}`,
        }),
      );
    } else if (overlays.slTp && evaluation.exitChannelLevel !== null) {
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: evaluation.exitChannelLevel,
          color: palette.tp,
          lineWidth: 1,
          lineStyle: LineStyle.Dotted,
          axisLabelVisible: true,
          title: evaluation.exitChannelLabel ?? 'TP: Thoát kênh 10 nến',
        }),
      );
    }

    if (overlays.slTp && posOvl && riskDist > 0 && posSign !== 0) {
      const initCurPx =
        liveTick && liveTick.symbol === pair.symbol && typeof liveTick.price === 'number'
          ? liveTick.price
          : posOvl.currentPrice ?? (candles.length > 0 ? candles[candles.length - 1].close : null);
      if (initCurPx !== null && Number.isFinite(initCurPx)) {
        const curR = (posSign * (initCurPx - posOvl.entry)) / riskDist;
        const curMoney =
          showMoney && posOvl.riskAmount !== null
            ? ` · ${formatAccountMoney(curR * posOvl.riskAmount, moneyCcy, { signed: true })}`
            : '';
        const isGain = curR >= 0;
        currentLineRef.current = candleSeries.createPriceLine({
          price: initCurPx,
          color: isGain ? palette.up : palette.down,
          lineWidth: 1,
          lineStyle: LineStyle.Solid,
          axisLabelVisible: true,
          axisLabelColor: isGain ? palette.up : palette.down,
          title: `CURRENT ${formatPairPrice(initCurPx, pair.decimals)} · ${fmtSignedR(curR)}${curMoney}`,
        });
      }
    }

    if (overlays.structureLevel && evaluation.execution?.nearest_obstacle != null) {
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: evaluation.execution.nearest_obstacle,
          color: palette.entry,
          lineWidth: 1,
          lineStyle: LineStyle.LargeDashed,
          axisLabelVisible: true,
          title: `CẢN H4/D1 ${formatPairPrice(evaluation.execution.nearest_obstacle, pair.decimals)}${
            evaluation.execution.room_to_run_r != null
              ? ` (${evaluation.execution.room_to_run_r.toFixed(2)}R)`
              : ''
          }`,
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
      if (existingLive && existingLive.key === datasetKey && existingLive.bar.time >= lastClosedTime) {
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
        chart.timeScale().setVisibleLogicalRange({
          from: (formattedCandles.length - visible) as Logical,
          to: (formattedCandles.length + 6) as Logical,
        });
      } else if (prevMeta.firstTime !== null && nextFirstTime < prevMeta.firstTime) {
        const foundIdx = formattedCandles.findIndex((c) => (c.time as number) === prevMeta.firstTime);
        const prepended = foundIdx > 0 ? foundIdx : Math.max(0, formattedCandles.length - prevMeta.count);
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
        count: formattedCandles.length + (activeLive && activeLive.bar.time > lastClosedTime ? 1 : 0),
      };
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

    if (currentLineRef.current && activePositionOverlay && overlays.slTp) {
      const dist = Math.abs(activePositionOverlay.entry - activePositionOverlay.stop);
      const sign = activePositionOverlay.side === 'long' ? 1 : -1;
      if (dist > 0) {
        const pal = readThemePalette();
        const curR = (sign * (tickPx - activePositionOverlay.entry)) / dist;
        const rTxt = `${curR > 0 ? '+' : curR < 0 ? '-' : ''}${Math.abs(curR).toFixed(2)}R`;
        const showMoney =
          !activePositionOverlay.isShadow &&
          activePositionOverlay.riskAmount !== null &&
          activePositionOverlay.riskAmount > 0;
        const moneyTxt =
          showMoney && activePositionOverlay.riskAmount !== null
            ? ` · ${formatAccountMoney(curR * activePositionOverlay.riskAmount, activePositionOverlay.currency, { signed: true })}`
            : '';
        const isGain = curR >= 0;
        currentLineRef.current.applyOptions({
          price: tickPx,
          color: isGain ? pal.up : pal.down,
          axisLabelColor: isGain ? pal.up : pal.down,
          title: `CURRENT ${formatPairPrice(tickPx, pair.decimals)} · ${rTxt}${moneyTxt}`,
        });
      }
    }
  }, [activePositionOverlay, candles, liveTick, overlays.ema50200, overlays.slTp, pair.decimals, pair.symbol, timeframe]);

  const positionCardMetrics = useMemo(() => {
    const posOvl = activePositionOverlay;
    if (!posOvl) return null;
    const dist = Math.abs(posOvl.entry - posOvl.stop);
    if (dist <= 0) return null;
    const sign = posOvl.side === 'long' ? 1 : -1;
    const livePx =
      liveTick && liveTick.symbol === pair.symbol && typeof liveTick.price === 'number'
        ? liveTick.price
        : posOvl.currentPrice ?? (candles.length > 0 ? candles[candles.length - 1].close : null);
    const curR = livePx !== null ? (sign * (livePx - posOvl.entry)) / dist : null;
    const curMoney =
      curR !== null && !posOvl.isShadow && posOvl.riskAmount !== null && posOvl.riskAmount > 0
        ? curR * posOvl.riskAmount
        : null;
    const tpR =
      posOvl.target !== null ? (sign * (posOvl.target - posOvl.entry)) / dist : null;
    const rrText =
      tpR !== null && tpR > 0 ? `1 : ${tpR.toFixed(2)}` : 'Thoát kênh 10 nến';
    return { curR, curMoney, rrText };
  }, [activePositionOverlay, candles, liveTick, pair.symbol]);

  return (
    <div className="relative w-full">
      <div
        ref={containerRef}
        className={`w-full overflow-hidden rounded-lg border border-border-subtle bg-canvas transition-[height] duration-200 ${resolvedHeight}`}
        aria-label={`Biểu đồ nến ${pair.display}`}
      />
      {loadingMore && (
        <div
          role="status"
          className="pointer-events-none absolute top-2.5 left-2.5 z-10 inline-flex items-center gap-1.5 rounded-md border border-border-base bg-surface-1/90 px-2.5 py-1 font-mono text-[11px] font-medium text-text-secondary shadow-md"
        >
          <RefreshCw size={12} className="animate-spin text-[var(--env-demo-fg)]" aria-hidden="true" />
          <span>Đang tải thêm nến cũ…</span>
        </div>
      )}
      {overlays.entryZone && ghostLines.length > 0 && (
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
                <span className="text-text-muted">
                  @ {formatPairPrice(g.price, pair.decimals)}
                </span>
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
      {activePositionOverlay && positionCardMetrics && (
        <div
          aria-label="Thông tin vị thế đang xem"
          className={`pointer-events-none absolute left-2.5 z-10 max-w-[calc(100%-6rem)] rounded-lg border px-2.5 py-1.5 shadow-md backdrop-blur-xs ${
            loadingMore || (overlays.entryZone && ghostLines.length > 0) ? 'top-12' : 'top-2.5'
          } ${
            activePositionOverlay.isLive
              ? 'border-bear-border bg-surface-1/92'
              : activePositionOverlay.isShadow
                ? 'border-dashed border-border-active bg-surface-1/90'
                : 'border-border-base bg-surface-1/92'
          }`}
        >
          <div className="flex flex-wrap items-center gap-1.5 text-xs font-semibold">
            <span
              className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-xs ${
                activePositionOverlay.isLive
                  ? 'border-bear-border bg-bear-bg text-[var(--bear-text)]'
                  : activePositionOverlay.isShadow
                    ? 'border-dashed border-border-base bg-surface-2 text-text-secondary'
                    : activePositionOverlay.env === 'demo'
                      ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)]'
                      : 'border-warn-border bg-warn-bg text-[var(--warn-text)]'
              }`}
            >
              {activePositionOverlay.isLive && <Lock size={11} aria-hidden="true" />}
              <span>{activePositionOverlay.env.toUpperCase()}</span>
            </span>
            <span className="font-mono text-text-primary uppercase">
              {activePositionOverlay.side} · {pair.display}
            </span>
            {activePositionOverlay.sizeLabel && (
              <span className="font-mono text-text-muted">{activePositionOverlay.sizeLabel}</span>
            )}
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 font-mono text-xs tabular-nums">
            <span className="font-semibold text-[var(--env-demo-fg)]">
              R:R {positionCardMetrics.rrText}
            </span>
            {activePositionOverlay.isShadow ? (
              <span className="text-text-muted">SHADOW · mô phỏng chi phí</span>
            ) : activePositionOverlay.riskAmount !== null ? (
              <span className="text-text-secondary">
                Rủi ro {formatAccountMoney(activePositionOverlay.riskAmount, activePositionOverlay.currency)}
              </span>
            ) : null}
            {positionCardMetrics.curR !== null && (
              <span
                className={`font-semibold ${
                  positionCardMetrics.curR >= 0 ? 'text-bull' : 'text-[var(--bear-text)]'
                }`}
              >
                {positionCardMetrics.curMoney !== null
                  ? `${formatAccountMoney(positionCardMetrics.curMoney, activePositionOverlay.currency, { signed: true })} (`
                  : 'Tạm '}
                {positionCardMetrics.curR > 0 ? '+' : positionCardMetrics.curR < 0 ? '-' : ''}
                {Math.abs(positionCardMetrics.curR).toFixed(2)}R
                {positionCardMetrics.curMoney !== null ? ')' : ''}
              </span>
            )}
          </div>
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
