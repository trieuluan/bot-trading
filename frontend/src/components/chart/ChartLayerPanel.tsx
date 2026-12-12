import { ChevronDown, Layers, Pin, RotateCcw, X } from 'lucide-react';
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import type { StrategyId } from '../../types/brain';

export type ChartLayerKey =
  | 'fibZone'
  | 'keyLevel'
  | 'swingMarkers'
  | 'confluenceZone'
  | 'trailActivate'
  | 'roomToRun'
  | 'atrBand'
  | 'bbSqueeze'
  | 'qScore';

export type ChartLayerToggles = Record<ChartLayerKey, boolean>;

export const DEFAULT_CHART_LAYERS: ChartLayerToggles = {
  fibZone: false,
  keyLevel: false,
  swingMarkers: false,
  confluenceZone: false,
  trailActivate: false,
  roomToRun: false,
  atrBand: false,
  bbSqueeze: false,
  qScore: false,
};

export type ChartLayerGroupId = 'structure' | 'management' | 'volatility' | 'quality';

export interface ChartLayerDef {
  key: ChartLayerKey;
  label: string;
  shortLabel: string;
  swatch: string;
}

export interface ChartLayerGroupDef {
  id: ChartLayerGroupId;
  title: string;
  dotColor: string;
  layers: ChartLayerDef[];
}

export const CHART_LAYER_GROUPS: ChartLayerGroupDef[] = [
  {
    id: 'structure',
    title: 'Cấu trúc',
    dotColor: 'var(--info)',
    layers: [
      { key: 'fibZone', label: 'Fib Zone (0.50–0.618)', shortLabel: 'Fib Zone', swatch: '#38bdf8' },
      { key: 'keyLevel', label: 'Key Level / Pivot', shortLabel: 'Key Level', swatch: '#fbbf24' },
      { key: 'swingMarkers', label: 'Swing High / Low', shortLabel: 'Swing H/L', swatch: '#cbd5e1' },
      { key: 'confluenceZone', label: 'Confluence Zone', shortLabel: 'Confluence', swatch: '#a78bfa' },
    ],
  },
  {
    id: 'management',
    title: 'Quản lý',
    dotColor: 'var(--bull)',
    layers: [
      { key: 'trailActivate', label: 'Trail Activate Level (R)', shortLabel: 'Trail R', swatch: '#38bdf8' },
      { key: 'roomToRun', label: 'Room-to-Run Zone', shortLabel: 'Room-to-Run', swatch: '#34d399' },
    ],
  },
  {
    id: 'volatility',
    title: 'Volatility',
    dotColor: 'var(--violet)',
    layers: [
      { key: 'atrBand', label: 'ATR Band (14 × 1.5)', shortLabel: 'ATR Band', swatch: '#38bdf8' },
      { key: 'bbSqueeze', label: 'BB Squeeze highlight', shortLabel: 'BB Squeeze', swatch: '#a78bfa' },
    ],
  },
  {
    id: 'quality',
    title: 'Chất lượng',
    dotColor: 'var(--warn)',
    layers: [
      { key: 'qScore', label: 'Q Score 4 trụ (Marker)', shortLabel: 'Q Score', swatch: '#fbbf24' },
    ],
  },
];

export const LAYER_META_BY_KEY: Record<ChartLayerKey, ChartLayerDef> = CHART_LAYER_GROUPS.reduce(
  (acc, group) => {
    for (const layer of group.layers) {
      acc[layer.key] = layer;
    }
    return acc;
  },
  {} as Record<ChartLayerKey, ChartLayerDef>,
);

export interface StrategyPresetDef {
  id: StrategyId;
  subtitle: string;
  layers: ChartLayerKey[];
}

