import { instantOf, timeZone, wallMs } from '$lib/rich-chart-time';

const DAY_MS = 86_400_000;

/** A wall-clock day in a zone: its calendar date as UTC midnight ms, and its weekday (0 = Sunday). */
export interface ZonedDay { day: number; weekday: number }

export function zonedDay(instant: number, zone: string): ZonedDay {
  const wall = wallMs(instant, timeZone(zone));
  const day = Math.floor(wall / DAY_MS) * DAY_MS;
  return { day, weekday: new Date(day).getUTCDay() };
}

/** The instant the zone's clock reads `minutes` after midnight on `day` (+ `offset` days). */
export function atClock(day: number, minutes: number, zone: string, offset = 0): number {
  return instantOf(day + offset * DAY_MS + minutes * 60_000, timeZone(zone));
}

/** Minutes after midnight of a 24-hour `HH:MM`; null when it is not one. */
export function clockMinutes(value: unknown): number | null {
  if (typeof value !== 'string') return null;
  const match = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(value.trim());
  return match ? Number(match[1]) * 60 + Number(match[2]) : null;
}

/** Days from `from` to the next `weekday` strictly after it (1 to 7). */
export function daysUntil(from: number, weekday: number): number {
  return ((weekday - from + 6) % 7) + 1;
}

/**
 * A short reading of an instant for a menu or chip: the time today, else the
 * weekday and time within a week, else the date and time.
 */
export function shortWhen(instant: number, now: number, zone: string, language: 'cs' | 'en'): string {
  const tz = timeZone(zone);
  const locale = language === 'cs' ? 'cs-CZ' : 'en-GB';
  const time = new Intl.DateTimeFormat(locale, { timeZone: tz, hour: 'numeric', minute: '2-digit', hourCycle: 'h23' }).format(instant);
  const days = Math.round((zonedDay(instant, tz).day - zonedDay(now, tz).day) / DAY_MS);
  if (days === 0) return time;
  const weekday = new Intl.DateTimeFormat(locale, { timeZone: tz, weekday: 'short' }).format(instant);
  if (days > 0 && days < 7) return `${weekday} ${time}`;
  const date = new Intl.DateTimeFormat(locale, { timeZone: tz, day: 'numeric', month: 'numeric' }).format(instant);
  return `${weekday} ${date} ${time}`;
}
