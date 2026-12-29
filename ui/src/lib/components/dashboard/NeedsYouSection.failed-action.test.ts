import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { get, writable } from 'svelte/store';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { inbox } from '$lib/stores/inbox';
import { closeTaskDetails, taskDetailsTarget } from '$lib/stores/taskDetails';
import type { InboxItem, WorkItem } from '$lib/types/api';
import NeedsYouSection from './NeedsYouSection.svelte';

const goto = vi.hoisted(() => vi.fn());
vi.mock('$app/navigation', () => ({ goto }));
const act = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/client', () => ({
  api: { workItems: { act }, agents: { listAll: () => Promise.resolve([]) } },
  asApiError: (error: unknown) => error instanceof Error ? error : new Error(String(error)),
}));
const request = vi.hoisted(() => vi.fn());
vi.mock('$lib/feedback/transport', () => ({ request }));
vi.mock('$lib/stores/auth', () => {
  const store = writable({ user: { email: 'owner@example.com', role: 'user' } });
  return { auth: { subscribe: store.subscribe, getSnapshot: () => get(store) } };
});

// A real preferences store: dismissing writes the entry, as the server-confirmed store does.
const prefs = vi.hoisted(() => ({ notices: null as unknown as import('svelte/store').Writable<Record<string, unknown>> }));
vi.mock('$lib/stores/userPreferences', async () => {
  const { writable: make } = await import('svelte/store');
  prefs.notices = make({});
  const dismissNotice = vi.fn(async (key: string, level: string, until: string | null = null) => {
    prefs.notices.update((value) => ({ ...value, [key]: { level, until } }));
  });
  const restoreNotice = vi.fn(async (key: string) => {
    prefs.notices.update(({ [key]: _gone, ...rest }) => rest);
  });
  const userPreferences = { subscribe: (run: (value: unknown) => void) => prefs.notices.subscribe((notices) => run({ display: { dismissed_notices: notices } })) };
  return { userPreferences, dismissNotice, restoreNotice };
});
import { dismissNotice } from '$lib/stores/userPreferences';

const failed: WorkItem = {
  id: 'task:t7', kind: 'task', title: 'Let it lapse', agent_id: 'atlas', project_id: null,
  origin: { type: 'document', id: 'dlv_doc', label: 'Weekly decisions', anchor: 'action:lapse' },
  external: null, state: 'failed', waiting: null, step: null, last_result: null,
  failure: { reason: 'Tool failed.', at: '2026-12-16T11:00:00Z' },
  open_url: '/tasks/t7', started_at: null, updated_at: '2026-12-16T11:00:00Z', actions: ['retry', 'open'],
};
const waiting: WorkItem = {
  id: 'task:t9', kind: 'task', title: 'Publish the report', agent_id: 'atlas', project_id: null,
  origin: { type: 'chat', id: 'c1', label: 'Reports', anchor: null },
  external: null, state: 'waiting_for_you', waiting: { kind: 'question', prompt: 'Which format?', options: [], since: '2026-12-16T10:00:00Z' },
  step: null, last_result: null, failure: null,
  open_url: '/tasks/t9', started_at: null, updated_at: '2026-12-16T10:00:00Z', actions: ['answer', 'open'],
};
const notification = (over: Partial<InboxItem>): InboxItem => ({
  notification_id: 'n1', kind: 'task.failed', title: 'Let it lapse didn\'t go through', body: 'Weekly decisions',
  href: '/d/dlv_doc?action=lapse', created_at: '2026-12-16T11:00:00Z', read_at: null, ...over,
} as InboxItem);
const setInbox = (items: InboxItem[]) => inbox.set({
  items, unreadCount: items.length, loading: false, error: null, cursor: null, unreadOnly: false, initialized: true,
});

beforeEach(() => {
  // Sheets animate; jsdom has no Web Animations.
  Element.prototype.animate = (() => ({ finished: Promise.resolve(), cancel() {}, addEventListener() {} })) as never;
  act.mockReset(); goto.mockReset(); request.mockReset(); closeTaskDetails(); prefs.notices.set({});
  vi.mocked(dismissNotice).mockClear();
  setInbox([]);
});

