import { describe, expect, it } from 'vitest';

import { snoozeUntil } from './notice-snooze';
import { endedPageNotices, noticeHidden, noticeKey, rowNoticeKey, unsnoozed, visibleIssues } from './notices';
import type { DashboardIssue, DismissedNotice } from '$lib/types/api';

const NOW = Date.parse('2026-12-19T10:00:00Z');
const issue = (severity: DashboardIssue['severity'], overrides: Partial<DashboardIssue> = {}): DashboardIssue => ({
  id: 'provider-monitor:claude', severity, kind: 'provider_quota', title: 'Claude: low available quota', detail: '',
  resource: { type: 'llm_provider', id: 'claude', label: 'Claude' }, observed_at: null, action_url: '/settings', ...overrides,
});
const dismissedAt = (level: DismissedNotice['level'], until: string | null = null): DismissedNotice => ({ level, until });

describe('a dismissed notice', () => {
  it('stays hidden while it is no worse than when it was dismissed', () => {
    expect(noticeHidden('warning', dismissedAt('warning'), NOW)).toBe(true);
    expect(noticeHidden('info', dismissedAt('warning'), NOW)).toBe(true);
  });

  it('comes back when it crosses to a worse severity', () => {
    expect(noticeHidden('critical', dismissedAt('warning'), NOW)).toBe(false);
    expect(noticeHidden('warning', dismissedAt('info'), NOW)).toBe(false);
  });

  it('is shown when nothing was dismissed', () => {
    expect(noticeHidden('critical', undefined, NOW)).toBe(false);
  });

  it('comes back when its snooze ends, and not before', () => {
    const until = new Date(NOW + 60_000).toISOString();
    expect(noticeHidden('warning', dismissedAt('warning', until), NOW)).toBe(true);
    expect(noticeHidden('warning', dismissedAt('warning', until), NOW + 60_000)).toBe(false);
  });
});

describe('filtering what the dashboard lists', () => {
  const choices = { [noticeKey(issue('warning'))]: dismissedAt('warning') };

  it('drops dismissed issues and keeps the others', () => {
    const other = issue('warning', { id: 'exec-1', kind: 'executor_degraded' });
    expect(visibleIssues([issue('warning'), other], choices, NOW)).toEqual([other]);
    expect(visibleIssues([issue('critical')], choices, NOW)).toEqual([issue('critical')]);
  });

  it('drops snoozed rows by key', () => {
    const key = rowNoticeKey('work', 'task:t1');
    const rows = [{ id: 'task:t1' }, { id: 'task:t2' }];
    const snoozed = { [key]: dismissedAt('info', new Date(NOW + 3_600_000).toISOString()) };
    expect(unsnoozed(rows, (row) => rowNoticeKey('work', row.id), snoozed, NOW)).toEqual([{ id: 'task:t2' }]);
    expect(unsnoozed(rows, (row) => rowNoticeKey('work', row.id), snoozed, NOW + 3_600_000)).toEqual(rows);
  });
});

describe('dismissals of notices only the page computes', () => {
  const memory = { kind: 'provider_unavailable' as const, id: 'provider-memory' };
  const choices = {
    'provider_unavailable:provider-memory': dismissedAt('warning'),
    'getting_started:getting-started': dismissedAt('info'),
    'provider_quota:provider-monitor:claude': dismissedAt('warning'),
    'work:task:t1': dismissedAt('info', new Date(NOW + 3_600_000).toISOString()),
  };

  it('are forgotten once the notice is gone, so the next incident shows', () => {
    expect(endedPageNotices(choices, [memory])).toEqual(['getting_started:getting-started']);
    expect(endedPageNotices(choices, [])).toEqual([
      'provider_unavailable:provider-memory', 'getting_started:getting-started',
    ]);
  });

  it('never include what the server owns or a snoozed row', () => {
    const ended = endedPageNotices(choices, []);
    expect(ended).not.toContain('provider_quota:provider-monitor:claude');
    expect(ended).not.toContain('work:task:t1');
  });
});

describe('snooze presets', () => {
  it('end at the person\'s own morning and evening', () => {
    const now = Date.parse('2026-12-19T10:30:00Z');
    expect(snoozeUntil('hour', now, 'UTC')).toBe('2026-12-19T11:30:00.000Z');
    expect(snoozeUntil('evening', now, 'UTC')).toBe('2026-12-19T18:00:00.000Z');
    expect(snoozeUntil('morning', now, 'UTC')).toBe('2026-12-20T08:00:00.000Z');
    // The next Monday after Saturday 19 Dec 2026.
    expect(snoozeUntil('next_week', now, 'UTC')).toBe('2026-12-21T08:00:00.000Z');
  });
});
