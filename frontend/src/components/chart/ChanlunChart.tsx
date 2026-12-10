import { useEffect, useMemo, useRef, useState } from "react";
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  HistogramSeries,
  LineSeries,
  LineStyle,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type IPriceLine,
  type IPrimitivePaneRenderer,
  type IPrimitivePaneView,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type ISeriesPrimitive,
  type MouseEventParams,
  type PrimitivePaneViewZOrder,
  type SeriesAttachedParameter,
  type SeriesType,
  type Time,
} from "lightweight-charts";
import { Crosshair, Expand, Layers, Maximize2, Table2 } from "lucide-react";
import type { ChanlunTimeframe, SignalSummary, ZhongshuRelation } from "../../api/types";
import { fmtFixed, fmtMomentumVerdict, fmtPct, fmtPosVsZs, fmtPrice, shortTime } from "../../lib/format";
import { useTheme, type ChartPalette } from "../../lib/theme";
import { ZhongshuBoxesPrimitive, type ZhongshuBoxDrawItem } from "./ZhongshuBoxesPrimitive";
import {
  computePosVsZs,
  prepareChanlunSeries,
  timeKey,
  type AnyBar,
  type IndexedBar,
  type SignalCalloutItem,
} from "./chanlunUtils";

type CalloutRenderTarget = Parameters<IPrimitivePaneRenderer["draw"]>[0];

interface PixelSignalCallout {
  x: number;
  y: number;
  position: "aboveBar" | "belowBar";
  text: string;
  color: string;
}

class SignalCalloutRenderer implements IPrimitivePaneRenderer {
  private _item: PixelSignalCallout | null = null;
  private _palette: ChartPalette;

  constructor(palette: ChartPalette) {
    this._palette = palette;
  }

  update(item: PixelSignalCallout | null, palette: ChartPalette): void {
    this._item = item;
    this._palette = palette;
  }

  draw(target: CalloutRenderTarget): void {
    const item = this._item;
    if (!item) return;
    const isDark = this._palette.mode === "dark";

    target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
      const w = mediaSize.width;
      const h = mediaSize.height;
      if (w <= 20 || h <= 20) return;
      /* Skip when marker bar has scrolled completely off the visible viewport */
      if (item.x < -36 || item.x > w + 36 || item.y < -36 || item.y > h + 36) return;

      ctx.save();
      ctx.font = '600 11px "Inter", -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif';
      const textW = ctx.measureText(item.text).width;
      const padX = 6;
      const pillW = Math.min(Math.max(24, Math.ceil(textW + padX * 2)), Math.max(24, w - 8));
      const pillH = 19;

      /* Edge-clamped horizontal placement: automatically shifts left near the right Y-axis */
      const idealLeft = item.x - pillW / 2;
      const pillX = Math.max(4, Math.min(Math.max(4, w - pillW - 4), idealLeft));

      const offset = 19;
      const rawY = item.position === "belowBar" ? item.y + offset : item.y - offset - pillH;
      const pillY = Math.max(4, Math.min(Math.max(4, h - pillH - 4), rawY));

      /* Subtle leader line when edge-clamping shifts the pill noticeably away from the arrow */
      const pillCenterX = pillX + pillW / 2;
      if (Math.abs(pillCenterX - item.x) > 8 && item.x >= 0 && item.x <= w) {
        const anchorY = item.position === "belowBar" ? Math.min(h - 4, item.y + 11) : Math.max(4, item.y - 11);
        const edgeY = item.position === "belowBar" ? pillY : pillY + pillH;
        const connectX = Math.max(pillX + 6, Math.min(pillX + pillW - 6, item.x));
        ctx.strokeStyle = item.color;
        ctx.globalAlpha = 0.55;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(item.x, anchorY);
        ctx.lineTo(connectX, edgeY);
        ctx.stroke();
        ctx.globalAlpha = 1;
      }

      /* Crisp tinted backdrop + color border so label remains legible over candles/gridlines */
      ctx.fillStyle = isDark ? this._palette.page : this._palette.surface;
      ctx.globalAlpha = isDark ? 0.92 : 0.95;
      ctx.beginPath();
      ctx.roundRect(pillX, pillY, pillW, pillH, 4);
      ctx.fill();
      ctx.globalAlpha = 1;

      ctx.strokeStyle = item.color;
      ctx.globalAlpha = 0.65;
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.globalAlpha = 1;

      ctx.fillStyle = item.color;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(item.text, pillX + pillW / 2, pillY + pillH / 2 + 0.5);
      ctx.restore();
    });
  }
}

class SignalCalloutPaneView implements IPrimitivePaneView {
  private readonly _renderer: SignalCalloutRenderer;

  constructor(palette: ChartPalette) {
    this._renderer = new SignalCalloutRenderer(palette);
  }

  update(item: PixelSignalCallout | null, palette: ChartPalette): void {
    this._renderer.update(item, palette);
  }

  zOrder(): PrimitivePaneViewZOrder {
    return "top";
  }

  renderer(): IPrimitivePaneRenderer {
    return this._renderer;
  }
}

/**
 * Edge-aware signal callout primitive so latest-bar Chanlun labels (e.g. "2买·已确认")
 * automatically align inside the plot boundary and are NEVER clipped by the right Y-axis.
 */
class SignalCalloutPrimitive implements ISeriesPrimitive<Time> {
  private _attached: SeriesAttachedParameter<Time, SeriesType> | null = null;
  private _item: SignalCalloutItem | null = null;
  private _palette: ChartPalette;
  private readonly _paneView: SignalCalloutPaneView;
  private readonly _paneViews: readonly IPrimitivePaneView[];

  constructor(palette: ChartPalette) {
    this._palette = palette;
    this._paneView = new SignalCalloutPaneView(palette);
    this._paneViews = [this._paneView];
  }

  attached(param: SeriesAttachedParameter<Time, SeriesType>): void {
    this._attached = param;
    this.updateAllViews();
  }

  detached(): void {
    this._attached = null;
  }

  setItem(item: SignalCalloutItem | null): void {
    this._item = item;
    this.updateAllViews();
    this._attached?.requestUpdate();
  }

  setPalette(palette: ChartPalette): void {
    this._palette = palette;
    this.updateAllViews();
    this._attached?.requestUpdate();
  }

  updateAllViews(): void {
    if (!this._attached || !this._item) {
      this._paneView.update(null, this._palette);
      return;
    }
    const { chart, series } = this._attached;
    const x = chart.timeScale().timeToCoordinate(this._item.time);
    const y = series.priceToCoordinate(this._item.price);
    if (x === null || y === null || !Number.isFinite(x) || !Number.isFinite(y)) {
      this._paneView.update(null, this._palette);
      return;
    }
    this._paneView.update(
      {
        x,
        y,
        position: this._item.position,
        text: this._item.text,
        color: this._item.color,
      },
      this._palette,
    );
  }

  paneViews(): readonly IPrimitivePaneView[] {
    return this._paneViews;
  }
}

