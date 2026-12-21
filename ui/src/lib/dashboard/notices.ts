/**
 * Dismissed and snoozed dashboard notices: the one rule for when a dismissal still hides what it
 * hid. The server applies the same rule to the issues it lists (`cognis/api/dashboard_issues.py`);
 * the page applies it to what only the page knows (provider health, first-run setup, rows that
 * wait for the person) and at once to a dismissal it just sent. Types only: the app shell's badge uses
 * it, so nothing heavy may be imported here (the snooze presets live in `notice-snooze.ts`).
 */
import type { DashboardIssue, DismissedNotice } from '$lib/types/api';

type Severity = DismissedNotice['level'];
const RANK: Record<Severity, number> = { critical: 0, warning: 1, info: 2 };

/** The key a notice's dismissal is stored under: the server names its own issues', the page its own. */
export const noticeKey = (issue: Pick<DashboardIssue, 'kind' | 'id' | 'notice_key'>): string => issue.notice_key || `${issue.kind}:${issue.id}`;
/** A row that waits for the person (a work item, a request, a notification) can be snoozed under this key. */
export const rowNoticeKey = (kind: 'work' | 'attention' | 'notification', id: string): string => `${kind}:${id}`;

/**
 * Whether `entry` still hides a notice of `severity` at `now`: not past its snooze, and not worse
 * than when it was dismissed (a quota alert dismissed at warning returns at critical, not at the
 * next percent).
 */
export function noticeHidden(severity: Severity, entry: DismissedNotice | undefined, now: number): boolean {
  if (!entry) return false;
  if (entry.until !== null && Date.parse(entry.until) <= now) return false;
  return RANK[severity] >= RANK[entry.level];
}

/** Kinds of notice only the page can compute (the server never lists them, so it cannot end their dismissals). */
export const PAGE_NOTICE_KINDS: readonly string[] = ['provider_unavailable', 'getting_started'];

/**
 * Dismissals of page-only notices whose incident has ended: the notice is not there now, so the
 * next time it appears it is a new one and must show. `current` is every page notice present now;
 * pass it only when the page has read what it computes them from.
 */
export function endedPageNotices(
  dismissed: Readonly<Record<string, DismissedNotice>>, current: readonly Pick<DashboardIssue, 'kind' | 'id' | 'notice_key'>[],
): string[] {
  const present = new Set(current.map(noticeKey));
  return Object.keys(dismissed).filter((key) => PAGE_NOTICE_KINDS.includes(key.split(':', 1)[0]) && !present.has(key));
}

export function visibleIssues(
  issues: readonly DashboardIssue[], dismissed: Readonly<Record<string, DismissedNotice>>, now: number,
): DashboardIssue[] {
  return issues.filter((issue) => !noticeHidden(issue.severity, dismissed[noticeKey(issue)], now));
}

/** Rows (not issues) that are not snoozed: a row has no severity, so only the snooze time matters. */
export function unsnoozed<T>(
  rows: readonly T[], keyOf: (row: T) => string, dismissed: Readonly<Record<string, DismissedNotice>>, now: number,
): T[] {
  return rows.filter((row) => !noticeHidden('info', dismissed[keyOf(row)], now));
}
