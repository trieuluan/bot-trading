// Pure risk-cap form logic (mirrors backend/app/risk_caps.py). No React: tested with node:test.
export type RiskCapEnvId = 'futures_paper' | 'forex_demo' | 'forex_live';

export interface RiskCaps {
  risk_per_trade: number;
  risk_per_pair: number;
  risk_total: number;
  beta_max: number;
  gross_max: number;
  daily_loss: number;
  daily_loss_mode: 'would_halt' | 'halt';
}

// UI form holds percents as strings (risk_* and daily_loss in %), beta/gross as plain numbers.
export interface CapsForm {
  risk_per_trade: string;
  risk_per_pair: string;
  risk_total: string;
  beta_max: string;
  gross_max: string;
  daily_loss: string;
  daily_loss_mode: 'would_halt' | 'halt';
}

export const DEFAULT_CAPS: RiskCaps = {
  risk_per_trade: 0.005,
  risk_per_pair: 0.02,
  risk_total: 0.04,
  beta_max: 3,
  gross_max: 2,
  daily_loss: 0.05,
  daily_loss_mode: 'would_halt',
};

export const ENV_DEFAULT_CAPS: Record<RiskCapEnvId, RiskCaps> = {
  futures_paper: DEFAULT_CAPS,
  forex_demo: {
    ...DEFAULT_CAPS,
    gross_max: 6,
  },
  forex_live: {
    risk_per_trade: 0.005,
    risk_per_pair: 0.015,
    risk_total: 0.03,
    beta_max: 2,
    gross_max: 4,
    daily_loss: 0.03,
    daily_loss_mode: 'halt',
  },
};

export function defaultCapsFor(env: RiskCapEnvId): RiskCaps {
  return ENV_DEFAULT_CAPS[env] ?? DEFAULT_CAPS;
}

const PCT_FIELDS = ['risk_per_trade', 'risk_per_pair', 'risk_total', 'daily_loss'] as const;
export const FIELD_LABELS: Record<keyof RiskCaps, string> = {
  risk_per_trade: 'Rủi ro mỗi lệnh',
  risk_per_pair: 'Rủi ro tối đa mỗi cặp',
  risk_total: 'Tổng rủi ro',
  beta_max: 'Vị thế cùng chiều / cụm BTC-beta',
  gross_max: 'Gross tối đa (x)',
  daily_loss: 'Daily loss',
  daily_loss_mode: 'Chế độ daily loss',
};

const round = (n: number) => Number(n.toPrecision(12));

export function toForm(c: RiskCaps): CapsForm {
  const f = { ...c } as unknown as CapsForm;
  for (const k of PCT_FIELDS) f[k] = String(round(c[k] * 100));
  f.beta_max = String(c.beta_max);
  f.gross_max = String(c.gross_max);
  return f;
}

export function parseNum(s: string): number | null {
  const t = s.trim().replace(',', '.');
  if (t === '') return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : null;
}

export function fromForm(f: CapsForm): RiskCaps | null {
  const v: Partial<RiskCaps> = { daily_loss_mode: f.daily_loss_mode };
  for (const k of PCT_FIELDS) {
    const n = parseNum(f[k]);
    if (n === null) return null;
    v[k] = round(n / 100);
  }
  const beta = parseNum(f.beta_max);
  const gross = parseNum(f.gross_max);
  if (beta === null || gross === null) return null;
  v.beta_max = beta;
  v.gross_max = gross;
  return v as RiskCaps;
}

// Absurd-value validation only (no hard ceiling): returns field -> message.
export function validateCaps(c: RiskCaps | null): Partial<Record<keyof RiskCaps, string>> {
  const e: Partial<Record<keyof RiskCaps, string>> = {};
  if (!c) return { risk_per_trade: 'Nhập số hợp lệ cho mọi ô' };
  const pos = (n: number) => Number.isFinite(n) && n > 0;
  if (!pos(c.risk_per_trade)) e.risk_per_trade = 'Phải là số > 0';
  else if (c.risk_per_trade > 1) e.risk_per_trade = 'Tối đa 100%';
  if (!pos(c.risk_total)) e.risk_total = 'Phải là số > 0';
  else if (c.risk_total > 1) e.risk_total = 'Tối đa 100%';
  else if (!e.risk_per_trade && c.risk_per_trade > c.risk_total) e.risk_per_trade = 'Không được vượt tổng rủi ro';
  if (!pos(c.risk_per_pair)) e.risk_per_pair = 'Phải là số > 0';
  else if (!e.risk_per_trade && c.risk_per_pair < c.risk_per_trade) e.risk_per_pair = 'Phải ≥ rủi ro mỗi lệnh';
  else if (!e.risk_total && c.risk_per_pair > c.risk_total) e.risk_per_pair = 'Không được vượt tổng rủi ro';
  if (!Number.isInteger(c.beta_max) || c.beta_max < 1) e.beta_max = 'Phải là số nguyên ≥ 1';
  if (!pos(c.gross_max)) e.gross_max = 'Phải là số > 0';
  if (!pos(c.daily_loss) || c.daily_loss > 1) e.daily_loss = 'Trong (0, 100]%';
  return e;
}

// Fields raised above the default (daily_loss only when raised: lowering it is safer).
export function aboveDefault(c: RiskCaps, d: RiskCaps = DEFAULT_CAPS): (keyof RiskCaps)[] {
  return (['risk_per_trade', 'risk_per_pair', 'risk_total', 'beta_max', 'gross_max', 'daily_loss'] as const).filter(
    (k) => c[k] > d[k],
  );
}

export function diff(prev: RiskCaps, next: RiskCaps): { key: keyof RiskCaps; from: string; to: string }[] {
  const fmt = (k: keyof RiskCaps, c: RiskCaps) =>
    (PCT_FIELDS as readonly string[]).includes(k) ? `${round((c[k] as number) * 100)}%` : String(c[k]);
  return (Object.keys(FIELD_LABELS) as (keyof RiskCaps)[])
    .filter((k) => prev[k] !== next[k])
    .map((k) => ({ key: k, from: fmt(k, prev), to: fmt(k, next) }));
}

// Lowering a cap below the open exposure: new entries wait until exposure falls (exits never blocked).
export function belowOpenExposure(next: RiskCaps, openRiskFraction: number | null): boolean {
  return openRiskFraction !== null && next.risk_total < openRiskFraction;
}
