import { describe, expect, it } from 'vitest';
import { taskTime } from './brief';

describe('taskTime', () => {
  it('shows the time of a timed deadline', () => {
    expect(taskTime({ stamp: '2026-12-16T21:52', delta: 0 }, true)).toBe('Dnes · 21:52');
  });

  it('shows only the day for a date-only or local-midnight deadline', () => {
    expect(taskTime({ stamp: '2026-12-16T00:00', delta: 0 }, true)).toBe('Dnes');
    expect(taskTime({ stamp: '2026-12-17', delta: 1 }, false)).toBe('Tomorrow');
  });
});