describe('a document action that did not go through, in Needs you', () => {
  it('is one row naming the action and the document, with nothing about tasks, snoozing or logs', () => {
    render(NeedsYouSection, { work: [failed] });

    const row = screen.getByTestId('dashboard-needs-you-work:task:t7');
    expect(row).toHaveTextContent("Let it lapse didn't go through");
    expect(row).toHaveTextContent('Weekly decisions');
    expect(row.textContent).not.toMatch(/\btasks?\b|Goal|failed|Details|snooze|remind|Tool failed|Retry|Try again/i);
    expect(within(row).getAllByRole('button').map((item) => item.getAttribute('aria-label'))).toEqual([
      "Let it lapse didn't go through", "More actions for Let it lapse didn't go through",
    ]);
  });

  it('opens the document at the button, where its detail is; it never re-runs the old work', async () => {
    render(NeedsYouSection, { work: [failed] });

    await fireEvent.click(screen.getByRole('button', { name: "Let it lapse didn't go through" }));
    expect(goto).toHaveBeenCalledWith('/d/dlv_doc?action=lapse');
    expect(act).not.toHaveBeenCalled();
    expect(get(taskDetailsTarget)).toBeNull();
  });

  it('has no Open in its menu (the row opens), only Dismiss, which runs at once', async () => {
    render(NeedsYouSection, { work: [failed] });

    await fireEvent.click(screen.getByRole('button', { name: /More actions for Let it lapse/ }));
    expect(screen.queryByTestId('row-menu')).toBeNull();
    expect(dismissNotice).toHaveBeenCalledWith('work:task:t7', 'info');
    expect(goto).not.toHaveBeenCalled();
  });

  it('lists the failure once: its notification, which opens the document, is not a second row', () => {
    setInbox([notification({})]);
    render(NeedsYouSection, { work: [failed] });
    expect(screen.getAllByTestId(/^dashboard-(needs-you|notification)-/)).toHaveLength(1);
  });
});

describe('Try again and Ask the agent on the row itself', () => {
  const run = (id: string, status: string, extra = {}) => ({
    run_id: id, deliverable_id: 'dlv_doc', action: 'lapse', status, error: null, error_source: null, inputs: { note: 'x' },
    can_retry: status === 'failed', retried_by: null, created_at: '2026-12-16T11:00:00Z', ...extra,
  });
  const withRun: WorkItem = { ...failed, action_run: { document_id: 'dlv_doc', action: 'lapse', run_id: 'run_1' } };
  const fix = { state: 'none', can_send: true, agent_name: 'Atlas', conversation_id: null, turn_id: null, thread_id: null };

  it('runs the same data in one tap and says that it runs, although the failure left the list', async () => {
    const posted: unknown[] = [];
    request.mockImplementation(async (path: string, init?: RequestInit) => {
      if (init?.method === 'POST') { posted.push([path, JSON.parse(init.body as string)]); return run('run_2', 'running'); }
      return path.endsWith('/fix') ? fix : run('run_1', 'failed');
    });
    const view = render(NeedsYouSection, { work: [withRun] });

    expect(await screen.findByRole('button', { name: 'Ask Atlas to fix it' })).toBeEnabled();
    await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText('Running…')).toBeVisible();
    expect(posted).toEqual([['/api/v1/deliverables/dlv_doc/actions/lapse/runs',
      { idempotency_key: 'retry:run_1', retry_of: 'run_1', confirm_repeat: false }]]);
    await view.rerender({ work: [] });
    expect(screen.getByText('Running…')).toBeVisible();
    expect(goto).not.toHaveBeenCalled();
  });

  it('asks before repeating what may already be done', async () => {
    const confirmations: boolean[] = [];
    request.mockImplementation(async (path: string, init?: RequestInit) => {
      if (init?.method !== 'POST') return path.endsWith('/fix') ? fix : run('run_1', 'failed');
      const { confirm_repeat } = JSON.parse(init.body as string);
      confirmations.push(confirm_repeat);
      if (!confirm_repeat) throw Object.assign(new Error('Part of this may already have been done. Run it again?'), { code: 'repeat_unconfirmed' });
      return run('run_2', 'running');
    });
    render(NeedsYouSection, { work: [withRun] });

    await fireEvent.click(await screen.findByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Part of this may already have been done.');
    await fireEvent.click(screen.getByRole('button', { name: 'Run it again' }));
    expect(await screen.findByText('Running…')).toBeVisible();
    expect(confirmations).toEqual([false, true]);
  });

  it('opens the document at that run', async () => {
    request.mockResolvedValue(run('run_1', 'failed'));
    render(NeedsYouSection, { work: [withRun] });
    await fireEvent.click(screen.getByRole('button', { name: "Let it lapse didn't go through" }));
    expect(goto).toHaveBeenCalledWith('/d/dlv_doc?action=lapse&run=run_1');
  });
});

