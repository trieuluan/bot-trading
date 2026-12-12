import test from 'node:test';
import assert from 'node:assert/strict';

import {
  formatChartCrosshairTime,
  formatChartTickMark,
  formatDateOnly,
  formatDateTime,
  formatMonthDay,
  formatShortRelativeTime,
  formatTimeOnly,
  getUtcOffsetLabel,
  localizeEmbeddedUtcText,
  parseTimestampToDate,
  resolveTimeZone,
} from '../src/lib/timezone.ts';

test('formatDateTime handles UTC default and midnight rollover forward/backward', () => {
  const dec11_2000 = Math.floor(Date.UTC(2026, 11, 11, 20, 0, 0) / 1000);
  const dec12_0200 = Math.floor(Date.UTC(2026, 11, 12, 2, 0, 0) / 1000);

  assert.equal(formatDateTime(dec11_2000, 'utc'), '2026-12-11 20:00 UTC');
  // Asia/Ho_Chi_Minh (UTC+7): 20:00 UTC rolls into next day 03:00
  assert.equal(
    formatDateTime(dec11_2000, 'local', { timeZone: 'Asia/Ho_Chi_Minh' }),
    '2026-12-12 03:00 UTC+7',
  );
  assert.equal(
    formatDateOnly(dec11_2000, 'local', { timeZone: 'Asia/Ho_Chi_Minh' }),
    '2026-12-12',
  );

  // America/New_York (EST = UTC-5 in December): 02:00 UTC rolls back to Dec 11 21:00
  assert.equal(
    formatDateTime(dec12_0200, 'local', { timeZone: 'America/New_York' }),
    '2026-12-11 21:00 UTC-5',
  );
  assert.equal(
    formatDateOnly(dec12_0200, 'local', { timeZone: 'America/New_York' }),
    '2026-12-11',
  );
});

test('DST transitions resolve per-timestamp for America/New_York and Europe/London', () => {
  // 2026-03-08 US spring forward (07:00 UTC is the transition: 01:59 EST -> 03:00 EDT)
  const beforeSpring = Date.UTC(2026, 2, 8, 6, 30, 0) / 1000;
  const afterSpring = Date.UTC(2026, 2, 8, 7, 30, 0) / 1000;
  assert.equal(
    formatDateTime(beforeSpring, 'local', { timeZone: 'America/New_York' }),
    '2026-03-08 01:30 UTC-5',
  );
  assert.equal(
    formatDateTime(afterSpring, 'local', { timeZone: 'America/New_York' }),
    '2026-03-08 03:30 UTC-4',
  );

  // 2026-11-01 US fall back (06:00 UTC is the transition: 01:59 EDT -> 01:00 EST)
  const beforeFall = Date.UTC(2026, 10, 1, 5, 30, 0) / 1000;
  const afterFall = Date.UTC(2026, 10, 1, 6, 30, 0) / 1000;
  assert.equal(
    formatDateTime(beforeFall, 'local', { timeZone: 'America/New_York' }),
    '2026-11-01 01:30 UTC-4',
  );
  assert.equal(
    formatDateTime(afterFall, 'local', { timeZone: 'America/New_York' }),
    '2026-11-01 01:30 UTC-5',
  );

  // Europe/London winter (UTC+0) vs summer BST (UTC+1)
  const janLondon = Date.UTC(2026, 0, 15, 12, 0, 0) / 1000;
  const julLondon = Date.UTC(2026, 6, 15, 12, 0, 0) / 1000;
  assert.equal(
    formatDateTime(janLondon, 'local', { timeZone: 'Europe/London' }),
    '2026-01-15 12:00 UTC+0',
  );
  assert.equal(
    formatDateTime(julLondon, 'local', { timeZone: 'Europe/London' }),
    '2026-07-15 13:00 UTC+1',
  );
});

test('supports half-hour offsets and invalid timezone fallback', () => {
  const ts = Date.UTC(2026, 11, 12, 8, 0, 0) / 1000;
  assert.equal(
    formatDateTime(ts, 'local', { timeZone: 'Asia/Kolkata' }),
    '2026-12-12 13:30 UTC+5:30',
  );
  assert.equal(getUtcOffsetLabel(new Date(ts * 1000), 'local', 'Asia/Kolkata'), 'UTC+5:30');
  assert.equal(resolveTimeZone('local', 'Invalid/Zone_Name'), 'UTC');
});

