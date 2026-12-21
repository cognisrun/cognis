/**
 * How the dashboard says when something last happened, in the reader's language:
 * minutes and hours while it is recent, "yesterday", then the weekday with the time
 * for the rest of the week, then the date. Never a raw minute count.
 */

const MINUTE = 60_000;
const HOUR = 3_600_000;

function startOfDay(at: number): number {
  const date = new Date(at);
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}

/** Epoch milliseconds of an ISO timestamp (UTC when it carries no zone) or number; null when unusable. */
export function activityTimestamp(value: string | number | null | undefined): number | null {
  if (value === null || value === undefined || value === '') return null;
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  const zoned = /[Zz]|[+-]\d{2}:?\d{2}$/.test(value) ? value : `${value}Z`;
  const parsed = Date.parse(zoned);
  return Number.isFinite(parsed) ? parsed : null;
}

export interface ActivityTimeOptions {
  now?: number;
  /** BCP 47 tag; the browser language when omitted. */
  locale?: string;
}

export function formatActivityTime(
  value: string | number | null | undefined,
  { now = Date.now(), locale }: ActivityTimeOptions = {},
): string {
  const at = activityTimestamp(value);
  if (at === null) return '';
  const relative = new Intl.RelativeTimeFormat(locale, { numeric: 'auto', style: 'narrow' });
  const age = Math.max(0, now - at);
  if (age < MINUTE) return relative.format(0, 'second');
  if (age < HOUR) return relative.format(-Math.floor(age / MINUTE), 'minute');
  if (age < 24 * HOUR) return relative.format(-Math.floor(age / HOUR), 'hour');
  const days = Math.round((startOfDay(now) - startOfDay(at)) / (24 * HOUR));
  if (days <= 1) return relative.format(-1, 'day');
  if (days < 7) {
    return new Date(at).toLocaleString(locale, { weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  }
  const sameYear = new Date(at).getFullYear() === new Date(now).getFullYear();
  return new Date(at).toLocaleDateString(locale, { day: 'numeric', month: 'short', ...(sameYear ? {} : { year: 'numeric' }) });
}