describe('Dismiss and Remind me later in Needs you', () => {
  it('keeps a dismissed failure gone, and does not let the notification about it take its place', async () => {
    setInbox([notification({})]);
    render(NeedsYouSection, { work: [failed] });

    await fireEvent.click(screen.getByRole('button', { name: /More actions for Let it lapse/ }));
    expect(dismissNotice).toHaveBeenCalledWith('work:task:t7', 'info');
    expect(screen.queryByTestId('dashboard-needs-you')).toBeNull();
  });

  it('dismisses a notification row', async () => {
    setInbox([notification({ notification_id: 'n5', title: 'Backup finished', body: '', href: '/library' })]);
    render(NeedsYouSection, {});

    await fireEvent.click(screen.getByRole('button', { name: /More actions for Backup finished/ }));
    await fireEvent.click(within(await screen.findByTestId('row-menu')).getByText('Dismiss'));
    expect(dismissNotice).toHaveBeenCalledWith('notification:n5', 'info');
    expect(screen.queryByTestId('dashboard-notification-n5')).toBeNull();
  });

  it('puts a waiting request off with plain presets, never hides it, and has no Dismiss', async () => {
    render(NeedsYouSection, { work: [waiting] });

    // One choice in the menu runs at once: the presets open.
    await fireEvent.click(screen.getByRole('button', { name: /More actions for Publish the report/ }));
    const presets = await screen.findByTestId('row-menu');
    expect(screen.queryByText('Dismiss')).toBeNull();
    expect(document.body.textContent).not.toMatch(/\buntil\b/i);
    for (const label of ['In an hour', 'This evening', 'Tomorrow morning', 'Next week']) {
      expect(within(presets).getByText(label)).toBeVisible();
    }
    await fireEvent.click(within(presets).getByText('In an hour'));
    const [key, level, until] = vi.mocked(dismissNotice).mock.calls[0];
    expect([key, level]).toEqual([`work:task:t9:${Date.parse('2026-12-16T10:00:00Z')}`, 'info']);
    expect(Date.parse(until as string)).toBeGreaterThan(Date.now());
  });

  it('offers to cancel waiting work that can be cancelled, after a confirmation', async () => {
    act.mockResolvedValue({ ...waiting, state: 'cancelled', actions: ['open'] });
    render(NeedsYouSection, { work: [{ ...waiting, actions: ['answer', 'cancel', 'open'] }] });

    await fireEvent.click(screen.getByRole('button', { name: /More actions for Publish the report/ }));
    const menu = await screen.findByTestId('row-menu');
    expect(within(menu).getByText('Remind me later')).toBeVisible();
    await fireEvent.click(within(menu).getByText('Cancel…'));
    expect(act).not.toHaveBeenCalled();
    await fireEvent.click(await screen.findByRole('button', { name: 'Cancel work' }));
    expect(act).toHaveBeenCalledWith('task:t9', 'cancel', {});
  });
});
