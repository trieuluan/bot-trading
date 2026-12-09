import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Lock,
  ShieldAlert,
  TrendingUp,
  XCircle,
} from 'lucide-react';
import { useEffect, useState } from 'react';
import { STRATEGIES, STRATEGY_ORDER } from '../lib/brain-data';
import { fetchBrainStrategies, type BrainStrategyApiItem } from '../lib/c7-api';
import type { StrategyId } from '../types/brain';
import type { EnvMode, ShellPageId } from '../lib/shell-config';

type GateConditionStatus = 'pass' | 'fail' | 'insufficient' | 'unavailable';

interface GateCondition {
  id: string;
  label: string;
  observed: string;
  expected: string;
  status: GateConditionStatus;
  statusLabel: string;
  progressPct?: number;
}

interface StrategyRegistrySpec {
  id: StrategyId;
  displayName: string;
  version: string;
  configHash: string;
  requires: string[];
  timeframeLabel: string;
  paramsCode: string;
  exitRule: string;
  gateStatus: GateConditionStatus;
  gateBadgeLabel: string;
  validationLines: string[];
}

const GATE_CONDITIONS: GateCondition[] = [
  {
    id: 'dsr',
    label: 'DSR >= 0.90 (theo số trial thực)',
    observed: '0.74 (max trong 3 chiến thuật)',
    expected: '>= 0.90',
    status: 'fail',
    statusLabel: 'Chưa đạt',
  },
  {
    id: 'mean_r',
    label: 'Mean R > 0 sau chi phí thật có provenance',
    observed: 'Futures +0.21R · Forex thiếu swap lịch sử',
    expected: '> 0 (đủ chi phí)',
    status: 'unavailable',
    statusLabel: 'unavailable',
  },
  {
    id: 'oos_events',
    label: '>= 100 sự kiện độc lập OOS (theo cụm BTC-beta)',
    observed: '68 sự kiện độc lập',
    expected: '>= 100 sự kiện',
    status: 'insufficient',
    statusLabel: 'insufficient',
  },
  {
    id: 'forward_30',
    label: '30 ngày — Có thể bật Live sớm (owner tự quyết, cần 5 điều kiện đầu)',
    observed: '12 / 30 ngày (40%)',
    expected: '>= 30 ngày liên tục',
    status: 'insufficient',
    statusLabel: 'Chưa đủ 30 ngày',
    progressPct: 40,
  },
  {
    id: 'forward_90',
    label: '90 ngày — Đạt đầy đủ',
    observed: '12 / 90 ngày (13.3%)',
    expected: '90 ngày liên tục',
    status: 'insufficient',
    statusLabel: 'Chưa đạt',
    progressPct: 13.3,
  },
  {
    id: 'holdout',
    label: 'Holdout cuối dùng đúng 1 lần',
    observed: 'Chưa tiêu thụ (niêm phong)',
    expected: '1 lần sau chốt cấu hình',
    status: 'pass',
    statusLabel: 'Sẵn sàng',
  },
  {
    id: 'pbo_dd',
    label: 'PBO (CSCV) & Max Drawdown',
    observed: 'PBO 21.4% · Max DD -6.4% (Minh họa)',
    expected: 'Owner chốt ngưỡng ở C0',
    status: 'insufficient',
    statusLabel: 'Chờ chốt C0',
  },
];