export const STRATEGY_LAYER_PRESETS: StrategyPresetDef[] = [
  {
    id: 'donchian_ts_momentum',
    subtitle: 'Breakout Momentum',
    layers: ['trailActivate', 'roomToRun', 'atrBand'],
  },
  {
    id: 'ema_pullback',
    subtitle: 'Structure Pullback',
    layers: ['fibZone', 'confluenceZone', 'keyLevel'],
  },
  {
    id: 'bb_squeeze_breakout',
    subtitle: 'Volatility Squeeze',
    layers: ['bbSqueeze', 'atrBand', 'roomToRun'],
  },
  {
    id: 'rsi2_mean_reversion',
    subtitle: 'Mean Reversion',
    layers: ['keyLevel', 'atrBand', 'swingMarkers'],
  },
];

export const INSPECT_AUTO_LAYERS: ChartLayerKey[] = [
  'fibZone',
  'keyLevel',
  'confluenceZone',
  'qScore',
];

export function countActiveLayers(layers: ChartLayerToggles): number {
  return Object.values(layers).filter(Boolean).length;
}

export function buildPresetLayers(strategyId: StrategyId): ChartLayerToggles {
  const next = { ...DEFAULT_CHART_LAYERS };
  const preset = STRATEGY_LAYER_PRESETS.find((p) => p.id === strategyId);
  if (preset) {
    for (const key of preset.layers) {
      next[key] = true;
    }
  }
  return next;
}

interface StrategyPresetDropdownProps {
  activePreset: StrategyId | null;
  autoSyncEnabled?: boolean;
  onSelectPreset: (strategyId: StrategyId) => void;
  onClearPreset?: () => void;
  compact?: boolean;
  align?: 'left' | 'right';
}

