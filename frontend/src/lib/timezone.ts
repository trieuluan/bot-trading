/**
 * Global display timezone utilities (UTC vs Browser IANA Local Time).
 *
 * Design invariants:
 * - Zero external dependencies: uses standard `Intl.DateTimeFormat` with cached formatters.
 * - Default display mode is `'utc'` to preserve existing behavior.
 * - Chart epochs (`UTCTimestamp`) are NEVER shifted; only tick & crosshair labels are formatted.
 * - DST is resolved per-timestamp (never via a single static `getTimezoneOffset()`).
 * - Policy for future inputs/filters:
 *   - Business filters (UTC daily loss day, D1 candle close date, validation holdout) MUST remain
 *     UTC calendar dates and carry an explicit `(UTC)` label.
 *   - Any future point-in-time input using displayed time MUST show the active timezone label
 *     and explicitly convert to UTC epoch seconds before API submission, surfacing an inline
 *     validation error for DST non-existent / ambiguous local times.
 */

export type TimezoneMode = 'utc' | 'local';

export const TIMEZONE_STORAGE_KEY = 'sd_timezone_mode';

export interface FormatTimeOptions {
  /** Override IANA timezone (primarily for deterministic unit tests). */
  timeZone?: string;
  /** Include `:SS` seconds in formatted datetime strings. */
  includeSeconds?: boolean;
  /** Include trailing timezone label (`UTC` / `UTC+7`). Defaults to `true`. */
  includeTz?: boolean;
  /** Fallback text when timestamp is null/undefined/invalid. Defaults to `'—'`. */
  fallback?: string;
}

export interface ShortRelativeTimeOptions extends FormatTimeOptions {
  /** Reference instant for "today" comparison (primarily for deterministic unit tests). */
  now?: Date | number;
}

export interface TimeOnlyOptions extends FormatTimeOptions {
  /** Use compact suffix (`Z` for UTC, `+7` / `-4` for local) for tight chart axes. */
  compactTz?: boolean;
  /** When true, prepend `DD/MM ` if the bar is at local midnight or day boundary. */
  includeDate?: boolean;
}

export interface BusinessDayLike {
  year: number;
  month: number;
  day: number;
}

export type ChartTimeLike = number | string | BusinessDayLike;

interface DateParts {
  year: string;
  month: string;
  day: string;
  hour: string;
  minute: string;
  second: string;
}

const partsFormatterCache = new Map<string, Intl.DateTimeFormat>();
const validZoneCache = new Map<string, boolean>();

/** Returns true if `tz` is accepted by `Intl.DateTimeFormat`. */
export function isValidIanaTimeZone(tz: string | null | undefined): tz is string {
  if (!tz || typeof tz !== 'string') return false;
  const trimmed = tz.trim();
  if (!trimmed) return false;
  const cached = validZoneCache.get(trimmed);
  if (cached !== undefined) return cached;
  try {
    new Intl.DateTimeFormat('en-CA', { timeZone: trimmed });
    validZoneCache.set(trimmed, true);
    return true;
  } catch {
    validZoneCache.set(trimmed, false);
    return false;
  }
}

/** Reads the browser's current IANA timezone, falling back safely to `'UTC'`. */
export function getBrowserIanaTimeZone(): string {
  try {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    return isValidIanaTimeZone(tz) ? tz : 'UTC';
  } catch {
    return 'UTC';
  }
}

/** Resolves the effective IANA timezone for formatting (`'UTC'` or valid browser IANA). */
export function resolveTimeZone(mode: TimezoneMode, browserTz?: string): string {
  if (mode === 'utc') return 'UTC';
  if (browserTz !== undefined) {
    return isValidIanaTimeZone(browserTz) ? browserTz.trim() : 'UTC';
  }
  return getBrowserIanaTimeZone();
}

export function readSavedTimezoneMode(): TimezoneMode {
  try {
    const saved = localStorage.getItem(TIMEZONE_STORAGE_KEY);
    return saved === 'local' ? 'local' : 'utc';
  } catch {
    return 'utc';
  }
}

export function writeSavedTimezoneMode(mode: TimezoneMode): void {
  try {
    localStorage.setItem(TIMEZONE_STORAGE_KEY, mode);
  } catch {
    // Ignore storage errors (private browsing / restricted storage).
  }
}

