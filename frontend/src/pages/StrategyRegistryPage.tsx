import { CheckCircle2, Clock, Lock, ShieldAlert, TrendingUp, XCircle } from 'lucide-react';
import { useEffect, useState } from 'react';
import { ScrollReveal } from '../components/sen/ScrollReveal';
import { ShimmerText } from '../components/sen/ThinkingStatus';
import { STRATEGY_ORDER } from '../lib/brain-data';
import { policyTakeProfitText } from '../lib/take-profits';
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
  timeframeLabel: string;
  paramsCode: string;
  exitRule: string;
}

const NO_API = 'unavailable (chưa có API validation)';

/** Only forward_days has a real source (/api/brain/strategies); the rest stay unavailable. */
function buildGateConditions(forwardDays: number | null): GateCondition[] {
  const fwd = (target: number, label: string): GateCondition => ({
    id: `forward_${target}`,
    label,
    observed: forwardDays === null ? 'unavailable' : `${forwardDays.toFixed(1)} / ${target} ngày`,
    expected: `>= ${target} ngày liên tục`,
    status: forwardDays === null ? 'unavailable' : forwardDays >= target ? 'pass' : 'insufficient',
    statusLabel:
      forwardDays === null
        ? 'unavailable'
        : forwardDays >= target
          ? 'Đạt'
          : `Chưa đủ ${target} ngày`,
    progressPct: forwardDays === null ? undefined : Math.min(100, (forwardDays / target) * 100),
  });
  const na = (id: string, label: string, expected: string): GateCondition => ({
    id,
    label,
    observed: NO_API,
    expected,
    status: 'unavailable',
    statusLabel: 'unavailable',
  });
  return [
    na('dsr', 'DSR >= 0.90 (theo số trial thực)', '>= 0.90'),
    na('mean_r', 'Mean R > 0 sau chi phí thật có provenance', '> 0 (đủ chi phí)'),
    na('oos_events', '>= 100 sự kiện độc lập OOS (theo cụm BTC-beta)', '>= 100 sự kiện'),
    fwd(30, '30 ngày — Có thể bật Live sớm (owner tự quyết, cần 5 điều kiện đầu)'),
    fwd(90, '90 ngày — Đạt đầy đủ'),
    na('holdout', 'Holdout cuối dùng đúng 1 lần', '1 lần sau chốt cấu hình'),
    na('pbo_dd', 'PBO (CSCV) & Max Drawdown', 'Owner chốt ngưỡng ở C0'),
  ];
}

