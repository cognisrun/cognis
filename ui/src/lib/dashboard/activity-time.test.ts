import { describe, expect, it } from 'vitest';

import { activityTimestamp, formatActivityTime } from './activity-time';

// Wednesday 16 December 2026, 15:00 local time. Local constructors keep the expectations independent of the host zone.
const now = new Date(2026, 11, 16, 15, 0).getTime();
const ago = (ms: number) => new Date(now - ms).toISOString();
const MINUTE = 60_000;
const HOUR = 3_600_000;

describe('formatActivityTime', () => {
  it('names minutes and hours in English', () => {
    expect(formatActivityTime(ago(30_000), { now, locale: 'en' })).toBe('now');
    expect(formatActivityTime(ago(18 * MINUTE), { now, locale: 'en' })).toBe('18m ago');
    expect(formatActivityTime(ago(18 * HOUR), { now, locale: 'en' })).toBe('18h ago');
  });

  it('names minutes and hours in Czech', () => {
    expect(formatActivityTime(ago(30_000), { now, locale: 'cs' })).toBe('nyní');
    expect(formatActivityTime(ago(18 * MINUTE), { now, locale: 'cs' })).toBe('před 18 min');
    expect(formatActivityTime(ago(18 * HOUR), { now, locale: 'cs' })).toBe('před 18 h');
  });

  it('says yesterday for the previous calendar day beyond a day ago', () => {
    const yesterdayMorning = new Date(2026, 11, 15, 6, 5).getTime(); // 33 h before `now`
    expect(formatActivityTime(yesterdayMorning, { now, locale: 'en' })).toBe('yesterday');
    expect(formatActivityTime(yesterdayMorning, { now, locale: 'cs' })).toBe('včera');
  });

  it('gives the weekday and time within the last week', () => {
    const monday = new Date(2026, 11, 14, 14, 20).getTime();
    expect(formatActivityTime(monday, { now, locale: 'en' })).toBe('Mon 14:20');
    expect(formatActivityTime(monday, { now, locale: 'cs' })).toBe('po 14:20');
  });

  it('gives the date after a week, with the year only when it differs', () => {
    expect(formatActivityTime(new Date(2026, 10, 14, 9, 0).getTime(), { now, locale: 'en' })).toBe('Nov 14');
    expect(formatActivityTime(new Date(2026, 10, 14, 9, 0).getTime(), { now, locale: 'cs' })).toBe('14. 11.');
    expect(formatActivityTime(new Date(2025, 10, 14, 9, 0).getTime(), { now, locale: 'en' })).toBe('Nov 14, 2025');
  });

  it('never prints a raw minute count for old activity', () => {
    expect(formatActivityTime(ago(1104 * MINUTE), { now, locale: 'en' })).not.toMatch(/1104|min/);
  });

  it('returns nothing without a usable time', () => {
    expect(formatActivityTime(null, { now })).toBe('');
    expect(formatActivityTime('not a date', { now })).toBe('');
  });
});

describe('activityTimestamp', () => {
  it('reads zone-less backend timestamps as UTC', () => {
    expect(activityTimestamp('2026-12-16T10:00:00')).toBe(Date.UTC(2026, 11, 16, 10, 0, 0));
  });
});