const REGISTRY_SPECS: StrategyRegistrySpec[] = [
  {
    id: 'donchian_ts_momentum',
    displayName: 'Donchian Time-Series Momentum',
    version: STRATEGIES.donchian_ts_momentum.version,
    configHash: STRATEGIES.donchian_ts_momentum.configHash,
    requires: ['candles_h4', 'candles_d1', 'atr_14', 'funding_asof (MEXC)'],
    timeframeLabel: 'H4 / D1 · 4 tham số',
    paramsCode: 'entry_window=20 · exit_window=10 · atr_period=14 · stop_atr=2',
    exitRule: 'SL = 2 × ATR14 · TP = null (thoát khi close vượt ngược kênh 10 nến)',
    gateStatus: 'insufficient',
    gateBadgeLabel: 'Chưa đạt cổng (DSR < 0.90)',
    validationLines: [
      '5 Folds Purged · OOS Sharpe 1.18',
      'DSR: 0.74 (12 trials) · PBO: 18.5% (CSCV)',
      'Holdout: Chưa tiêu thụ (niêm phong)',
    ],
  },
  {
    id: 'ema_pullback',
    displayName: 'EMA 50/200 Trend Pullback',
    version: STRATEGIES.ema_pullback.version,
    configHash: STRATEGIES.ema_pullback.configHash,
    requires: ['candles_h4 (warmup >= 200)', 'ema_50_200', 'atr_14'],
    timeframeLabel: 'H4 · 4 tham số',
    paramsCode: 'fast=50 · slow=200 · atr_period=14 · stop_atr=2',
    exitRule: 'SL = 2 × ATR14 · TP = 2R cố định · Trend tồn tại tại nến trước',
    gateStatus: 'insufficient',
    gateBadgeLabel: 'Chưa đạt cổng (DSR < 0.90)',
    validationLines: [
      '5 Folds Purged · OOS Sharpe 0.96',
      'DSR: 0.68 (12 trials) · PBO: 24.0% (CSCV)',
      'Holdout: Chưa tiêu thụ (niêm phong)',
    ],
  },
  {
    id: 'bb_squeeze_breakout',
    displayName: 'Bollinger Squeeze Breakout',
    version: STRATEGIES.bb_squeeze_breakout.version,
    configHash: STRATEGIES.bb_squeeze_breakout.configHash,
    requires: ['candles_h4 (warmup >= 120)', 'bb_20_2', 'atr_14'],
    timeframeLabel: 'H4 · 4 tham số',
    paramsCode: 'bb_period=20 · bb_std=2 · squeeze_lookback=100 · stop_atr=2',
    exitRule: 'SL = 2 × ATR14 · TP = 2R cố định · Không mở trùng vị thế',
    gateStatus: 'insufficient',
    gateBadgeLabel: 'insufficient (DSR)',
    validationLines: [
      '5 Folds Purged · OOS Sharpe 0.81',
      'DSR: insufficient (< 30 OOS trades) · PBO: 31.2% (CSCV)',
      'Holdout: Chưa tiêu thụ (niêm phong)',
    ],
  },
  {
    id: 'rsi2_mean_reversion',
    displayName: 'RSI-2 Mean Reversion (D1)',
    version: STRATEGIES.rsi2_mean_reversion.version,
    configHash: STRATEGIES.rsi2_mean_reversion.configHash,
    requires: ['candles_d1 (warmup >= 200)', 'sma_200', 'atr_14'],
    timeframeLabel: 'D1 · 5 tham số',
    paramsCode: 'rsi=2 · low=10 · trend_sma=200 · exit_sma=5 · max_hold=5 · stop=2 ATR',
    exitRule: 'SL = 2 × ATR14 · Thoát khi Close > SMA5 hoặc sau 5 nến D1',
    gateStatus: 'insufficient',
    gateBadgeLabel: 'Thu thập FWD1 (D1)',
    validationLines: [
      'Khung D1 độc lập · Không trùng giờ vào với H4',
      'DSR: insufficient (< 100 cụm OOS) · Holdout: Niêm phong',
    ],
  },
];

type StrategyEnvToggles = Record<StrategyId, Record<EnvMode, boolean>>;

const DEFAULT_TOGGLES: StrategyEnvToggles = {
  donchian_ts_momentum: { paper: true, demo: true, shadow: true },
  ema_pullback: { paper: true, demo: true, shadow: true },
  bb_squeeze_breakout: { paper: true, demo: true, shadow: true },
  rsi2_mean_reversion: { paper: true, demo: true, shadow: true },
};

const STORAGE_KEY = 'sd_strategy_env_toggles_v1';

function loadToggles(): StrategyEnvToggles {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return DEFAULT_TOGGLES;
    const parsed = JSON.parse(raw) as Partial<StrategyEnvToggles>;
    const merged = { ...DEFAULT_TOGGLES };
    for (const id of STRATEGY_ORDER) {
      if (parsed[id]) {
        merged[id] = {
          paper: Boolean(parsed[id]?.paper),
          demo: Boolean(parsed[id]?.demo),
          shadow: Boolean(parsed[id]?.shadow),
        };
      }
    }
    return merged;
  } catch {
    return DEFAULT_TOGGLES;
  }
}