const REGISTRY_SPECS: StrategyRegistrySpec[] = [
  {
    id: 'donchian_ts_momentum',
    displayName: 'Donchian Time-Series Momentum',
    timeframeLabel: 'H4 / D1 · 4 tham số',
    paramsCode: 'entry_window=20 · exit_window=10 · atr_period=14 · stop_atr=2',
    exitRule: 'SL = 2 × ATR14 · TP = null (thoát khi close vượt ngược kênh 10 nến)',
  },
  {
    id: 'ema_pullback',
    displayName: 'EMA 50/200 Trend Pullback',
    timeframeLabel: 'H4 + Staging M15',
    paramsCode: 'fast=50 · slow=200 · SL=2 ATR · M15 6 nến + MKT Fallback',
    exitRule: 'Chặn cản <1.2R · SL Swing H4 · Mục tiêu cản/2R',
  },
  {
    id: 'bb_squeeze_breakout',
    displayName: 'Bollinger Squeeze Breakout',
    timeframeLabel: 'H4 + Staging M15',
    paramsCode: 'bb=20,2 · squeeze=100 · SL=2 ATR · M15 4 nến + MKT Fallback',
    exitRule: 'Chặn cản <1.2R · SL Swing H4 · Mục tiêu cản/2R',
  },
  {
    id: 'rsi2_mean_reversion',
    displayName: 'RSI-2 Mean Reversion (D1)',
    timeframeLabel: 'D1 + Staging H1',
    paramsCode: 'rsi=2 · low=10 · SMA200/5 · H1 4 nến + MKT Fallback',
    exitRule: 'SL = 2 × ATR14 D1 · Dời BE sau +1.2R · Thoát SMA5 / 5 nến D1',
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

function GateBadge({ status, label }: { status: GateConditionStatus; label: string }) {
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

export function StrategyRegistryPage({ haltedAll, onNavigate }: StrategyRegistryPageProps) {
  const [toggles, setToggles] = useState<StrategyEnvToggles>(loadToggles);
  const [liveStats, setLiveStats] = useState<Record<string, BrainStrategyApiItem>>({});
  const [statsState, setStatsState] = useState<'loading' | 'ok' | 'empty' | 'error'>('loading');
  const [statsError, setStatsError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchBrainStrategies()
      .then((res) => {
        if (!cancelled && Array.isArray(res.strategies)) {
          const map: Record<string, BrainStrategyApiItem> = {};
          for (const item of res.strategies) map[item.id] = item;
          setLiveStats(map);
          setStatsState(res.strategies.length ? 'ok' : 'empty');
        }
      })
      .catch((err) => {
        if (cancelled) return;
        setStatsState('error');
        setStatsError(err instanceof Error ? err.message : 'Không tải được thống kê chiến thuật');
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

  const forwardDays = liveStats.donchian_ts_momentum?.forward_days ?? null;
  const gateConditions = buildGateConditions(forwardDays);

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
            Plugin chiến thuật lắp ghép · &le; 4 tham số/cấu hình · Bật/tắt chiến thuật theo PAPER /
            DEMO / SHADOW (Start/Stop Live tại Rủi ro &amp; Dừng)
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
              <strong>HALT ALL đang bật:</strong> Quyền thực thi lệnh mới bị khóa trên mọi môi
              trường (tách biệt với kết quả validation).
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
      <ScrollReveal>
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
                Không nới ngưỡng sau khi xem kết quả · Đạt cổng vẫn không tự bật Live · Chỉ số chưa
                có API hiển thị unavailable
              </p>
            </div>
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
                {gateConditions.map((cond) => (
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
            {gateConditions.map((cond) => (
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
                <div className="font-mono text-[11px] text-text-muted">Ngưỡng: {cond.expected}</div>
              </div>
            ))}
          </div>
        </section>
      </ScrollReveal>

      {statsState === 'error' && (
        <div
          role="alert"
          className="rounded-xl border border-bear-border bg-bear-bg px-4 py-3 text-xs text-[var(--bear-text)]"
        >
          Lỗi API /api/brain/strategies: {statsError}
        </div>
      )}
      {statsState === 'empty' && (
        <div className="rounded-xl border border-border-base bg-surface-2 px-4 py-3 text-xs text-text-muted">
          API không trả chiến thuật nào.
        </div>
      )}

      {/* Strategy Plugins Registry */}
      <section
        aria-label="Danh sách plugin chiến thuật"
        className="overflow-hidden rounded-xl border border-border-base bg-surface-1"
      >
        {/* Header bar on md+ */}
        <div className="hidden grid-cols-12 gap-3 border-b border-border-base bg-surface-2 px-4 py-2.5 text-[11px] font-semibold text-text-muted lg:grid">
          <div className="col-span-3">Plugin / Version / Config Hash</div>
          <div className="col-span-3">Khung &amp; Quy tắc thoát</div>
          <div className="col-span-3">Thống kê thật (FWD / PAPER / DEMO / Shadow)</div>
          <div className="col-span-3 text-right">Bật / Tắt Môi trường (Không Live)</div>
        </div>

        <div className="divide-y divide-border-subtle">
          {REGISTRY_SPECS.map((spec) => {
            const envState = toggles[spec.id];
            const live = liveStats[spec.id];
            const displayVersion = live ? `v${live.version}` : 'unavailable';
            const displayHash = live ? live.config_hash.slice(0, 12) : 'unavailable';
            const dynamicLines = live
              ? [
                  `FWD runtime: ${live.forward_days.toFixed(1)} ngày · would_block: ${live.would_block_count} · chặn cản: ${live.room_to_run_blocked_count ?? 0}`,
                  `PAPER: ${live.paper.trades} lệnh (mở ${live.paper.open ?? 0}${live.paper.staging ? `, staging ${live.paper.staging}` : ''})${live.paper.mean_r !== null ? ` · Mean ${live.paper.mean_r.toFixed(2)}R` : ''}`,
                  `DEMO: ${live.demo.trades} lệnh (mở ${live.demo.open ?? 0}${live.demo.staging ? `, staging ${live.demo.staging}` : ''})${live.demo.mean_r !== null ? ` · Mean ${live.demo.mean_r.toFixed(2)}R` : ''}`,
                  `Shadow counterfactual: ${live.shadow_counterfactual.trades} trace${live.shadow_counterfactual.mean_r !== null ? ` · Mean ${live.shadow_counterfactual.mean_r.toFixed(2)}R` : ''}`,
                  live.baseline_2r_comparison && live.baseline_2r_comparison.samples > 0
                    ? `Động vs 2R cố định (${live.baseline_2r_comparison.samples} mẫu): ${live.baseline_2r_comparison.dynamic_mean_r?.toFixed(2) ?? '—'}R vs ${live.baseline_2r_comparison.baseline_mean_r?.toFixed(2) ?? '—'}R (Δ ${live.baseline_2r_comparison.delta_r !== null ? `${live.baseline_2r_comparison.delta_r >= 0 ? '+' : ''}${live.baseline_2r_comparison.delta_r.toFixed(2)}R` : '—'})`
                    : 'Động vs 2R cố định: đang tích luỹ mẫu đối chứng',
                ]
              : [
                  statsState === 'loading'
                    ? 'Đang tải…'
                    : (statsError ?? 'unavailable: API không trả chiến thuật này'),
                ];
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
                    {(live?.requires ?? []).map((req) => (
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
                  <div className="text-[11px] leading-relaxed text-text-muted">{spec.exitRule}</div>
                  {live?.execution_policy && (
                    <div className="mt-1 flex flex-wrap gap-1 font-mono text-[10px]">
                      <span className="rounded border border-border-base bg-surface-2 px-1.5 py-0.5 text-text-secondary">
                        Staging {live.execution_policy.entry_timeframe === 3600 ? 'H1' : 'M15'} (
                        {live.execution_policy.max_wait_bars})
                      </span>
                      {live.execution_policy.room_to_run_min_r != null && (
                        <span className="rounded border border-border-base bg-surface-2 px-1.5 py-0.5 text-text-secondary">
                          Cản ≥ {live.execution_policy.room_to_run_min_r}R
                        </span>
                      )}
                      {live.execution_policy.take_profits?.map((part, index) => (
                        <span key={index} className="rounded border border-border-base bg-surface-2 px-1.5 py-0.5 text-text-secondary">
                          {policyTakeProfitText(part)}
                        </span>
                      ))}
                      {live.execution_policy.trail_enabled && (
                        <span className="rounded border border-border-base bg-surface-2 px-1.5 py-0.5 text-text-secondary">
                          Trail {live.execution_policy.trail_swing_only ? 'Swing H4' : 'BE'} ≥+
                          {live.execution_policy.trail_activate_r}R
                        </span>
                      )}
                    </div>
                  )}
                </div>

                {/* Col 3: Validation Gate Badge (Never green if not passed) */}
                <div className="flex flex-col items-start gap-1.5 text-xs lg:col-span-3">
                  <GateBadge
                    status={live ? 'insufficient' : 'unavailable'}
                    label={
                      live
                        ? 'Chưa đạt cổng validation'
                        : statsState === 'loading'
                          ? 'Đang tải'
                          : 'unavailable'
                    }
                  />
                  {statsState === 'loading' && (
                    <ShimmerText active className="text-[11px] font-semibold">
                      Đang đồng bộ thống kê chiến thuật…
                    </ShimmerText>
                  )}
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
                          className={`inline-flex min-h-[44px] md:min-h-[34px] items-center rounded-md border px-2.5 font-mono text-[11px] font-bold transition-colors ${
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
                      <span className="min-w-0 break-words">LIVE: Điều khiển tại Rủi ro &amp; Dừng</span>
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