function fmtRelationLabel(rel: ZhongshuRelation | undefined): string {
  switch (rel) {
    case "new_up":
      return "↑新生(趋势)";
    case "new_down":
      return "↓新生(趋势)";
    case "expansion_up":
      return "↑扩张(升级)";
    case "expansion_down":
      return "↓扩张(升级)";
    case "overlap":
      return "扩展重叠";
    default:
      return "首枢";
  }
}

function fmtExtensionLabel(z: ZhongshuBoxDrawItem): string {
  const unit = z.kind === "segment" ? "段" : "笔";
  const osc = z.oscillationStrokes ?? 0;
  if (z.isNineUpgrade || z.extensionStage === "upgraded_9") {
    return `九段升级(共${3 + osc}${unit})`;
  }
  if (z.isExtended || osc > 0) {
    return `延伸+${osc}${unit}`;
  }
  return `标准3${unit}`;
}

function computeSeriesPriceFormat(bars: IndexedBar[]) {
  const closes = bars
    .map((b) => b.close)
    .filter((v) => typeof v === "number" && Number.isFinite(v) && v > 0)
    .sort((a, b) => a - b);
  const medianPrice = closes.length > 0 ? (closes[Math.floor(closes.length / 2)] ?? 100) : 100;
  if (medianPrice < 2) {
    return {
      price: { type: "price" as const, precision: 4, minMove: 0.0001 },
      macd: { type: "price" as const, precision: 5, minMove: 0.00001 },
      macdDp: 5,
    };
  }
  if (medianPrice < 20) {
    return {
      price: { type: "price" as const, precision: 3, minMove: 0.001 },
      macd: { type: "price" as const, precision: 4, minMove: 0.0001 },
      macdDp: 4,
    };
  }
  return {
    price: { type: "price" as const, precision: 2, minMove: 0.01 },
    macd: { type: "price" as const, precision: 3, minMove: 0.001 },
    macdDp: 3,
  };
}

export interface PlanOverlayLines {
  entry?: number | null;
  stop30m?: number | null;
  target?: number | null;
}

export interface ChartLayers {
  strokes: boolean;
  strokeZhongshu: boolean;
  segments: boolean;
  segmentZhongshu: boolean;
  markers: boolean;
}

export interface ChanlunChartProps {
  layers?: ChartLayers;
  onLayersChange?: (layers: ChartLayers) => void;
  title: string;
  bars: AnyBar[];
  chanlun: ChanlunTimeframe | undefined;
  signalSummary?: SignalSummary;
  intraday?: boolean;
  active?: boolean;
  height?: number;
  planOverlay?: PlanOverlayLines | null;
  pickHint?: string | null;
  onPickPrice?: ((price: number, bar: IndexedBar | null) => void) | null;
  syncDate?: string | null;
  onHoverDate?: ((ymd: string | null) => void) | null;
  resetKey?: string;
  hideLayerToolbar?: boolean;
  onRetry?: () => void;
}

export function ChanlunLayerToolbar({
  layers,
  onChange,
}: {
  layers: ChartLayers;
  onChange: (layers: ChartLayers) => void;
}) {
  const { palette } = useTheme();
  const toggle = (key: keyof ChartLayers) => onChange({ ...layers, [key]: !layers[key] });
  return (
    <div className="flex flex-wrap items-center gap-1" role="group" aria-label="共用图表图层开关">
      <button type="button" className="chip px-2" aria-pressed={layers.strokes} onClick={() => toggle("strokes")}>
        <span className="inline-block h-1.5 w-2 rounded-xs" style={{ backgroundColor: palette.strokeUnconfirmed }} aria-hidden="true" />
        <span>笔</span>
      </button>
      <button type="button" className="chip px-2" aria-pressed={layers.strokeZhongshu} onClick={() => toggle("strokeZhongshu")}>
        <Layers className="h-3 w-3" style={{ color: palette.zsStrokeBorder }} aria-hidden="true" />
        <span>笔枢</span>
      </button>
      <button type="button" className="chip px-2" aria-pressed={layers.segments} onClick={() => toggle("segments")}>
        <span className="inline-block h-1.5 w-2 rounded-xs" style={{ backgroundColor: palette.segConfirmed }} aria-hidden="true" />
        <span>线段</span>
      </button>
      <button type="button" className="chip px-2" aria-pressed={layers.segmentZhongshu} onClick={() => toggle("segmentZhongshu")}>
        <Layers className="h-3 w-3" style={{ color: palette.zsSegBorder }} aria-hidden="true" />
        <span>段枢</span>
      </button>
      <button type="button" className="chip px-2" aria-pressed={layers.markers} onClick={() => toggle("markers")}>
        <span>信号</span>
      </button>
    </div>
  );
}