function getPartsFormatter(timeZone: string): Intl.DateTimeFormat {
  let fmt = partsFormatterCache.get(timeZone);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat('en-CA', {
      timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hourCycle: 'h23',
    });
    partsFormatterCache.set(timeZone, fmt);
  }
  return fmt;
}

function getDateParts(date: Date, timeZone: string): DateParts {
  const fmt = getPartsFormatter(timeZone);
  const parts = fmt.formatToParts(date);
  const out: DateParts = {
    year: '1970',
    month: '01',
    day: '01',
    hour: '00',
    minute: '00',
    second: '00',
  };
  for (const part of parts) {
    if (part.type === 'year') out.year = part.value;
    else if (part.type === 'month') out.month = part.value;
    else if (part.type === 'day') out.day = part.value;
    else if (part.type === 'hour') out.hour = part.value === '24' ? '00' : part.value;
    else if (part.type === 'minute') out.minute = part.value;
    else if (part.type === 'second') out.second = part.value;
  }
  return out;
}

/**
 * Parses Unix epoch seconds/ms, Date, ISO-8601 (with or without Z/offset),
 * or backend `_iso_utc` (`"YYYY-MM-DD HH:MM UTC"`) into a valid `Date`.
 * Returns `null` for invalid, zero, negative, or sentinel inputs (`"unavailable"`, `"—"`).
 */
export function parseTimestampToDate(input: unknown): Date | null {
  if (input == null) return null;

  if (input instanceof Date) {
    return Number.isFinite(input.getTime()) && input.getTime() > 0 ? input : null;
  }

  if (typeof input === 'number') {
    if (!Number.isFinite(input) || input <= 0) return null;
    const ms = input >= 1e12 ? input : input * 1000;
    const d = new Date(ms);
    return Number.isFinite(d.getTime()) ? d : null;
  }

  if (typeof input === 'string') {
    const trimmed = input.trim();
    if (!trimmed || trimmed === '—' || trimmed === '-' || trimmed.toLowerCase() === 'unavailable') {
      return null;
    }

    // Numeric epoch string, e.g. "1796996222"
    if (/^-?\d+(?:\.\d+)?$/.test(trimmed)) {
      return parseTimestampToDate(Number(trimmed));
    }

    // Backend `_iso_utc`: "2026-12-12 08:00 UTC" or "2026-12-12 08:00:00 UTC"
    const utcSpaceMatch = trimmed.match(
      /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?\s*UTC$/i,
    );
    if (utcSpaceMatch) {
      const [, y, mo, da, h, mi, s] = utcSpaceMatch;
      const ms = Date.UTC(
        Number(y),
        Number(mo) - 1,
        Number(da),
        Number(h),
        Number(mi),
        Number(s ?? '0'),
      );
      const d = new Date(ms);
      return Number.isFinite(d.getTime()) ? d : null;
    }

    // Naive ISO string without timezone designator (treat as UTC)
    if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/.test(trimmed)) {
      const iso = `${trimmed.replace(' ', 'T')}Z`;
      const d = new Date(iso);
      return Number.isFinite(d.getTime()) && d.getTime() > 0 ? d : null;
    }

    // Standard ISO string with Z or explicit ±HH:MM offset
    const d = new Date(trimmed);
    return Number.isFinite(d.getTime()) && d.getTime() > 0 ? d : null;
  }

  return null;
}

/**
 * Computes exact UTC offset in minutes at the specific instant `date` in `timeZone`.
 * Automatically reflects DST transitions for that historical/future timestamp.
 */
export function getUtcOffsetMinutes(date: Date, timeZone: string): number {
  if (timeZone === 'UTC' || !isValidIanaTimeZone(timeZone)) return 0;
  const p = getDateParts(date, timeZone);
  const asUtcMs = Date.UTC(
    Number(p.year),
    Number(p.month) - 1,
    Number(p.day),
    Number(p.hour),
    Number(p.minute),
    Number(p.second),
  );
  // Floor seconds from date so sub-second ms never shifts rounding.
  const baseSecMs = Math.floor(date.getTime() / 1000) * 1000;
  return Math.round((asUtcMs - baseSecMs) / 60000);
}