export function StrategyPresetDropdown({
  activePreset,
  autoSyncEnabled = true,
  onSelectPreset,
  onClearPreset,
  compact = false,
  align = 'right',
}: StrategyPresetDropdownProps) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    return () => document.removeEventListener('mousedown', onPointerDown);
  }, [open]);

  return (
    <div ref={wrapRef} className="relative">
      <button
        type="button"
        aria-expanded={open}
        aria-haspopup="menu"
        onClick={() => setOpen((prev) => !prev)}
        className={`inline-flex items-center gap-1.5 rounded-md border font-semibold transition-colors whitespace-nowrap ${
          compact ? 'h-7 w-full justify-between px-2 text-[11px]' : 'h-7 px-2.5 text-[11px]'
        } ${
          open
            ? 'border-[var(--info-border)] bg-[var(--bg-surface-3)] text-[var(--text-primary)]'
            : 'border-[var(--border-base)] bg-[var(--bg-surface-2)] text-[var(--text-primary)] hover:border-[var(--info-border)] hover:bg-[var(--bg-surface-3)]'
        }`}
      >
        <span className="inline-flex min-w-0 items-center gap-1.5">
          <Layers size={12} className="shrink-0 text-[var(--info)]" aria-hidden="true" />
          <span className="text-[var(--text-muted)] font-medium">Preset:</span>
          <span className="truncate font-mono text-[var(--text-primary)]">
            {activePreset ?? 'Thủ công'}
          </span>
          {activePreset && (
            <span className="rounded border border-[var(--info-border)] bg-[var(--info-bg)] px-1 py-0 font-mono text-[9.5px] font-bold text-[var(--info-text)]">
              Auto
            </span>
          )}
        </span>
        <ChevronDown
          size={12}
          className={`shrink-0 text-[var(--text-muted)] transition-transform ${open ? 'rotate-180' : ''}`}
          aria-hidden="true"
        />
      </button>

      {open && (
        <div
          role="menu"
          aria-label="Strategy Layer Presets"
          className={`absolute ${
            align === 'left' ? 'left-0' : 'right-0'
          } top-[calc(100%+6px)] z-50 flex w-[300px] max-w-[calc(100vw-2rem)] flex-col gap-2 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface-1)] p-2.5 shadow-2xl`}
        >
          <div className="flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-2">
            <div>
              <div className="text-xs font-bold text-[var(--text-primary)]">
                Strategy Layer Presets
              </div>
              <div className="text-[10.5px] text-[var(--text-muted)]">
                Tự động bật bộ overlay tương ứng khi chọn chiến thuật
              </div>
            </div>
            <span className="shrink-0 rounded border border-[var(--info-border)] bg-[var(--info-bg)] px-1.5 py-0.5 font-mono text-[10px] font-bold text-[var(--info-text)]">
              {autoSyncEnabled ? 'Auto-sync ON' : 'Manual'}
            </span>
          </div>

          <div className="flex flex-col gap-1.5">
            {STRATEGY_LAYER_PRESETS.map((preset) => {
              const isActive = activePreset === preset.id;
              return (
                <button
                  key={preset.id}
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    onSelectPreset(preset.id);
                    setOpen(false);
                  }}
                  className={`flex flex-col gap-1.5 rounded-md border px-2.5 py-2 text-left transition-colors ${
                    isActive
                      ? 'border-[var(--info-border)] bg-[var(--info-bg)]/60'
                      : 'border-[var(--border-subtle)] bg-[var(--bg-surface-2)]/50 hover:border-[var(--border-strong)] hover:bg-[var(--bg-surface-2)]'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-[11.5px] font-bold text-[var(--text-primary)]">
                      {preset.id}
                    </span>
                    {isActive ? (
                      <span className="rounded border border-[var(--info-border)] bg-[var(--info-bg)] px-1.5 py-0.5 font-mono text-[9.5px] font-bold text-[var(--info-text)]">
                        Đang chọn
                      </span>
                    ) : (
                      <span className="text-[10px] text-[var(--text-muted)]">{preset.subtitle}</span>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-1">
                    {preset.layers.map((layerKey) => {
                      const meta = LAYER_META_BY_KEY[layerKey];
                      return (
                        <span
                          key={layerKey}
                          className="inline-flex items-center gap-1 rounded border border-[var(--border-base)] bg-[var(--bg-surface-1)] px-1.5 py-0.5 text-[10px] font-semibold text-[var(--text-secondary)]"
                        >
                          <span
                            className="size-2 shrink-0 rounded-[2px]"
                            style={{ backgroundColor: meta.swatch }}
                            aria-hidden="true"
                          />
                          <span>{meta.shortLabel}</span>
                        </span>
                      );
                    })}
                  </div>
                </button>
              );
            })}
          </div>

          {activePreset && onClearPreset && (
            <button
              type="button"
              onClick={() => {
                onClearPreset();
                setOpen(false);
              }}
              className="rounded-md border border-[var(--border-base)] bg-[var(--bg-surface-2)] px-2 py-1 text-[11px] font-semibold text-[var(--text-secondary)] hover:bg-[var(--bg-surface-3)] hover:text-[var(--text-primary)]"
            >
              Chuyển về Thủ công
            </button>
          )}
        </div>
      )}
    </div>
  );
}

interface ChartLayerPanelProps {
  layers: ChartLayerToggles;
  autoLayers?: Set<ChartLayerKey>;
  activePreset: StrategyId | null;
  inspectedLabel?: string | null;
  onToggleLayer: (key: ChartLayerKey) => void;
  onToggleGroup: (groupId: ChartLayerGroupId) => void;
  onSelectPreset: (strategyId: StrategyId) => void;
  onClearPreset?: () => void;
  onReset: () => void;
}

function MobileLayersDialog({
  label,
  onClose,
  children,
}: {
  label: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);

  useLayoutEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    dialog.showModal();
    dialog.focus({ preventScroll: true });
    return () => {
      if (dialog.open) dialog.close();
    };
  }, []);

  return (
    <dialog
      ref={ref}
      aria-label={label}
      aria-modal="true"
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onClick={(event) => event.target === event.currentTarget && onClose()}
      className="fixed inset-0 m-0 h-dvh max-h-none w-full max-w-none border-0 bg-transparent p-0 backdrop:bg-black/50"
    >
      <div
        className="flex h-full w-full items-end"
        onClick={(event) => event.target === event.currentTarget && onClose()}
      >
        <div className="w-full">{children}</div>
      </div>
    </dialog>
  );
}

export function ChartLayerPanel({
  layers,
  autoLayers,
  activePreset,
  inspectedLabel = null,
  onToggleLayer,
  onToggleGroup,
  onSelectPreset,
  onClearPreset,
  onReset,
}: ChartLayerPanelProps) {
  const [hovered, setHovered] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [mobile, setMobile] = useState(() => window.matchMedia('(max-width: 767px)').matches);
  const opener = useRef<HTMLButtonElement | null>(null);

  useLayoutEffect(() => {
    if (!pinned && opener.current) {
      opener.current.focus({ preventScroll: true });
      opener.current = null;
    }
  }, [pinned]);

  useEffect(() => {
    const media = window.matchMedia('(max-width: 767px)');
    const update = () => setMobile(media.matches);
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, []);

  const isExpanded = pinned || (!mobile && hovered);
  const activeCount = countActiveLayers(layers);

  const activeGroupDots = CHART_LAYER_GROUPS.filter((g) =>
    g.layers.some((l) => layers[l.key]),
  );

  const modeHint = inspectedLabel
    ? `Auto · ${inspectedLabel}`
    : activePreset
      ? 'Preset'
      : 'Hover mở';

  const panel = (
        <div className="flex max-h-[85dvh] flex-col gap-1.5 overflow-y-auto rounded-t-2xl border border-[var(--border-strong)] bg-[var(--bg-surface-1)] p-4 pb-[max(1rem,env(safe-area-inset-bottom))] shadow-2xl md:max-h-none md:overflow-visible md:rounded-none md:border-0 md:bg-transparent md:p-2.5 md:shadow-none">
          <div className="mx-auto h-1 w-10 shrink-0 rounded-full bg-[var(--border-strong)] md:hidden" aria-hidden="true" />
          {/* Header */}
          <div className="flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] pb-1.5">
            <div className="flex min-w-0 items-center gap-1.5 whitespace-nowrap text-xs font-bold text-[var(--text-primary)]">
              <Layers size={13} className="shrink-0 text-[var(--info)]" aria-hidden="true" />
              <span>Chart Layers</span>
              <span
                className={`shrink-0 rounded-full border px-1.5 py-0 font-mono text-[10px] font-bold tabular-nums ${
                  activeCount > 0
                    ? 'border-[var(--info-border)] bg-[var(--info-bg)] text-[var(--info-text)]'
                    : 'border-[var(--border-base)] bg-[var(--bg-surface-2)] text-[var(--text-secondary)]'
                }`}
              >
                {activeCount}/9
              </span>
            </div>
            <div className="flex shrink-0 items-center gap-1">
              <button
                type="button"
                onClick={() => setPinned((p) => !p)}
                aria-pressed={pinned}
                className={`hidden items-center gap-1 whitespace-nowrap rounded-md border px-1.5 py-0.5 text-[10px] font-semibold transition-colors md:inline-flex ${
                  pinned
                    ? 'border-[var(--info-border)] bg-[var(--info-bg)] text-[var(--info-text)]'
                    : 'border-[var(--border-base)] bg-[var(--bg-surface-2)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                }`}
              >
                <Pin size={10} className="shrink-0" aria-hidden="true" />
                <span>{pinned ? 'Đã ghim' : 'Ghim'}</span>
              </button>
              <button
                type="button"
                onClick={onReset}
                title="Tắt toàn bộ 9 lớp"
                className="inline-flex items-center gap-1 whitespace-nowrap rounded-md border border-[var(--border-base)] bg-[var(--bg-surface-2)] px-1.5 py-0.5 text-[10px] font-semibold text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-surface-3)] hover:text-[var(--text-primary)]"
              >
                <RotateCcw size={10} className="shrink-0" aria-hidden="true" />
                <span>Đặt lại</span>
              </button>
              <button type="button" onClick={() => setPinned(false)} aria-label="Đóng bảng lớp biểu đồ" className="inline-flex size-11 items-center justify-center rounded-md text-[var(--text-secondary)] md:hidden"><X size={18} aria-hidden="true" /></button>
            </div>
          </div>

          {/* Preset Dropdown inside Layer Panel */}
          <StrategyPresetDropdown
            activePreset={activePreset}
            onSelectPreset={onSelectPreset}
            onClearPreset={onClearPreset}
            compact
          />

          {/* Context Banner */}
          {(activePreset || inspectedLabel) && (
            <div className="flex items-center justify-between gap-2 rounded-md border border-[var(--info-border)] bg-[var(--info-bg)]/70 px-2 py-1 text-[10.5px] text-[var(--info-text)]">
              <span className="truncate font-medium">
                {activePreset
                  ? `Preset: ${activePreset}`
                  : `Auto từ ${inspectedLabel}`}
              </span>
              <span className="shrink-0 font-mono text-[9.5px] font-bold">AUTO</span>
            </div>
          )}

          {/* 4 Layer Groups */}
          <div className="flex flex-col gap-1.5 pr-0.5 md:max-h-[260px] md:overflow-y-auto">
            {CHART_LAYER_GROUPS.map((group) => {
              const groupActiveCount = group.layers.filter((l) => layers[l.key]).length;
              const allOn = groupActiveCount === group.layers.length;
              return (
                <div
                  key={group.id}
                  className="flex flex-col gap-0.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface-2)]/50 p-1.5"
                >
                  <div className="mb-0.5 flex items-center justify-between gap-2 border-b border-[var(--border-subtle)]/70 px-0.5 pb-1">
                    <div className="flex items-center gap-1.5 text-[10.5px] font-bold uppercase tracking-wider text-[var(--text-secondary)]">
                      <span
                        className="size-1.5 rounded-full"
                        style={{ backgroundColor: group.dotColor }}
                        aria-hidden="true"
                      />
                      <span>{group.title}</span>
                      <span className="font-mono text-[10px] font-semibold text-[var(--text-muted)]">
                        {groupActiveCount}/{group.layers.length}
                      </span>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={allOn}
                      aria-label={`Bật/tắt nhóm ${group.title}`}
                      onClick={() => onToggleGroup(group.id)}
                      className={`relative h-[13px] w-6 shrink-0 rounded-full border transition-colors ${
                        allOn
                          ? 'border-[var(--bull)] bg-[var(--bull-bg)]'
                          : 'border-[var(--border-strong)] bg-[var(--bg-surface-3)]'
                      }`}
                    >
                      <span
                        className={`absolute top-[1px] left-[1px] size-[9px] rounded-full transition-transform ${
                          allOn
                            ? 'translate-x-[11px] bg-[var(--bull)]'
                            : 'translate-x-0 bg-[var(--text-muted)]'
                        }`}
                      />
                    </button>
                  </div>

                  {group.layers.map((layer) => {
                    const isOn = layers[layer.key];
                    const isAuto = Boolean(autoLayers?.has(layer.key) && isOn);
                    return (
                      <button
                        key={layer.key}
                        type="button"
                        role="switch"
                        aria-checked={isOn}
                        onClick={() => onToggleLayer(layer.key)}
                        className="flex min-h-11 w-full items-center justify-between gap-2 rounded-[5px] md:min-h-0 border border-transparent px-1.5 py-1 text-left transition-colors hover:border-[var(--border-base)] hover:bg-[var(--bg-surface-2)]"
                      >
                        <span className="flex min-w-0 items-center gap-1.5">
                          <span
                            className="size-2 shrink-0 rounded-[2px]"
                            style={{ backgroundColor: layer.swatch }}
                            aria-hidden="true"
                          />
                          <span
                            className={`truncate text-[11.5px] ${
                              isOn
                                ? 'font-medium text-[var(--text-primary)]'
                                : 'text-[var(--text-secondary)]'
                            }`}
                          >
                            {layer.label}
                          </span>
                          {isAuto && (
                            <span className="rounded border border-[var(--info-border)] bg-[var(--info-bg)] px-1 font-mono text-[9px] font-bold leading-tight text-[var(--info-text)]">
                              AUTO
                            </span>
                          )}
                        </span>
                        <span
                          className={`relative h-[15px] w-7 shrink-0 rounded-full border transition-colors ${
                            isOn
                              ? 'border-[var(--bull)] bg-[var(--bull-bg)]'
                              : 'border-[var(--border-strong)] bg-[var(--bg-surface-3)]'
                          }`}
                          aria-hidden="true"
                        >
                          <span
                            className={`absolute top-[1px] left-[1px] size-[11px] rounded-full transition-transform ${
                              isOn
                                ? 'translate-x-[13px] bg-[var(--bull)]'
                                : 'translate-x-0 bg-[var(--text-muted)]'
                            }`}
                          />
                        </span>
                      </button>
                    );
                  })}
                </div>
              );
            })}
          </div>
        </div>
  );

  return (
    <div
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      className={`absolute right-[84px] top-2.5 z-30 rounded-lg border bg-[var(--bg-surface-1)]/95 backdrop-blur-sm transition-[width,border-color,box-shadow] duration-150 ${
        isExpanded
          ? 'w-[308px] border-[var(--border-strong)] shadow-2xl'
          : 'w-auto border-[var(--border-base)] shadow-lg'
      }`}
      aria-label="Bảng điều khiển lớp biểu đồ"
    >
      {(!isExpanded || mobile) && (
        <button
          type="button"
          hidden={isExpanded}
          style={isExpanded ? { display: 'none' } : undefined}
          onClick={(event) => {
            if (mobile) opener.current = event.currentTarget;
            setPinned(true);
          }}
          className="flex items-center gap-1.5 whitespace-nowrap px-2.5 py-1.5 text-[11.5px] font-semibold text-[var(--text-primary)]"
          title="Di chuột hoặc bấm để mở danh sách 9 lớp biểu đồ"
        >
          <Layers size={13} className="text-[var(--info)]" aria-hidden="true" />
          <span>Layers</span>
          <span
            className={`rounded-full border px-1.5 py-0 font-mono text-[10px] font-bold tabular-nums ${
              activeCount > 0
                ? 'border-[var(--info-border)] bg-[var(--info-bg)] text-[var(--info-text)]'
                : 'border-[var(--border-base)] bg-[var(--bg-surface-2)] text-[var(--text-secondary)]'
            }`}
          >
            {activeCount}/9
          </span>
          {activeGroupDots.length > 0 && (
            <span className="inline-flex items-center gap-1" aria-hidden="true">
              {activeGroupDots.map((g) => (
                <span
                  key={g.id}
                  className="size-1.5 rounded-full"
                  style={{ backgroundColor: g.dotColor }}
                />
              ))}
            </span>
          )}
          <span
            className={`text-[10px] font-medium ${
              inspectedLabel
                ? 'text-[var(--bull-text)]'
                : activePreset
                  ? 'text-[var(--info-text)]'
                  : 'text-[var(--text-muted)]'
            }`}
          >
            · <span className={mobile && !inspectedLabel && !activePreset ? "hidden" : ""}>{modeHint}</span>{mobile && !inspectedLabel && !activePreset ? "Chạm mở" : null}
          </span>
        </button>
      )}
      {isExpanded && (
        mobile
          ? createPortal(
              <MobileLayersDialog
                label="Bảng điều khiển lớp biểu đồ"
                onClose={() => setPinned(false)}
              >
                {panel}
              </MobileLayersDialog>,
              document.body,
            )
          : panel
      )}
    </div>
  );
}