export function ChanlunChart({
  layers: controlledLayers,
  onLayersChange,
  title,
  bars,
  chanlun,
  signalSummary,
  intraday = false,
  active = true,
  height = 420,
  planOverlay = null,
  pickHint = null,
  onPickPrice = null,
  syncDate = null,
  onHoverDate = null,
  resetKey,
  hideLayerToolbar = false,
  onRetry,
}: ChanlunChartProps) {
  const { palette } = useTheme();
  const containerRef = useRef<HTMLDivElement | null>(null);

  /* Interactive layer visibility toggles (stroke <-> 笔中枢, segment <-> 线段中枢)。
     When `layers`/`onLayersChange` are provided the toggles are shared across charts. */
  const [showStrokesState, setShowStrokesState] = useState(true);
  const [showStrokeZhongshuState, setShowStrokeZhongshuState] = useState(true);
  const [showSegmentsState, setShowSegmentsState] = useState(false);
  const segUserToggledRef = useRef(false);
  const lastResetKeyRef = useRef<string | undefined>(resetKey);
  const [showSegmentZhongshuState, setShowSegmentZhongshuState] = useState(
    () => chanlun?.zhongshu_level === "segment",
  );
  const [showMarkersState, setShowMarkersState] = useState(true);
  const [showTable, setShowTable] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);

  const showStrokes = controlledLayers?.strokes ?? showStrokesState;
  const showStrokeZhongshu = controlledLayers?.strokeZhongshu ?? showStrokeZhongshuState;
  const showSegments = controlledLayers?.segments ?? showSegmentsState;
  const showSegmentZhongshu = controlledLayers?.segmentZhongshu ?? showSegmentZhongshuState;
  const showMarkers = controlledLayers?.markers ?? showMarkersState;

  const patchLayers = (patch: Partial<ChartLayers>) => {
    if (controlledLayers && onLayersChange) {
      onLayersChange({ ...controlledLayers, ...patch });
    }
  };
  const toggleFullscreen = async () => {
    const section = containerRef.current?.closest("section");
    if (!section) return;
    if (document.fullscreenElement === section) {
      await document.exitFullscreen();
    } else {
      await section.requestFullscreen();
    }
  };
  useEffect(() => {
    const syncFullscreen = () => setIsFullscreen(document.fullscreenElement === containerRef.current?.closest("section"));
    document.addEventListener("fullscreenchange", syncFullscreen);
    return () => document.removeEventListener("fullscreenchange", syncFullscreen);
  }, []);
  const setShowStrokes = (v: boolean | ((prev: boolean) => boolean)) => {
    const next = typeof v === "function" ? (v as (p: boolean) => boolean)(showStrokes) : v;
    if (controlledLayers) patchLayers({ strokes: next });
    else setShowStrokesState(next);
  };
  const setShowStrokeZhongshu = (v: boolean | ((prev: boolean) => boolean)) => {
    const next = typeof v === "function" ? (v as (p: boolean) => boolean)(showStrokeZhongshu) : v;
    if (controlledLayers) patchLayers({ strokeZhongshu: next });
    else setShowStrokeZhongshuState(next);
  };
  const setShowSegments = (v: boolean | ((prev: boolean) => boolean)) => {
    const next = typeof v === "function" ? (v as (p: boolean) => boolean)(showSegments) : v;
    if (controlledLayers) patchLayers({ segments: next });
    else setShowSegmentsState(next);
  };
  const setShowSegmentZhongshu = (v: boolean | ((prev: boolean) => boolean)) => {
    const next = typeof v === "function" ? (v as (p: boolean) => boolean)(showSegmentZhongshu) : v;
    if (controlledLayers) patchLayers({ segmentZhongshu: next });
    else setShowSegmentZhongshuState(next);
  };
  const setShowMarkers = (v: boolean | ((prev: boolean) => boolean)) => {
    const next = typeof v === "function" ? (v as (p: boolean) => boolean)(showMarkers) : v;
    if (controlledLayers) patchLayers({ markers: next });
    else setShowMarkersState(next);
  };

  /* Reset user segment-layer override when switching symbol/timeframe, and auto-overlay on segment upgrade */
  useEffect(() => {
    if (resetKey !== lastResetKeyRef.current) {
      lastResetKeyRef.current = resetKey;
      segUserToggledRef.current = false;
    }
    if (!segUserToggledRef.current) {
      setShowSegmentZhongshu(chanlun?.zhongshu_level === "segment");
    }
  }, [resetKey, chanlun?.zhongshu_level]);

  const prepared = useMemo(
    () => prepareChanlunSeries(bars, chanlun, signalSummary, palette, intraday),
    [bars, chanlun, signalSummary, palette, intraday],
  );
  const visibleZhongshuBoxes = useMemo(
    () => [
      ...(showStrokeZhongshu ? prepared.strokeZhongshuBoxes : []),
      ...(showSegmentZhongshu ? prepared.segmentZhongshuBoxes : []),
    ],
    [prepared.strokeZhongshuBoxes, prepared.segmentZhongshuBoxes, showStrokeZhongshu, showSegmentZhongshu],
  );
  const tableZhongshuBoxes = useMemo(
    () => [
      ...(showStrokeZhongshu ? prepared.strokeZhongshuBoxes.slice(-6) : []),
      ...(showSegmentZhongshu ? prepared.segmentZhongshuBoxes.slice(-6) : []),
    ],
    [prepared.strokeZhongshuBoxes, prepared.segmentZhongshuBoxes, showStrokeZhongshu, showSegmentZhongshu],
  );
  const dynamicFormats = useMemo(() => computeSeriesPriceFormat(prepared.bars), [prepared.bars]);

  const [hoveredBar, setHoveredBar] = useState<IndexedBar | null>(null);
  const displayBar = hoveredBar ?? prepared.bars[prepared.bars.length - 1] ?? null;
  const macdHistText = displayBar ? fmtFixed(displayBar.hist, dynamicFormats.macdDp, true) : "—";
  const [macdOverlay, setMacdOverlay] = useState<{
    top: number;
    maxWidth: number | null;
    visible: boolean;
  }>(() => ({
    top: Math.max(0, Math.round((height - 26) * 0.74)),
    maxWidth: null,
    visible: true,
  }));
  const syncMacdOverlayRef = useRef<(() => void) | null>(null);

  /* Persistent Lightweight Charts v5 refs */
  const chartRef = useRef<IChartApi | null>(null);
  const candleRef = useRef<ISeriesApi<"Candlestick", Time> | null>(null);
  const strokeConfirmedRef = useRef<ISeriesApi<"Line", Time> | null>(null);
  const strokeUnconfirmedRef = useRef<ISeriesApi<"Line", Time> | null>(null);
  const segmentConfirmedPoolRef = useRef<ISeriesApi<"Line", Time>[]>([]);
  const segmentUnconfirmedRef = useRef<ISeriesApi<"Line", Time> | null>(null);
  const macdHistRef = useRef<ISeriesApi<"Histogram", Time> | null>(null);
  const macdDifRef = useRef<ISeriesApi<"Line", Time> | null>(null);
  const macdDeaRef = useRef<ISeriesApi<"Line", Time> | null>(null);
  const markersRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const zsPrimitiveRef = useRef<ZhongshuBoxesPrimitive | null>(null);
  const signalCalloutRef = useRef<SignalCalloutPrimitive | null>(null);
  const priceLinesRef = useRef<IPriceLine[]>([]);
  const prevBarCountRef = useRef<number>(0);
  const prevFirstTimeRef = useRef<string>("");
  const byTimeKeyRef = useRef(prepared.byTimeKey);
  byTimeKeyRef.current = prepared.byTimeKey;
  const onPickPriceRef = useRef(onPickPrice);
  onPickPriceRef.current = onPickPrice;
  const onHoverDateRef = useRef(onHoverDate);
  onHoverDateRef.current = onHoverDate;
  const programmaticCrosshairRef = useRef(false);

  /* Map YYYY-MM-DD -> latest bar of that date for Daily <-> Intraday crosshair linkage */
  const barByDateMap = useMemo(() => {
    const m = new Map<string, IndexedBar>();
    for (const b of prepared.bars) {
      const ymd = b.label.slice(0, 10);
      if (/^\d{4}-\d{2}-\d{2}$/.test(ymd)) {
        m.set(ymd, b);
      }
    }
    return m;
  }, [prepared.bars]);

  /* Mount Lightweight Charts v5 instance once per canvas container */
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = createChart(el, {
      width: el.clientWidth || 600,
      height,
      layout: {
        background: { type: ColorType.Solid, color: palette.surface },
        textColor: palette.muted,
        fontFamily: '"JetBrains Mono", ui-monospace, "SF Mono", Menlo, monospace',
        fontSize: 10.5,
        panes: {
          separatorColor: palette.gridline,
          separatorHoverColor: palette.accent,
          enableResize: true,
        },
      },
      grid: {
        vertLines: { color: palette.gridline, style: LineStyle.Dotted },
        horzLines: { color: palette.gridline, style: LineStyle.Dotted },
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: palette.muted, width: 1, style: LineStyle.Dashed, labelBackgroundColor: palette.elevated },
        horzLine: { color: palette.muted, width: 1, style: LineStyle.Dashed, labelBackgroundColor: palette.elevated },
      },
      rightPriceScale: {
        borderColor: palette.gridline,
        scaleMargins: { top: 0.08, bottom: 0.08 },
      },
      timeScale: {
        borderColor: palette.gridline,
        timeVisible: intraday,
        secondsVisible: false,
        rightOffset: intraday ? 12 : 10,
      },
    });

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: palette.candleUp,
      downColor: palette.candleDown,
      wickUpColor: palette.candleUp,
      wickDownColor: palette.candleDown,
      borderVisible: false,
      priceLineVisible: true,
      lastValueVisible: true,
    });

    const zsPrimitive = new ZhongshuBoxesPrimitive(palette);
    candleSeries.attachPrimitive(zsPrimitive);
    const signalCalloutPrimitive = new SignalCalloutPrimitive(palette);
    candleSeries.attachPrimitive(signalCalloutPrimitive);

    /* Strokes (笔): neutral understated silver skeleton so Zhongshu & Segments own color hierarchy */
    const strokeConfirmed = chart.addSeries(LineSeries, {
      color: palette.strokeConfirmed,
      lineWidth: 1,
      lineStyle: LineStyle.Solid,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });

    const strokeUnconfirmed = chart.addSeries(LineSeries, {
      color: palette.strokeUnconfirmed,
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });

    /* Segments (线段): dynamic pool of confirmed segment chains + uncertain dashed tail */
    const segmentUnconfirmed = chart.addSeries(LineSeries, {
      color: palette.segUnconfirmed,
      lineWidth: 2,
      lineStyle: LineStyle.Dashed,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });

    const markersPlugin = createSeriesMarkers(candleSeries, [], { zOrder: "aboveSeries" });

    const macdPane = chart.addPane();
    chart.panes()[0]?.setStretchFactor(0.74);
    macdPane.setStretchFactor(0.26);

    const macdHist = macdPane.addSeries(HistogramSeries, {
      priceLineVisible: false,
      lastValueVisible: false,
      base: 0,
    });
    const macdDif = macdPane.addSeries(LineSeries, {
      color: palette.slots[0],
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });
    const macdDea = macdPane.addSeries(LineSeries, {
      color: palette.slots[3],
      lineWidth: 1,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });

    const onCrosshair = (param: MouseEventParams<Time>) => {
      if (programmaticCrosshairRef.current) return;
      if (!param.time || !param.point) {
        setHoveredBar(null);
        onHoverDateRef.current?.(null);
        return;
      }
      const hit = byTimeKeyRef.current.get(timeKey(param.time)) ?? null;
      setHoveredBar(hit);
      if (hit) {
        const ymd = hit.label.slice(0, 10);
        onHoverDateRef.current?.(/^\d{4}-\d{2}-\d{2}$/.test(ymd) ? ymd : null);
      } else {
        onHoverDateRef.current?.(null);
      }
    };
    chart.subscribeCrosshairMove(onCrosshair);

    const onClick = (param: MouseEventParams<Time>) => {
      const cb = onPickPriceRef.current;
      if (!cb || !param.point) return;
      const bar = param.time ? (byTimeKeyRef.current.get(timeKey(param.time)) ?? null) : null;
      const coordPrice = candleSeries.coordinateToPrice(param.point.y);
      const picked =
        typeof coordPrice === "number" && Number.isFinite(coordPrice) && coordPrice > 0
          ? coordPrice
          : bar?.close ?? null;
      if (picked !== null && picked > 0) {
        cb(picked, bar);
      }
    };
    chart.subscribeClick(onClick);

    const observedEls = new WeakSet<Element>();
    const observePaneTargets = (observer: ResizeObserver) => {
      for (const pane of chart.panes()) {
        const paneEl = pane.getHTMLElement();
        if (!paneEl) continue;
        if (!observedEls.has(paneEl)) {
          observer.observe(paneEl);
          observedEls.add(paneEl);
        }
        for (const target of paneEl.querySelectorAll("td, canvas")) {
          if (!observedEls.has(target)) {
            observer.observe(target);
            observedEls.add(target);
          }
        }
      }
    };

    const computeMacdMaxWidth = (containerWidth: number): number | null => {
      const panePlotW = chart.paneSize(1)?.width ?? 0;
      const rightScaleW = Math.max(
        chart.priceScale("right", 0)?.width() ?? 0,
        chart.priceScale("right", 1)?.width() ?? 0,
      );
      const fromContainer = containerWidth > 0 && rightScaleW > 0 ? containerWidth - rightScaleW : 0;
      let plotW = 0;
      if (panePlotW > 0 && fromContainer > 0) {
        plotW = Math.min(panePlotW, fromContainer);
      } else {
        plotW = panePlotW || fromContainer;
      }
      if (plotW <= 0) return null;
      /* Overlay sits at left: 8px; keep 8px clearance before the right price scale */
      return Math.max(0, Math.floor(plotW) - 16);
    };

    let ro: ResizeObserver | null = null;
    const syncMacdOverlay = () => {
      if (ro) observePaneTargets(ro);
      const containerRect = el.getBoundingClientRect();
      if (containerRect.height <= 0) return;
      const nextMaxWidth = computeMacdMaxWidth(containerRect.width);
      const paneEl = macdPane.getHTMLElement();
      if (paneEl) {
        const paneRect = paneEl.getBoundingClientRect();
        if (paneRect.height > 0) {
          const nextTop = Math.max(0, Math.round(paneRect.top - containerRect.top));
          const nextVisible = paneRect.height >= 28 && (nextMaxWidth === null || nextMaxWidth >= 48);
          setMacdOverlay((prev) =>
            prev.top === nextTop && prev.maxWidth === nextMaxWidth && prev.visible === nextVisible
              ? prev
              : { top: nextTop, maxWidth: nextMaxWidth, visible: nextVisible },
          );
          return;
        }
      }
      const mainHeight = chart.panes()[0]?.getHeight() ?? 0;
      const macdHeight = macdPane.getHeight();
      if (mainHeight > 0) {
        const nextTop = Math.round(mainHeight);
        const nextVisible =
          (macdHeight <= 0 || macdHeight >= 28) && (nextMaxWidth === null || nextMaxWidth >= 48);
        setMacdOverlay((prev) =>
          prev.top === nextTop && prev.maxWidth === nextMaxWidth && prev.visible === nextVisible
            ? prev
            : { top: nextTop, maxWidth: nextMaxWidth, visible: nextVisible },
        );
      }
    };
    syncMacdOverlayRef.current = syncMacdOverlay;

    ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        if (entry.target === el && entry.contentRect.width > 0) {
          chart.applyOptions({ width: Math.floor(entry.contentRect.width) });
        }
      }
      syncMacdOverlay();
    });
    ro.observe(el);
    observePaneTargets(ro);
    const rafId = window.requestAnimationFrame(syncMacdOverlay);

    chartRef.current = chart;
    candleRef.current = candleSeries;
    strokeConfirmedRef.current = strokeConfirmed;
    strokeUnconfirmedRef.current = strokeUnconfirmed;
    segmentConfirmedPoolRef.current = [];
    segmentUnconfirmedRef.current = segmentUnconfirmed;
    macdHistRef.current = macdHist;
    macdDifRef.current = macdDif;
    macdDeaRef.current = macdDea;
    markersRef.current = markersPlugin;
    zsPrimitiveRef.current = zsPrimitive;
    signalCalloutRef.current = signalCalloutPrimitive;

    return () => {
      window.cancelAnimationFrame(rafId);
      ro.disconnect();
      syncMacdOverlayRef.current = null;
      chart.unsubscribeCrosshairMove(onCrosshair);
      chart.unsubscribeClick(onClick);
      markersPlugin.detach();
      candleSeries.detachPrimitive(signalCalloutPrimitive);
      candleSeries.detachPrimitive(zsPrimitive);
      chart.remove();
      chartRef.current = null;
      candleRef.current = null;
      strokeConfirmedRef.current = null;
      strokeUnconfirmedRef.current = null;
      segmentConfirmedPoolRef.current = [];
      segmentUnconfirmedRef.current = null;
      macdHistRef.current = null;
      macdDifRef.current = null;
      macdDeaRef.current = null;
      markersRef.current = null;
      zsPrimitiveRef.current = null;
      signalCalloutRef.current = null;
      priceLinesRef.current = [];
      prevBarCountRef.current = 0;
      prevFirstTimeRef.current = "";
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [intraday, height]);

  /* Recalculate width cleanly when Keep-Alive screen transitions back to visible */
  useEffect(() => {
    if (!active) return;
    const el = containerRef.current;
    const chart = chartRef.current;
    if (el && chart && el.clientWidth > 0) {
      chart.applyOptions({ width: Math.floor(el.clientWidth) });
    }
    const rafId = window.requestAnimationFrame(() => syncMacdOverlayRef.current?.());
    return () => window.cancelAnimationFrame(rafId);
  }, [active]);

  /* Sync theme palette dynamically */
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    chart.applyOptions({
      layout: {
        background: { type: ColorType.Solid, color: palette.surface },
        textColor: palette.muted,
        panes: {
          separatorColor: palette.gridline,
          separatorHoverColor: palette.accent,
        },
      },
      grid: {
        vertLines: { color: palette.gridline },
        horzLines: { color: palette.gridline },
      },
      rightPriceScale: { borderColor: palette.gridline },
      timeScale: { borderColor: palette.gridline },
      crosshair: {
        vertLine: { color: palette.muted, labelBackgroundColor: palette.elevated },
        horzLine: { color: palette.muted, labelBackgroundColor: palette.elevated },
      },
    });
    candleRef.current?.applyOptions({
      upColor: palette.candleUp,
      downColor: palette.candleDown,
      wickUpColor: palette.candleUp,
      wickDownColor: palette.candleDown,
    });
    strokeConfirmedRef.current?.applyOptions({ color: palette.strokeConfirmed });
    strokeUnconfirmedRef.current?.applyOptions({ color: palette.strokeUnconfirmed });
    for (const segSeries of segmentConfirmedPoolRef.current) {
      segSeries.applyOptions({ color: palette.segConfirmed });
    }
    segmentUnconfirmedRef.current?.applyOptions({ color: palette.segUnconfirmed });
    macdDifRef.current?.applyOptions({ color: palette.slots[0] });
    macdDeaRef.current?.applyOptions({ color: palette.slots[3] });
    zsPrimitiveRef.current?.setPalette(palette);
    signalCalloutRef.current?.setPalette(palette);
  }, [palette]);

  /* Push base candle & MACD data */
  useEffect(() => {
    const candle = candleRef.current;
    if (!candle) return;

    candle.applyOptions({ priceFormat: dynamicFormats.price });
    strokeConfirmedRef.current?.applyOptions({ priceFormat: dynamicFormats.price });
    strokeUnconfirmedRef.current?.applyOptions({ priceFormat: dynamicFormats.price });
    for (const segSeries of segmentConfirmedPoolRef.current) {
      segSeries.applyOptions({ priceFormat: dynamicFormats.price });
    }
    segmentUnconfirmedRef.current?.applyOptions({ priceFormat: dynamicFormats.price });
    macdHistRef.current?.applyOptions({ priceFormat: dynamicFormats.macd });
    macdDifRef.current?.applyOptions({ priceFormat: dynamicFormats.macd });
    macdDeaRef.current?.applyOptions({ priceFormat: dynamicFormats.macd });

    candle.setData(prepared.candles);
    macdHistRef.current?.setData(prepared.macdHist);
    macdDifRef.current?.setData(prepared.macdDif);
    macdDeaRef.current?.setData(prepared.macdDea);

    const firstKey = prepared.bars[0] ? timeKey(prepared.bars[0].time) : "";
    if (
      prepared.bars.length > 0 &&
      (firstKey !== prevFirstTimeRef.current || Math.abs(prepared.bars.length - prevBarCountRef.current) > 5)
    ) {
      prevFirstTimeRef.current = firstKey;
      prevBarCountRef.current = prepared.bars.length;
      const total = prepared.bars.length;
      const visibleWindow = intraday ? Math.min(total, 150) : Math.min(total, 220);
      const rightPad = intraday ? 12 : 10;
      chartRef.current?.timeScale().setVisibleLogicalRange({
        from: Math.max(0, total - visibleWindow),
        to: total + rightPad,
      });
    }
    const rafId = window.requestAnimationFrame(() => syncMacdOverlayRef.current?.());
    return () => window.cancelAnimationFrame(rafId);
  }, [prepared, dynamicFormats, intraday, height]);

  /* Push Chanlun structural overlays independently (multi-chain confirmed segments across gaps) */
  useEffect(() => {
    const chart = chartRef.current;
    if (!candleRef.current || !chart) return;
    strokeConfirmedRef.current?.setData(showStrokes ? prepared.confirmedStrokes : []);
    strokeUnconfirmedRef.current?.setData(showStrokes ? prepared.unconfirmedStroke : []);

    const chains = showSegments ? prepared.confirmedSegmentChains : [];
    const pool = segmentConfirmedPoolRef.current;
    while (pool.length < chains.length) {
      pool.push(
        chart.addSeries(LineSeries, {
          color: palette.segConfirmed,
          lineWidth: 2,
          lineStyle: LineStyle.Solid,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: false,
          priceFormat: dynamicFormats.price,
        }),
      );
    }
    for (let i = 0; i < pool.length; i++) {
      pool[i]?.setData(chains[i] ?? []);
    }

    segmentUnconfirmedRef.current?.setData(showSegments ? prepared.unconfirmedSegments : []);

    zsPrimitiveRef.current?.setBoxes(visibleZhongshuBoxes);
    zsPrimitiveRef.current?.setVisible(visibleZhongshuBoxes.length > 0);
    markersRef.current?.setMarkers(showMarkers ? prepared.markers : []);
    signalCalloutRef.current?.setItem(showMarkers ? prepared.signalCallout : null);
  }, [prepared, palette.segConfirmed, dynamicFormats.price, showStrokes, showSegments, visibleZhongshuBoxes, showMarkers, intraday, height]);

  /* Apply synchronized crosshair AFTER candle data is pushed; clear stale crosshair when date is absent */
  useEffect(() => {
    const chart = chartRef.current;
    const candle = candleRef.current;
    if (!chart || !candle) return;
    programmaticCrosshairRef.current = true;
    try {
      const matched = syncDate ? (barByDateMap.get(syncDate) ?? null) : null;
      if (!matched) {
        chart.clearCrosshairPosition();
        setHoveredBar(null);
      } else {
        chart.setCrosshairPosition(matched.close, matched.time, candle);
        setHoveredBar(matched);
      }
    } finally {
      programmaticCrosshairRef.current = false;
    }
  }, [syncDate, barByDateMap, prepared.candles]);

  /* Update Zhongshu ZG/ZD reference lines + optional user-requested Trade Plan R:R ruler */
  useEffect(() => {
    const candle = candleRef.current;
    if (!candle) return;
    for (const pl of priceLinesRef.current) {
      candle.removePriceLine(pl);
    }
    priceLinesRef.current = [];

    const addLine = (
      price: number | null | undefined,
      lineTitle: string,
      color: string,
      style: LineStyle,
      lineWidth: 1 | 2 = 1,
    ) => {
      if (typeof price !== "number" || !Number.isFinite(price) || price <= 0) return;
      priceLinesRef.current.push(
        candle.createPriceLine({
          price,
          color,
          lineWidth,
          lineStyle: style,
          axisLabelVisible: true,
          title: lineTitle,
        }),
      );
    };

    const latestStrokeZs = prepared.latestStrokeZhongshu;
    if (showStrokeZhongshu && latestStrokeZs) {
      addLine(latestStrokeZs.zg, `Z${latestStrokeZs.zs_id}·ZG`, palette.zsStrokeBorder, LineStyle.Dotted, 1);
      addLine(latestStrokeZs.zd, `Z${latestStrokeZs.zs_id}·ZD`, palette.zsStrokeBorder, LineStyle.Dotted, 1);
    }

    const latestSegmentZs = prepared.latestSegmentZhongshu;
    if (showSegmentZhongshu && latestSegmentZs) {
      addLine(latestSegmentZs.zg, `S${latestSegmentZs.zs_id}·ZG`, palette.zsSegBorder, LineStyle.Dotted, 1);
      addLine(latestSegmentZs.zd, `S${latestSegmentZs.zs_id}·ZD`, palette.zsSegBorder, LineStyle.Dotted, 1);
    }

    if (planOverlay) {
      addLine(planOverlay.entry, "计划入场", palette.accent, LineStyle.Dashed, 1);
      addLine(planOverlay.stop30m, "战术止损", palette.bear, LineStyle.Dashed, 1);
      addLine(planOverlay.target, "目标位", palette.bull, LineStyle.Dashed, 1);
    }
  }, [
    prepared.latestStrokeZhongshu,
    prepared.latestSegmentZhongshu,
    palette,
    showStrokeZhongshu,
    showSegmentZhongshu,
    planOverlay,
    intraday,
    height,
  ]);

  const handleResetZoom = () => {
    const total = prepared.bars.length;
    if (total === 0) return;
    const visibleWindow = intraday ? Math.min(total, 150) : Math.min(total, 220);
    const rightPad = intraday ? 12 : 10;
    chartRef.current?.timeScale().setVisibleLogicalRange({
      from: Math.max(0, total - visibleWindow),
      to: total + rightPad,
    });
  };

  const lastCloseVal = chanlun?.last_close ?? prepared.bars[prepared.bars.length - 1]?.close ?? null;
  const engineIsSegment = chanlun?.zhongshu_level === "segment";
  const latestStrokeZs = prepared.latestStrokeZhongshu;
  const latestSegmentZs = prepared.latestSegmentZhongshu;

  /* Align HUD Zhongshu telemetry strictly with the currently visible layer(s) */
  const hudPrimary = useMemo(() => {
    if (showStrokeZhongshu && !showSegmentZhongshu) {
      return latestStrokeZs
        ? {
            prefix: `笔枢 Z${latestStrokeZs.zs_id}`,
            zs: latestStrokeZs,
            pos: computePosVsZs(lastCloseVal, latestStrokeZs),
            muted: false,
          }
        : null;
    }
    if (showSegmentZhongshu && !showStrokeZhongshu) {
      return latestSegmentZs
        ? {
            prefix: `段枢 S${latestSegmentZs.zs_id}`,
            zs: latestSegmentZs,
            pos: computePosVsZs(lastCloseVal, latestSegmentZs),
            muted: false,
          }
        : null;
    }
    if (showStrokeZhongshu && showSegmentZhongshu) {
      if (engineIsSegment && latestSegmentZs) {
        return {
          prefix: `段枢 S${latestSegmentZs.zs_id}`,
          zs: latestSegmentZs,
          pos: computePosVsZs(lastCloseVal, latestSegmentZs),
          muted: false,
        };
      }
      if (latestStrokeZs) {
        return {
          prefix: `笔枢 Z${latestStrokeZs.zs_id}`,
          zs: latestStrokeZs,
          pos: computePosVsZs(lastCloseVal, latestStrokeZs),
          muted: false,
        };
      }
      if (latestSegmentZs) {
        return {
          prefix: `段枢 S${latestSegmentZs.zs_id}`,
          zs: latestSegmentZs,
          pos: computePosVsZs(lastCloseVal, latestSegmentZs),
          muted: false,
        };
      }
      return null;
    }
    const fallbackZs = chanlun?.latest_zhongshu ?? null;
    return fallbackZs
      ? {
          prefix: engineIsSegment ? `引擎主枢(段 S${fallbackZs.zs_id})` : `引擎主枢(笔 Z${fallbackZs.zs_id})`,
          zs: fallbackZs,
          pos: chanlun?.price_vs_zhongshu ?? computePosVsZs(lastCloseVal, fallbackZs),
          muted: true,
        }
      : null;
  }, [
    showStrokeZhongshu,
    showSegmentZhongshu,
    latestStrokeZs,
    latestSegmentZs,
    engineIsSegment,
    lastCloseVal,
    chanlun?.latest_zhongshu,
    chanlun?.price_vs_zhongshu,
  ]);

  const hudSecondary = useMemo(() => {
    if (!(showStrokeZhongshu && showSegmentZhongshu)) return null;
    if (engineIsSegment && latestSegmentZs && latestStrokeZs) {
      return { prefix: `笔枢 Z${latestStrokeZs.zs_id}`, zs: latestStrokeZs };
    }
    if (!engineIsSegment && latestStrokeZs && latestSegmentZs) {
      return { prefix: `段枢 S${latestSegmentZs.zs_id}`, zs: latestSegmentZs };
    }
    return null;
  }, [showStrokeZhongshu, showSegmentZhongshu, engineIsSegment, latestSegmentZs, latestStrokeZs]);

  const mom = chanlun?.momentum_assessment;
  const latestStroke = chanlun?.all_strokes?.[chanlun.all_strokes.length - 1];

  return (
      <section
      className={`card flex flex-col overflow-hidden ${isFullscreen ? "h-screen" : ""} ${pickHint ? "ring-1 ring-accent" : ""}`}
      aria-label={title}
    >
      {/* Single-Row Precision Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline px-3 py-2">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <h2 className="m-0 text-[13px] font-semibold tracking-tight text-ink">{title}</h2>
          {chanlun?.macro_structure ? (
            <span className="rounded border border-hairline-soft bg-sunken px-1.5 py-0.5 text-[13px] text-ink-2">
              {chanlun.macro_structure}
            </span>
          ) : null}
          {chanlun?.zhongshu_level_label ? (
            engineIsSegment && !showSegmentZhongshu ? (
              <button
                type="button"
                onClick={() => {
                  segUserToggledRef.current = true;
                  setShowSegmentZhongshu(true);
                }}
                className="rounded border border-warning/45 bg-warning/12 px-1.5 py-0.5 text-[13px] font-medium text-warning transition-colors hover:bg-warning/20"
                title="当前引擎主判已升级至线段中枢，点击立即叠加段枢图层"
              >
                {chanlun.zhongshu_level_label} · 叠加段枢
              </button>
            ) : (
              <span className="rounded border border-hairline-soft bg-sunken px-1.5 py-0.5 text-[13px] text-muted">
                {chanlun.zhongshu_level_label}
              </span>
            )
          ) : null}
        </div>

        {!hideLayerToolbar ? <div className="flex flex-wrap items-center gap-1" role="group" aria-label={`${title} 图层开关`}>
          <button type="button" className="chip px-2" aria-pressed={showStrokes} onClick={() => setShowStrokes((v) => !v)}>
            <span
              className="inline-block h-1.5 w-2 rounded-xs"
              style={{ backgroundColor: palette.strokeUnconfirmed }}
              aria-hidden="true"
            />
            <span>笔</span>
          </button>
          <button
            type="button"
            className="chip px-2"
            aria-pressed={showStrokeZhongshu}
            onClick={() => setShowStrokeZhongshu((v) => !v)}
            title={`显示/隐藏笔中枢（当前 ${prepared.strokeZhongshuBoxes.length} 个）`}
          >
            <Layers className="h-3 w-3" style={{ color: palette.zsStrokeBorder }} aria-hidden="true" />
            <span>笔枢</span>
          </button>
          <button type="button" className="chip px-2" aria-pressed={showSegments} onClick={() => setShowSegments((v) => !v)}>
            <span
              className="inline-block h-1.5 w-2 rounded-xs"
              style={{ backgroundColor: palette.segConfirmed }}
              aria-hidden="true"
            />
            <span>线段</span>
          </button>
          <button
            type="button"
            className="chip px-2"
            aria-pressed={showSegmentZhongshu}
            onClick={() => {
              segUserToggledRef.current = true;
              setShowSegmentZhongshu((v) => !v);
            }}
            title={
              engineIsSegment
                ? `显示/隐藏线段中枢（当前 ${prepared.segmentZhongshuBoxes.length} 个 · 引擎主判已升级至段枢）`
                : `显示/隐藏线段中枢（当前 ${prepared.segmentZhongshuBoxes.length} 个）`
            }
          >
            <Layers className="h-3 w-3" style={{ color: palette.zsSegBorder }} aria-hidden="true" />
            <span>段枢</span>
            {engineIsSegment ? (
              <span
                className="inline-block h-1.5 w-1.5 rounded-full"
                style={{ backgroundColor: palette.zsSegBorder }}
                aria-hidden="true"
              />
            ) : null}
          </button>
          <button type="button" className="chip px-2" aria-pressed={showMarkers} onClick={() => setShowMarkers((v) => !v)}>
            <span>信号</span>
          </button>
        </div> : null}

        <div className="flex items-center gap-1">
          <button
            type="button"
            className="btn btn-ghost btn-sm px-1.5"
            aria-pressed={showTable}
            aria-label="缠论笔与中枢坐标对照表"
            onClick={() => setShowTable((v) => !v)}
            title="切换缠论笔与中枢坐标无障碍对照表"
          >
            <Table2 className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-sm px-1.5"
            onClick={handleResetZoom}
            aria-label="重置视图缩放"
            title="重置缩放至最近结构视口"
          >
            <Maximize2 className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
          <button type="button" className="btn btn-ghost btn-sm px-1.5" onClick={() => void toggleFullscreen().catch(() => undefined)} aria-label={isFullscreen ? "退出全屏" : "全屏"} title={isFullscreen ? "退出全屏" : "全屏"}>
            <Expand className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        </div>
      </div>

      {/* Compact Monospace Readout & Structural Telemetry Strip (fixed 2-row height prevents vertical jitter) */}
      <div className="flex flex-col gap-0.5 border-b border-hairline-soft bg-sunken/70 px-3 py-1 font-mono text-[13px]">
        <div className="tnum no-scrollbar flex h-[18px] items-center gap-x-2.5 overflow-x-auto whitespace-nowrap leading-[18px] text-ink-2">
          {displayBar ? (
            <>
              <span className="shrink-0 text-muted" title={displayBar.label}>
                {shortTime(displayBar.label)}
              </span>
              <span className="shrink-0">
                O <strong className="font-medium text-ink">{fmtPrice(displayBar.open)}</strong>
              </span>
              <span className="shrink-0">
                H <strong className="font-medium text-ink">{fmtPrice(displayBar.high)}</strong>
              </span>
              <span className="shrink-0">
                L <strong className="font-medium text-ink">{fmtPrice(displayBar.low)}</strong>
              </span>
              <span className="shrink-0">
                C <strong className="font-semibold text-ink">{fmtPrice(displayBar.close)}</strong>
              </span>
            </>
          ) : (
            <span className="font-sans text-muted">暂无 K 线数据</span>
          )}
        </div>

        <div className="tnum no-scrollbar flex h-[18px] items-center gap-x-2.5 overflow-x-auto whitespace-nowrap font-sans text-[13px] leading-[18px] text-muted">
          {hudPrimary ? (
            <span className={`shrink-0 ${hudPrimary.muted ? "opacity-75" : ""}`}>
              {hudPrimary.prefix}{" "}
              <span className="font-mono text-ink-2">
                [{fmtPrice(hudPrimary.zs.zd)}, {fmtPrice(hudPrimary.zs.zg)}]
              </span>{" "}
              · {fmtPosVsZs(hudPrimary.pos)}
            </span>
          ) : (
            <span className="shrink-0">未成中枢</span>
          )}
          {hudSecondary ? (
            <span className="shrink-0 text-muted/85">
              {hudSecondary.prefix}{" "}
              <span className="font-mono">
                [{fmtPrice(hudSecondary.zs.zd)}, {fmtPrice(hudSecondary.zs.zg)}]
              </span>
            </span>
          ) : null}
          {latestStroke?.strength_tier ? (
            <span className="shrink-0">
              近笔：{latestStroke.direction === "up" ? "↑" : "↓"}
              {latestStroke.strength_tier}
            </span>
          ) : null}
          {mom?.verdict ? <span className="shrink-0">{fmtMomentumVerdict(mom.verdict)}</span> : null}
        </div>
      </div>

      {/* Canvas Container */}
      <div className={`relative w-full ${onPickPrice ? "cursor-crosshair" : ""}`}>
        {pickHint ? (
          <div className="pointer-events-none absolute top-2 left-3 z-10 inline-flex items-center gap-1.5 rounded border border-accent/45 bg-surface/92 px-2.5 py-1 text-[13px] font-medium text-ink shadow-sm backdrop-blur-xs">
            <Crosshair className="h-3.5 w-3.5 text-accent" aria-hidden="true" />
            <span>{pickHint}（点击 K 线画布取价 · Esc 取消）</span>
          </div>
        ) : null}
        {displayBar && prepared.bars.length > 0 && macdOverlay.visible ? (
          <div
            className="tnum pointer-events-none absolute left-2 z-[5] flex items-center gap-x-2 overflow-hidden whitespace-nowrap rounded bg-surface/80 px-1.5 py-0.5 font-mono text-[12px] leading-tight backdrop-blur-[1px]"
            style={{
              top: `${macdOverlay.top + 4}px`,
              maxWidth: macdOverlay.maxWidth !== null ? `${macdOverlay.maxWidth}px` : "calc(100% - 96px)",
            }}
            aria-label="MACD 指标读数"
          >
            <span className="shrink-0 font-sans text-[12px] text-muted">MACD</span>
            <span className="shrink-0 text-slot1">DIF {fmtFixed(displayBar.dif, dynamicFormats.macdDp, true)}</span>
            <span className="shrink-0 text-slot4">DEA {fmtFixed(displayBar.dea, dynamicFormats.macdDp, true)}</span>
            <span
              className={`shrink-0 ${
                macdHistText.startsWith("-")
                  ? "text-bear"
                  : macdHistText.startsWith("+")
                    ? "text-bull"
                    : "text-muted"
              }`}
            >
              HIST {macdHistText}
            </span>
          </div>
        ) : null}
        <div ref={containerRef} className="w-full" style={{ height: isFullscreen ? "calc(100vh - 74px)" : `${height}px` }} />
        {prepared.bars.length === 0 ? (
          <div className="absolute inset-0 z-10 flex items-center justify-center bg-surface/90 p-6 text-center">
            <div className="flex max-w-md flex-col items-center gap-2">
              <strong className="text-lg font-semibold text-ink">暂无K线数据</strong>
              <span className="text-[13px] text-ink-2">
                {chanlun?.error ? `行情加载提示：${chanlun.error}` : "当前周期暂无可用 K 线样本"}
              </span>
              {onRetry ? <button type="button" className="btn btn-sm btn-primary mt-1" onClick={onRetry}>重试加载</button> : null}
            </div>
          </div>
        ) : null}
      </div>

      {/* Accessible Coordinate Table View */}
      {showTable ? (
        <div className="border-t border-hairline p-3">
          <div className="mb-2 flex items-center justify-between text-[13px] text-muted">
            <span>中枢与近期严格笔坐标明细</span>
            <span className="font-mono text-[13px]">
              笔中枢 {prepared.strokeZhongshuBoxes.length} · 线段中枢 {prepared.segmentZhongshuBoxes.length} ·{" "}
              {(chanlun?.all_strokes ?? []).length} 笔 · {(chanlun?.all_segments ?? []).length} 线段
            </span>
          </div>
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            <div tabIndex={0} role="region" aria-label={`${title} 中枢区间列表`} className="table-wrapper max-h-52">
              <table className="data-table">
                <thead>
                  <tr>
                    <th scope="col">中枢标识</th>
                    <th scope="col">演化与延伸</th>
                    <th scope="col" className="num">
                      ZD 下沿
                    </th>
                    <th scope="col" className="num">
                      ZG 上沿
                    </th>
                    <th scope="col">核心 / 延伸时间</th>
                  </tr>
                </thead>
                <tbody>
                  {tableZhongshuBoxes.length === 0 ? (
                    <tr>
                      <th scope="row">无</th>
                      <td data-label="演化与延伸">—</td>
                      <td data-label="ZD 下沿" className="num">
                        —
                      </td>
                      <td data-label="ZG 上沿" className="num">
                        —
                      </td>
                      <td data-label="核心 / 延伸时间">尚未形成中枢</td>
                    </tr>
                  ) : (
                    tableZhongshuBoxes.map((z) => (
                      <tr key={z.key}>
                        <th scope="row">{z.label}</th>
                        <td data-label="演化与延伸" className="text-[13px]">
                          <span className="text-ink-2">{fmtRelationLabel(z.relationToPrev)}</span>
                          <span className="ml-1.5 text-muted">{fmtExtensionLabel(z)}</span>
                        </td>
                        <td data-label="ZD 下沿" className="num">
                          {fmtPrice(z.zd)}
                        </td>
                        <td data-label="ZG 上沿" className="num">
                          {fmtPrice(z.zg)}
                        </td>
                        <td data-label="核心 / 延伸时间" className="font-mono text-[13px] text-muted">
                          <div>
                            核心 {z.startLabel ?? "—"} → {z.coreEndLabel ?? "—"}
                          </div>
                          {z.extEndLabel ? (
                            <div className="text-[12px] opacity-80">
                              延伸至 {z.extEndLabel}
                              {z.nineUpgradeLabel ? ` (九段 ${z.nineUpgradeLabel})` : ""}
                            </div>
                          ) : null}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>

            <div tabIndex={0} role="region" aria-label={`${title} 最近严格笔列表`} className="table-wrapper max-h-52">
              <table className="data-table">
                <thead>
                  <tr>
                    <th scope="col">方向/状态</th>
                    <th scope="col" className="num">
                      起点→终点
                    </th>
                    <th scope="col" className="num">
                      幅度
                    </th>
                    <th scope="col">笔强弱</th>
                  </tr>
                </thead>
                <tbody>
                  {(chanlun?.all_strokes ?? [])
                    .slice(-8)
                    .reverse()
                    .map((s, idx) => (
                      <tr key={`${s.start_date}-${idx}`}>
                        <th scope="row">
                          <span className={s.direction === "up" ? "text-bull" : "text-bear"}>
                            {s.direction === "up" ? "↑ 向上笔" : "↓ 向下笔"}
                          </span>
                          {!s.is_confirmed ? <span className="text-muted"> (未完)</span> : null}
                        </th>
                        <td data-label="起点→终点" className="num">
                          {fmtPrice(s.start_price)} → {fmtPrice(s.end_price)}
                        </td>
                        <td data-label="幅度" className="num">
                          {fmtPct(s.pct_change, 2, true)}
                        </td>
                        <td data-label="笔强弱" className="text-muted">
                          {s.strength_tier || `${s.raw_bars ?? "—"}K`}
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      ) : null}
    </section>
  );
}