/** Formats offset label such as `'UTC'`, `'UTC+7'`, `'UTC-4'`, `'UTC+5:30'`, `'UTC+0'`. */
export function getUtcOffsetLabel(
  date: Date,
  mode: TimezoneMode,
  browserTz?: string,
): string {
  if (mode === 'utc') return 'UTC';
  const tz = resolveTimeZone('local', browserTz);
  if (tz === 'UTC') return 'UTC';
  const mins = getUtcOffsetMinutes(date, tz);
  if (mins === 0) return 'UTC+0';
  const sign = mins > 0 ? '+' : '-';
  const abs = Math.abs(mins);
  const h = Math.floor(abs / 60);
  const m = abs % 60;
  return m === 0 ? `UTC${sign}${h}` : `UTC${sign}${h}:${String(m).padStart(2, '0')}`;
}

function getCompactOffsetSuffix(
  date: Date,
  mode: TimezoneMode,
  browserTz?: string,
): string {
  if (mode === 'utc') return 'Z';
  const tz = resolveTimeZone('local', browserTz);
  if (tz === 'UTC') return 'Z';
  const mins = getUtcOffsetMinutes(date, tz);
  if (mins === 0) return '+0';
  const sign = mins > 0 ? '+' : '-';
  const abs = Math.abs(mins);
  const h = Math.floor(abs / 60);
  const m = abs % 60;
  return m === 0 ? `${sign}${h}` : `${sign}${h}:${String(m).padStart(2, '0')}`;
}

/** Formats `YYYY-MM-DD HH:MM[:SS] [UTC|UTC+X]`. */
export function formatDateTime(
  input: unknown,
  mode: TimezoneMode,
  opts: FormatTimeOptions = {},
): string {
  const fallback = opts.fallback ?? '—';
  const date = parseTimestampToDate(input);
  if (!date) return fallback;

  const tz = resolveTimeZone(mode, opts.timeZone);
  const p = getDateParts(date, tz);
  const timePart = opts.includeSeconds
    ? `${p.hour}:${p.minute}:${p.second}`
    : `${p.hour}:${p.minute}`;
  const base = `${p.year}-${p.month}-${p.day} ${timePart}`;

  if (opts.includeTz === false) return base;
  return `${base} ${getUtcOffsetLabel(date, mode, tz)}`;
}

/** Formats `YYYY-MM-DD` in the active timezone. */
export function formatDateOnly(
  input: unknown,
  mode: TimezoneMode,
  opts: FormatTimeOptions = {},
): string {
  const fallback = opts.fallback ?? '—';
  const date = parseTimestampToDate(input);
  if (!date) return fallback;
  const tz = resolveTimeZone(mode, opts.timeZone);
  const p = getDateParts(date, tz);
  return `${p.year}-${p.month}-${p.day}`;
}

/** Formats `MM-DD` for compact chart axes. */
export function formatMonthDay(
  input: unknown,
  mode: TimezoneMode,
  opts: FormatTimeOptions = {},
): string {
  const fallback = opts.fallback ?? '—';
  const date = parseTimestampToDate(input);
  if (!date) return fallback;
  const tz = resolveTimeZone(mode, opts.timeZone);
  const p = getDateParts(date, tz);
  return `${p.month}-${p.day}`;
}

/** Formats `HH:MM` (optionally with `DD/MM ` prefix and compact TZ suffix). */
export function formatTimeOnly(
  input: unknown,
  mode: TimezoneMode,
  opts: TimeOnlyOptions = {},
): string {
  const fallback = opts.fallback ?? '—';
  const date = parseTimestampToDate(input);
  if (!date) return fallback;
  const tz = resolveTimeZone(mode, opts.timeZone);
  const p = getDateParts(date, tz);
  const hhmm = opts.includeSeconds ? `${p.hour}:${p.minute}:${p.second}` : `${p.hour}:${p.minute}`;
  const datePrefix = opts.includeDate ? `${p.day}/${p.month} ` : '';
  const suffix = opts.compactTz
    ? getCompactOffsetSuffix(date, mode, tz)
    : opts.includeTz
      ? ` ${getUtcOffsetLabel(date, mode, tz)}`
      : '';
  return `${datePrefix}${hhmm}${suffix}`;
}

/**
 * Formats `HH:MM` if `input` falls on the same calendar day as `now` in the active timezone,
 * otherwise `DD/MM HH:MM`.
 */