test('parseTimestampToDate handles backend _iso_utc, naive ISO, epoch ms/s, and invalid inputs safely', () => {
  const expectedMs = Date.UTC(2026, 11, 12, 8, 0, 0);
  const expectedSec = Math.floor(expectedMs / 1000);

  assert.equal(parseTimestampToDate(expectedSec)?.getTime(), expectedMs);
  assert.equal(parseTimestampToDate(expectedMs)?.getTime(), expectedMs);
  assert.equal(parseTimestampToDate(String(expectedSec))?.getTime(), expectedMs);
  assert.equal(parseTimestampToDate('2026-12-12 08:00 UTC')?.getTime(), expectedMs);
  assert.equal(parseTimestampToDate('2026-12-12T08:00:00')?.getTime(), expectedMs);
  assert.equal(parseTimestampToDate('2026-12-12T08:00:00Z')?.getTime(), expectedMs);

  for (const bad of [null, undefined, NaN, Infinity, 0, -100, '', '  ', 'unavailable', '—', 'not-a-date']) {
    assert.equal(parseTimestampToDate(bad), null, `Expected null for ${String(bad)}`);
    assert.equal(formatDateTime(bad, 'utc'), '—');
    assert.equal(formatDateTime(bad, 'local', { timeZone: 'Asia/Ho_Chi_Minh' }), '—');
    assert.equal(formatDateOnly(bad, 'local', { timeZone: 'Asia/Ho_Chi_Minh' }), '—');
  }
});

test('formatShortRelativeTime, formatTimeOnly, formatMonthDay, and localizeEmbeddedUtcText', () => {
  const dec11_2000 = Date.UTC(2026, 11, 11, 20, 0, 0) / 1000;
  const dec12_0800 = Date.UTC(2026, 11, 12, 8, 0, 0) / 1000;

  // In UTC, dec11_2000 is yesterday relative to dec12_0800; in UTC+7 both are Dec 12!
  assert.equal(
    formatShortRelativeTime(dec11_2000, 'utc', { now: dec12_0800 }),
    '11/12 20:00',
  );
  assert.equal(
    formatShortRelativeTime(dec11_2000, 'local', { timeZone: 'Asia/Ho_Chi_Minh', now: dec12_0800 }),
    '03:00',
  );

  assert.equal(formatTimeOnly(dec11_2000, 'utc', { compactTz: true }), '20:00Z');
  assert.equal(
    formatTimeOnly(dec11_2000, 'local', { timeZone: 'Asia/Ho_Chi_Minh', compactTz: true, includeDate: true }),
    '12/12 03:00+7',
  );
  assert.equal(
    formatMonthDay(dec11_2000, 'local', { timeZone: 'Asia/Ho_Chi_Minh' }),
    '12-12',
  );

  const rawSummary = 'Nến 2026-12-11 20:00 UTC: chưa có điểm vào (4 checks)';
  assert.equal(localizeEmbeddedUtcText(rawSummary, 'utc', 'Asia/Ho_Chi_Minh'), rawSummary);
  assert.equal(
    localizeEmbeddedUtcText(rawSummary, 'local', 'Asia/Ho_Chi_Minh'),
    'Nến 2026-12-12 03:00 UTC+7: chưa có điểm vào (4 checks)',
  );
});

test('formatChartCrosshairTime and formatChartTickMark preserve epoch and show DST/day boundaries', () => {
  const dec12_0000 = Date.UTC(2026, 11, 12, 0, 0, 0) / 1000;
  const jul15_1200 = Date.UTC(2026, 6, 15, 12, 0, 0) / 1000;

  assert.equal(formatChartCrosshairTime(dec12_0000, 'utc'), '12/12/26 00:00 UTC');
  assert.equal(
    formatChartCrosshairTime(dec12_0000, 'local', 'Asia/Ho_Chi_Minh'),
    '12/12/26 07:00 UTC+7',
  );
  assert.equal(
    formatChartCrosshairTime(jul15_1200, 'local', 'America/New_York'),
    '15/07/26 08:00 UTC-4',
  );

  // TickMarkType: 0=Year, 1=Month, 2=DayOfMonth, 3=Time, 4=TimeWithSeconds
  assert.equal(formatChartTickMark(dec12_0000, 0, 'utc'), '2026');
  assert.equal(formatChartTickMark(dec12_0000, 1, 'utc'), '12/26');
  assert.equal(formatChartTickMark(dec12_0000, 2, 'utc'), '12/12');
  assert.equal(
    formatChartTickMark(dec12_0000, 2, 'local', 'Asia/Ho_Chi_Minh', 'H4'),
    '12/12 07:00',
  );
  // 17:00 UTC = 00:00 local in UTC+7 -> clean DD/MM midnight tick
  const dec11_1700 = Date.UTC(2026, 11, 11, 17, 0, 0) / 1000;
  assert.equal(
    formatChartTickMark(dec11_1700, 3, 'local', 'Asia/Ho_Chi_Minh', 'H1'),
    '12/12',
  );
});
