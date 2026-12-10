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
import type { ChartTimeframe, StrategyEvaluation } from '../../types/brain';
import { formatPairPrice } from '../../lib/brain-data';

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
  heightClass?: string;
  expanded?: boolean;
  hasMore?: boolean;
  loadingMore?: boolean;
  onLoadMore?: () => void;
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
  heightClass,
  expanded = false,
  hasMore = false,
  loadingMore = false,
  onLoadMore,
}: WorkspaceChartCanvasProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<'Candlestick'> | null>(null);
  const ema50SeriesRef = useRef<ISeriesApi<'Line'> | null>(null);
  const ema200SeriesRef = useRef<ISeriesApi<'Line'> | null>(null);
  const markersRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const priceLinesRef = useRef<IPriceLine[]>([]);
  const onLoadMoreRef = useRef(onLoadMore);
  const hasMoreRef = useRef(hasMore);
  const loadingMoreRef = useRef(loadingMore);
  const scrolledBackRef = useRef(false);
  const datasetMetaRef = useRef<{ key: string; firstTime: number | null; count: number }>({
    key: '',
    firstTime: null,
    count: 0,
  });
  const [themeTick, setThemeTick] = useState(0);
  const [isScrolledBack, setIsScrolledBack] = useState(false);

  onLoadMoreRef.current = onLoadMore;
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
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: evaluation.stop,
          color: palette.sl,
          lineWidth: 2,
          lineStyle: exec?.trail_activated ? LineStyle.Solid : LineStyle.Dashed,
          axisLabelVisible: true,
          title: exec?.trail_activated
            ? `SL SWING H4 ${formatPairPrice(evaluation.stop, pair.decimals)}`
            : `SL ${formatPairPrice(evaluation.stop, pair.decimals)} (2 ATR)`,
        }),
      );
    }

    if (overlays.slTp && evaluation.execution?.tp1 != null) {
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: evaluation.execution.tp1,
          color: palette.tp,
          lineWidth: 1,
          lineStyle: LineStyle.Dotted,
          axisLabelVisible: true,
          title: `TP1 50% ${formatPairPrice(evaluation.execution.tp1, pair.decimals)} (+1.5R)`,
        }),
      );
    }

    if (overlays.slTp && evaluation.target !== null) {
      const tpTag =
        evaluation.execution?.tp_source === 'structure'
          ? 'TP CẢN'
          : evaluation.execution?.tp_source === 'fallback_2r'
            ? 'TP FALLBACK 2R'
            : 'TP';
      priceLinesRef.current.push(
        candleSeries.createPriceLine({
          price: evaluation.target,
          color: palette.tp,
          lineWidth: 2,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: `${tpTag} ${formatPairPrice(evaluation.target, pair.decimals)}`,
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
          title: evaluation.exitChannelLabel ?? 'THOÁT THEO KÊNH 10 NẾN (TP: null)',
        }),
      );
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

    if (overlays.botSignals && evaluation.state === 'ready' && candles.length > 0 && evaluation.side) {
      const last = candles[candles.length - 1];
      const signalMarker: SeriesMarker<Time> = {
        time: last.time as UTCTimestamp,
        position: evaluation.side === 'long' ? 'belowBar' : 'aboveBar',
        color: evaluation.side === 'long' ? palette.up : palette.down,
        shape: evaluation.side === 'long' ? 'arrowUp' : 'arrowDown',
        text: evaluation.side === 'long' ? 'LONG' : 'SHORT',
      };
      markers.setMarkers([signalMarker]);
    } else {
      markers.setMarkers([]);
    }

    if (formattedCandles.length > 0) {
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
      datasetMetaRef.current = {
        key: datasetKey,
        firstTime: nextFirstTime,
        count: formattedCandles.length,
      };
    } else {
      datasetMetaRef.current = { key: datasetKey, firstTime: null, count: 0 };
    }
  }, [candles, ema50Data, ema200Data, evaluation, overlays, pair.decimals, pair.symbol, timeframe]);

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