function GateBadge({
  status,
  label,
}: {
  status: GateConditionStatus;
  label: string;
}) {
  if (status === 'pass') {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-bull-border bg-bull-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-bull whitespace-nowrap">
        <CheckCircle2 size={12} aria-hidden="true" />
        <span>{label}</span>
      </span>
    );
  }
  if (status === 'fail') {
    return (
      <span className="inline-flex items-center gap-1 rounded border border-bear-border bg-bear-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-[var(--bear-text)] whitespace-nowrap">
        <XCircle size={12} aria-hidden="true" />
        <span>{label}</span>
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded border border-warn-border bg-warn-bg px-2 py-0.5 font-mono text-[11px] font-semibold text-[var(--warn-text)] whitespace-nowrap">
      <Clock size={12} aria-hidden="true" />
      <span>{label}</span>
    </span>
  );
}

interface StrategyRegistryPageProps {
  haltedAll: boolean;
  onNavigate: (page: ShellPageId) => void;
}

export function StrategyRegistryPage({
  haltedAll,
  onNavigate,
}: StrategyRegistryPageProps) {
  const [toggles, setToggles] = useState<StrategyEnvToggles>(loadToggles);
  const [liveStats, setLiveStats] = useState<Record<string, BrainStrategyApiItem>>({});

  useEffect(() => {
    let cancelled = false;
    fetchBrainStrategies()
      .then((res) => {
        if (!cancelled && Array.isArray(res.strategies)) {
          const map: Record<string, BrainStrategyApiItem> = {};
          for (const item of res.strategies) map[item.id] = item;
          setLiveStats(map);
        }
      })
      .catch(() => {
        // offline fallback keeps registry specs visible
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(toggles));
    } catch {
      // ignore storage errors
    }
  }, [toggles]);

  function toggleEnv(strategyId: StrategyId, env: EnvMode) {
    setToggles((prev) => ({
      ...prev,
      [strategyId]: {
        ...prev[strategyId],
        [env]: !prev[strategyId][env],
      },
    }));
  }

  return (
    <div className="flex flex-col gap-4">
      {/* Page Header */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="font-display text-xl font-bold leading-tight text-text-primary">
            Strategy Registry &amp; Cổng Kiểm Chứng
          </h1>
          <p className="mt-1 text-xs text-text-muted">
            Plugin chiến thuật lắp ghép · &le; 4 tham số/cấu hình · Bật/tắt chiến thuật theo PAPER / DEMO / SHADOW (Start/Stop Live tại Rủi ro &amp; Dừng)
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => onNavigate('analytics')}
            className="inline-flex min-h-[38px] items-center gap-1.5 rounded-md bg-bull px-3.5 text-xs font-bold text-[var(--text-inverse)] transition-opacity hover:opacity-90"
          >
            <TrendingUp size={14} aria-hidden="true" />
            <span>Xem Validation / Backtest</span>
          </button>
        </div>
      </div>

      {haltedAll && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-bear-border bg-bear-bg px-4 py-3 text-xs text-[var(--bear-text)]">
          <div className="flex items-center gap-2">
            <ShieldAlert size={16} className="shrink-0" aria-hidden="true" />
            <span>
              <strong>HALT ALL đang bật:</strong> Quyền thực thi lệnh mới bị khóa trên mọi môi trường (tách biệt với kết quả validation).
            </span>
          </div>
          <button
            type="button"
            onClick={() => onNavigate('risk')}
            className="rounded border border-bear-border bg-surface-1 px-2.5 py-1 font-semibold text-text-primary hover:bg-surface-2"
          >
            Mở Rủi ro &amp; Rearm
          </button>
        </div>
      )}

      {/* Pre-registered Validation Gate */}
      <section
        aria-label="Cổng kiểm chứng đặt trước"
        className="overflow-hidden rounded-xl border border-border-base bg-surface-1"
      >
        <div className="flex flex-wrap items-start justify-between gap-2 border-b border-border-base px-4 py-3">
          <div>
            <h2 className="font-display text-sm font-bold text-text-primary">
              Cổng Kiểm Chứng Đặt Trước (Khóa bằng version/hash)
            </h2>
            <p className="mt-0.5 text-xs text-text-muted">
              Không nới ngưỡng sau khi xem kết quả · Đạt cổng vẫn không tự bật Live · Chỉ số mẫu hiện tại là Dữ liệu minh họa
            </p>
          </div>
          <span className="inline-flex items-center gap-1 rounded border border-warn-border bg-warn-bg px-2 py-0.5 font-mono text-[11px] font-bold text-[var(--warn-text)]">
            <AlertTriangle size={12} aria-hidden="true" />
            <span>DỮ LIỆU MINH HỌA</span>
          </span>
        </div>

        {/* Desktop / Tablet Table */}
        <div className="hidden overflow-x-auto sm:block">
          <table className="w-full border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-border-base bg-surface-2 text-[11px] font-semibold text-text-muted">
                <th className="px-4 py-2.5">Điều kiện cổng</th>
                <th className="px-4 py-2.5">Quan sát hiện tại</th>
                <th className="px-4 py-2.5">Ngưỡng bắt buộc</th>
                <th className="px-4 py-2.5 text-right">Trạng thái</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle">
              {GATE_CONDITIONS.map((cond) => (
                <tr key={cond.id} className="hover:bg-surface-2/60">
                  <td className="px-4 py-3 font-medium text-text-primary">{cond.label}</td>
                  <td className="px-4 py-3 font-mono text-text-secondary">
                    <div>{cond.observed}</div>
                    {typeof cond.progressPct === 'number' && (
                      <div
                        className="mt-1.5 h-1.5 w-44 overflow-hidden rounded-full bg-surface-3"
                        aria-label={`Tiến độ ${cond.progressPct}%`}
                      >
                        <div
                          className="h-full rounded-full bg-[var(--warn)]"
                          style={{ width: `${Math.min(100, cond.progressPct)}%` }}
                        />
                      </div>
                    )}
                  </td>
                  <td className="px-4 py-3 font-mono text-text-secondary">{cond.expected}</td>
                  <td className="px-4 py-3 text-right">
                    <GateBadge status={cond.status} label={cond.statusLabel} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* Mobile Cards */}
        <div className="flex flex-col divide-y divide-border-subtle sm:hidden">
          {GATE_CONDITIONS.map((cond) => (
            <div key={cond.id} className="flex flex-col gap-1.5 p-3.5 text-xs">
              <div className="flex items-start justify-between gap-2">
                <strong className="font-medium text-text-primary">{cond.label}</strong>
                <GateBadge status={cond.status} label={cond.statusLabel} />
              </div>
              <div className="font-mono text-[11px] text-text-secondary">
                Quan sát: {cond.observed}
              </div>
              {typeof cond.progressPct === 'number' && (
                <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-3">
                  <div
                    className="h-full rounded-full bg-[var(--warn)]"
                    style={{ width: `${Math.min(100, cond.progressPct)}%` }}
                  />
                </div>
              )}
              <div className="font-mono text-[11px] text-text-muted">
                Ngưỡng: {cond.expected}
              </div>
            </div>
          ))}
        </div>
      </section>

      {/* Strategy Plugins Registry */}
      <section
        aria-label="Danh sách plugin chiến thuật"
        className="overflow-hidden rounded-xl border border-border-base bg-surface-1"
      >
        {/* Header bar on md+ */}
        <div className="hidden grid-cols-12 gap-3 border-b border-border-base bg-surface-2 px-4 py-2.5 text-[11px] font-semibold text-text-muted lg:grid">
          <div className="col-span-3">Plugin / Version / Config Hash</div>
          <div className="col-span-3">Khung &amp; Quy tắc thoát</div>
          <div className="col-span-3">Validation (WF / DSR / PBO / Holdout · Minh họa)</div>
          <div className="col-span-3 text-right">Bật / Tắt Môi trường (Không Live)</div>
        </div>

        <div className="divide-y divide-border-subtle">
          {REGISTRY_SPECS.map((spec) => {
            const envState = toggles[spec.id];
            const live = liveStats[spec.id];
            const displayVersion = live ? `v${live.version}` : spec.version;
            const displayHash = live ? live.config_hash.slice(0, 12) : spec.configHash;
            const dynamicLines = live
              ? [
                  `FWD runtime: ${live.forward_days.toFixed(1)} ngày · would_block: ${live.would_block_count}`,
                  `PAPER: ${live.paper.trades} lệnh (open ${live.paper.open ?? 0})${live.paper.mean_r !== null ? ` · Mean ${live.paper.mean_r.toFixed(2)}R` : ''}`,
                  `DEMO: ${live.demo.trades} lệnh (open ${live.demo.open ?? 0})${live.demo.mean_r !== null ? ` · Mean ${live.demo.mean_r.toFixed(2)}R` : ''}`,
                  `Shadow counterfactual: ${live.shadow_counterfactual.trades} trace${live.shadow_counterfactual.mean_r !== null ? ` · Mean ${live.shadow_counterfactual.mean_r.toFixed(2)}R` : ''}`,
                ]
              : spec.validationLines;
            return (
              <article
                key={spec.id}
                className="grid grid-cols-1 gap-4 p-4 lg:grid-cols-12 lg:items-start lg:gap-3"
              >
                {/* Col 1: Plugin / Version / Hash / Requires */}
                <div className="flex flex-col gap-1.5 lg:col-span-3">
                  <h3 className="font-display text-sm font-bold text-text-primary">
                    {spec.displayName}
                  </h3>
                  <div className="font-mono text-[11px] text-text-muted">
                    {spec.id} · {displayVersion} · {displayHash}
                  </div>
                  <div className="mt-1 flex flex-wrap gap-1.5">
                    {(live?.requires ?? spec.requires).map((req) => (
                      <span
                        key={req}
                        className="rounded border border-border-base bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-text-secondary"
                      >
                        {req}
                      </span>
                    ))}
                  </div>
                </div>

                {/* Col 2: Timeframe & Params & Exit Rule */}
                <div className="flex flex-col gap-1 text-xs lg:col-span-3">
                  <div className="font-semibold text-text-primary">{spec.timeframeLabel}</div>
                  <div className="font-mono text-[11px] leading-relaxed text-text-secondary">
                    {spec.paramsCode}
                  </div>
                  <div className="text-[11px] leading-relaxed text-text-muted">
                    {spec.exitRule}
                  </div>
                </div>

                {/* Col 3: Validation Gate Badge (Never green if not passed) */}
                <div className="flex flex-col items-start gap-1.5 text-xs lg:col-span-3">
                  <GateBadge status={spec.gateStatus} label={spec.gateBadgeLabel} />
                  <div className="flex flex-col gap-0.5 text-[11px] text-text-muted">
                    {dynamicLines.map((line) => (
                      <span key={line}>{line}</span>
                    ))}
                  </div>
                </div>

                {/* Col 4: Environment Toggles (PAPER / DEMO / SHADOW only; NO Live) */}
                <div className="flex flex-col items-start gap-2 lg:col-span-3 lg:items-end">
                  <div
                    className="flex flex-wrap gap-1.5 lg:justify-end"
                    role="group"
                    aria-label={`Bật tắt môi trường cho ${spec.displayName}`}
                  >
                    {(['paper', 'demo', 'shadow'] as const).map((env) => {
                      const active = envState[env];
                      const activeClass =
                        env === 'paper'
                          ? 'border-[var(--env-paper-border)] bg-[var(--env-paper-bg)] text-[var(--env-paper-fg)]'
                          : env === 'demo'
                            ? 'border-[var(--env-demo-border)] bg-[var(--env-demo-bg)] text-[var(--env-demo-fg)]'
                            : 'border-[var(--env-shadow-border)] bg-[var(--env-shadow-bg)] text-[var(--env-shadow-fg)]';
                      return (
                        <button
                          key={env}
                          type="button"
                          aria-pressed={active}
                          onClick={() => toggleEnv(spec.id, env)}
                          className={`inline-flex min-h-[34px] items-center rounded-md border px-2.5 font-mono text-[11px] font-bold transition-colors ${
                            active
                              ? activeClass
                              : 'border-border-base bg-surface-2 text-text-muted hover:text-text-primary'
                          }`}
                        >
                          {env.toUpperCase()}: {active ? 'ON' : 'OFF'}
                        </button>
                      );
                    })}
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-text-muted lg:justify-end">
                    <span className="inline-flex items-center gap-1 rounded border border-border-subtle bg-surface-2 px-1.5 py-0.5 font-mono text-[10px]">
                      <Lock size={10} aria-hidden="true" />
                      <span>LIVE: Điều khiển tại Rủi ro &amp; Dừng</span>
                    </span>
                    {haltedAll && (
                      <span className="rounded border border-bear-border bg-bear-bg px-1.5 py-0.5 font-mono text-[10px] text-[var(--bear-text)]">
                        HALTED
                      </span>
                    )}
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      </section>
    </div>
  );
}
