import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import {
  TIMEZONE_STORAGE_KEY,
  formatDateOnly,
  formatDateTime,
  formatMonthDay,
  formatShortRelativeTime,
  formatTimeOnly,
  getBrowserIanaTimeZone,
  getUtcOffsetLabel,
  localizeEmbeddedUtcText,
  readSavedTimezoneMode,
  resolveTimeZone,
  writeSavedTimezoneMode,
  type FormatTimeOptions,
  type ShortRelativeTimeOptions,
  type TimeOnlyOptions,
  type TimezoneMode,
} from './timezone';

export interface TimezoneContextValue {
  mode: TimezoneMode;
  setMode: (next: TimezoneMode) => void;
  toggleMode: () => void;
  browserIanaTimeZone: string;
  activeTimeZone: string;
  /** Offset badge for the active mode (`UTC` or e.g. `UTC+7`, `UTC-4`). */
  activeOffsetLabel: string;
  /** Current offset label of the browser's local timezone even when mode is `'utc'`. */
  localOffsetLabel: string;
  formatDateTime: (input: unknown, opts?: FormatTimeOptions) => string;
  formatDateOnly: (input: unknown, opts?: FormatTimeOptions) => string;
  formatMonthDay: (input: unknown, opts?: FormatTimeOptions) => string;
  formatTimeOnly: (input: unknown, opts?: TimeOnlyOptions) => string;
  formatShortRelativeTime: (input: unknown, opts?: ShortRelativeTimeOptions) => string;
  localizeUtcText: (text: string) => string;
}

const DEFAULT_BROWSER_TZ = getBrowserIanaTimeZone();

const fallbackContextValue: TimezoneContextValue = {
  mode: 'utc',
  setMode: () => {},
  toggleMode: () => {},
  browserIanaTimeZone: DEFAULT_BROWSER_TZ,
  activeTimeZone: 'UTC',
  activeOffsetLabel: 'UTC',
  localOffsetLabel: getUtcOffsetLabel(new Date(), 'local', DEFAULT_BROWSER_TZ),
  formatDateTime: (input, opts) => formatDateTime(input, 'utc', opts),
  formatDateOnly: (input, opts) => formatDateOnly(input, 'utc', opts),
  formatMonthDay: (input, opts) => formatMonthDay(input, 'utc', opts),
  formatTimeOnly: (input, opts) => formatTimeOnly(input, 'utc', opts),
  formatShortRelativeTime: (input, opts) => formatShortRelativeTime(input, 'utc', opts),
  localizeUtcText: (text) => text,
};

const TimezoneContext = createContext<TimezoneContextValue>(fallbackContextValue);

export function TimezoneProvider({ children }: { children: ReactNode }) {
  const [mode, setModeState] = useState<TimezoneMode>(() => readSavedTimezoneMode());
  const browserIanaTimeZone = useMemo(() => getBrowserIanaTimeZone(), []);

  useEffect(() => {
    document.documentElement.dataset.timezone = mode;
    writeSavedTimezoneMode(mode);
  }, [mode]);

  useEffect(() => {
    function onStorage(e: StorageEvent) {
      if (e.key === TIMEZONE_STORAGE_KEY) {
        setModeState(e.newValue === 'local' ? 'local' : 'utc');
      }
    }
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);

  const setMode = useCallback((next: TimezoneMode) => {
    setModeState(next);
  }, []);

  const toggleMode = useCallback(() => {
    setModeState((prev) => (prev === 'utc' ? 'local' : 'utc'));
  }, []);

  const value = useMemo<TimezoneContextValue>(() => {
    const now = new Date();
    const activeTimeZone = resolveTimeZone(mode, browserIanaTimeZone);
    const localOffsetLabel = getUtcOffsetLabel(now, 'local', browserIanaTimeZone);
    const activeOffsetLabel = mode === 'utc' ? 'UTC' : localOffsetLabel;

    return {
      mode,
      setMode,
      toggleMode,
      browserIanaTimeZone,
      activeTimeZone,
      activeOffsetLabel,
      localOffsetLabel,
      formatDateTime: (input, opts) =>
        formatDateTime(input, mode, { timeZone: activeTimeZone, ...opts }),
      formatDateOnly: (input, opts) =>
        formatDateOnly(input, mode, { timeZone: activeTimeZone, ...opts }),
      formatMonthDay: (input, opts) =>
        formatMonthDay(input, mode, { timeZone: activeTimeZone, ...opts }),
      formatTimeOnly: (input, opts) =>
        formatTimeOnly(input, mode, { timeZone: activeTimeZone, ...opts }),
      formatShortRelativeTime: (input, opts) =>
        formatShortRelativeTime(input, mode, { timeZone: activeTimeZone, ...opts }),
      localizeUtcText: (text) => localizeEmbeddedUtcText(text, mode, activeTimeZone),
    };
  }, [browserIanaTimeZone, mode, setMode, toggleMode]);

  return <TimezoneContext.Provider value={value}>{children}</TimezoneContext.Provider>;
}

export function useTimezone(): TimezoneContextValue {
  return useContext(TimezoneContext);
}