export function formatShortRelativeTime(
  input: unknown,
  mode: TimezoneMode,
  opts: ShortRelativeTimeOptions = {},
): string {
  const fallback = opts.fallback ?? '—';
  const date = parseTimestampToDate(input);
  if (!date) return fallback;

  const refDate =
    opts.now instanceof Date
      ? opts.now
      : typeof opts.now === 'number'
        ? parseTimestampToDate(opts.now) ?? new Date()
        : new Date();

  const tz = resolveTimeZone(mode, opts.timeZone);
  const p = getDateParts(date, tz);
  const rp = getDateParts(refDate, tz);

  if (p.year === rp.year && p.month === rp.month && p.day === rp.day) {
    return `${p.hour}:${p.minute}`;
  }
  return `${p.day}/${p.month} ${p.hour}:${p.minute}`;
}

/**
 * Localizes embedded `"YYYY-MM-DD HH:MM UTC"` timestamps inside backend summary strings
 * without modifying backend API contracts.
 */
export function localizeEmbeddedUtcText(
  text: string,
  mode: TimezoneMode,
  timeZone?: string,
): string {
  if (!text || mode === 'utc') return text;
  return text.replace(/\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?\s*UTC\b/gi, (match) =>
    formatDateTime(match, 'local', { timeZone, fallback: match }),
  );
}

function chartTimeToDate(time: ChartTimeLike): Date | null {
  if (typeof time === 'number') {
    return parseTimestampToDate(time);
  }
  if (typeof time === 'string') {
    return parseTimestampToDate(time);
  }
  if (
    time &&
    typeof time === 'object' &&
    typeof time.year === 'number' &&
    typeof time.month === 'number' &&
    typeof time.day === 'number'
  ) {
    return new Date(Date.UTC(time.year, time.month - 1, time.day, 0, 0, 0));
  }
  return null;
}

/**
 * Formats Lightweight Charts crosshair time label (`DD/MM/YY HH:mm UTC` or `UTC+X`).
 * Resolves DST per-bar from the hovered candle's Unix timestamp.
 */
export function formatChartCrosshairTime(
  time: ChartTimeLike,
  mode: TimezoneMode,
  timeZone?: string,
): string {
  const date = chartTimeToDate(time);
  if (!date) return '';
  const tz = resolveTimeZone(mode, timeZone);
  const p = getDateParts(date, tz);
  const tzLabel = getUtcOffsetLabel(date, mode, tz);
  return `${p.day}/${p.month}/${p.year.slice(2)} ${p.hour}:${p.minute} ${tzLabel}`;
}

/**
 * Formats Lightweight Charts X-axis tick marks without shifting candle epochs.
 *
 * TickMarkType enum values from `lightweight-charts`:
 * 0 = Year, 1 = Month, 2 = DayOfMonth, 3 = Time, 4 = TimeWithSeconds.
 */
export function formatChartTickMark(
  time: ChartTimeLike,
  tickMarkType: number,
  mode: TimezoneMode,
  timeZone?: string,
  timeframe?: 'M15' | 'H1' | 'H4' | 'D1',
): string | null {
  const date = chartTimeToDate(time);
  if (!date) return null;

  const tz = resolveTimeZone(mode, timeZone);
  const p = getDateParts(date, tz);

  if (tickMarkType === 0) {
    return p.year;
  }
  if (tickMarkType === 1) {
    return `${p.month}/${p.year.slice(2)}`;
  }
  if (tickMarkType === 4) {
    return `${p.hour}:${p.minute}:${p.second}`;
  }

  if (mode === 'utc') {
    if (tickMarkType === 2) {
      return `${p.day}/${p.month}`;
    }
    return `${p.hour}:${p.minute}`;
  }

  // Local mode: highlight local midnight (`00:00`) as DD/MM, and show `DD/MM HH:mm`
  // on UTC DayOfMonth ticks or first H4 bar of a new local day when offset != 0.
  const hourNum = Number(p.hour);
  const minNum = Number(p.minute);
  if (hourNum === 0 && minNum === 0) {
    return `${p.day}/${p.month}`;
  }
  if (
    tickMarkType === 2 ||
    (timeframe === 'H4' && hourNum < 4 && minNum === 0) ||
    (timeframe === 'H1' && hourNum === 0)
  ) {
    return `${p.day}/${p.month} ${p.hour}:${p.minute}`;
  }
  return `${p.hour}:${p.minute}`;
}
