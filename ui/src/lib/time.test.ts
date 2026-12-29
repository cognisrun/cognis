import { describe, expect, it } from 'vitest';

import { formatCompactTime, formatRelativeTime } from './time';

describe('time formatting', () => {
  it('does not present missing timestamps as just now', () => {
    expect(formatRelativeTime(null)).toBe('');
    expect(formatCompactTime(null)).toBe('');
  });

  it('shows an event newer than the shared clock as just now', () => {
    const clock = new Date('2026-12-28T10:00:00Z');
    expect(formatCompactTime('2026-12-28T10:00:45Z', clock)).toMatch(/ · just now$/);
    expect(formatCompactTime('2026-12-28T09:59:15Z', clock)).toMatch(/ · 45 seconds ago$/);
  });

  it('keeps times that lie ahead in the future, also within a minute', () => {
    const clock = new Date('2026-12-28T10:00:00Z');
    expect(formatRelativeTime('2026-12-28T10:00:45Z', clock)).toBe('in 45 seconds');
    expect(formatRelativeTime('2026-12-28T10:05:00Z', clock)).toBe('in 5 minutes');
  });
});
