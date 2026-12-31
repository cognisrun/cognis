const relativeFormatter = new Intl.RelativeTimeFormat('en', { numeric: 'auto' });

function normalizeDate(value: string | null): Date | null {
  if (!value) {
    return null;
  }
  // Backend stores UTC timestamps.  SQLite returns them without a
  // timezone suffix, which JavaScript interprets as local time.
  // Append 'Z' when no timezone indicator is present so the Date
  // constructor treats the value as UTC.
  let normalized = value;
  if (!/[Zz]|[+-]\d{2}:?\d{2}$/.test(normalized)) {
    normalized += 'Z';
  }
  const parsed = new Date(normalized);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

export function formatAbsoluteTime(value: string | null, format?: Intl.DateTimeFormatOptions): string {
  const parsed = normalizeDate(value);
  if (!parsed) {
    return 'Unknown time';
  }
  return parsed.toLocaleString(undefined, format);
}

/** Format as "HH:MM" (24h). */
export function formatShortTime(value: string | null): string {
  const parsed = normalizeDate(value);
  if (!parsed) {
    return '';
  }
  return parsed.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
}

export function formatRelativeTime(value: string | null, now = new Date()): string {
  const parsed = normalizeDate(value);
  if (!parsed) {
    return '';
  }
  const diffMs = parsed.getTime() - now.getTime();
  const diffSeconds = Math.round(diffMs / 1000);
  const absSeconds = Math.abs(diffSeconds);

  if (absSeconds < 10) {
    return 'just now';
  }
  if (absSeconds < 60) {
    return relativeFormatter.format(diffSeconds, 'second');
  }

  const diffMinutes = Math.round(diffSeconds / 60);
  if (Math.abs(diffMinutes) < 60) {
    return relativeFormatter.format(diffMinutes, 'minute');
  }

  const diffHours = Math.round(diffMinutes / 60);
  if (Math.abs(diffHours) < 24) {
    return relativeFormatter.format(diffHours, 'hour');
  }

  const diffDays = Math.round(diffHours / 24);
  if (Math.abs(diffDays) < 30) {
    return relativeFormatter.format(diffDays, 'day');
  }

  const diffMonths = Math.round(diffDays / 30);
  if (Math.abs(diffMonths) < 12) {
    return relativeFormatter.format(diffMonths, 'month');
  }

  const diffYears = Math.round(diffMonths / 12);
  return relativeFormatter.format(diffYears, 'year');
}

/**
 * Format a duration between two ISO timestamps as a human-readable string.
 *
 * Uses {@link normalizeDate} internally so SQLite timestamps without a
 * timezone suffix are correctly interpreted as UTC.  When `endIso` is
 * null/undefined the duration is computed against `nowMs` (defaults to
 * `Date.now()`), which is useful for live-updating running durations.
 */
export function formatDuration(
  startIso: string | null | undefined,
  endIso: string | null | undefined,
  nowMs: number = Date.now(),
): string {
  if (!startIso) return '';
  const start = normalizeDate(startIso);
  if (!start) return '';
  const end = endIso ? normalizeDate(endIso) : null;
  const endMs = end ? end.getTime() : nowMs;
  const seconds = Math.max(0, Math.floor((endMs - start.getTime()) / 1000));
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${seconds % 60}s`;
  const hours = Math.floor(minutes / 60);
  return `${hours}h ${minutes % 60}m`;
}

/**
 * Format when something happened as "20:34 · 3 minutes ago". Updates via the `now` parameter.
 *
 * The shared clock can be up to a minute behind a new event, so an event later than `now`
 * counts as just now. Use {@link formatRelativeTime} for times that can lie ahead.
 */
export function formatCompactTime(value: string | null, now = new Date()): string {
  const at = normalizeDate(value);
  if (!at) {
    return '';
  }
  const short = formatShortTime(value);
  const relative = formatRelativeTime(value, at > now ? at : now);
  return `${short} · ${relative}`;
}
