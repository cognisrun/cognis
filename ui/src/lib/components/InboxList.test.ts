import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { registerDashboardLauncher } from '$lib/dashboard/launcher';
import { inbox } from '$lib/stores/inbox';
import type { InboxItem } from '$lib/types/api';
import InboxList from './InboxList.svelte';

const goto = vi.hoisted(() => vi.fn());
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$lib/document-links', () => ({ documentRevisionRef: async (id: string) => id }));

vi.mock('$lib/api/client', () => ({ api: {}, asApiError: (error: unknown) => error }));
const request = vi.hoisted(() => vi.fn());
vi.mock('$lib/feedback/transport', () => ({ request }));

const open = vi.fn(async () => undefined);
let unregister = () => {};
beforeEach(() => { goto.mockReset(); request.mockReset().mockRejectedValue(new Error('Not found')); open.mockClear(); unregister = registerDashboardLauncher({ projectId: null, open }); });
afterEach(() => unregister());

const show = (href: string) => {
  inbox.set({
    items: [{ notification_id: 'n1', kind: 'task.failed', title: 'Log a photo', body: 'Garden', href, created_at: '2026-12-16T11:00:00Z', read_at: '2026-12-16T11:01:00Z' } as InboxItem],
    unreadCount: 0, loading: false, error: null, cursor: null, unreadOnly: false, initialized: true,
  });
  render(InboxList);
  return fireEvent.click(screen.getByRole('button', { name: /^Log a photo/ }));
};

it.each(['/d/dlv_doc?action=log', '/apps/pcfg_1?action=log'])('opens the failed button of %s as a page, not in a window', async (href) => {
  await show(href);
  await waitFor(() => expect(goto).toHaveBeenCalledWith(href));
  expect(open).not.toHaveBeenCalled();
});

it('offers Try again and the agent on an entry from before links named their run', async () => {
  const run = (id: string, created_at: string, extra = {}) => ({
    run_id: id, deliverable_id: 'dlv_entry', action: 'log', status: 'failed', error: null, error_source: null,
    inputs: {}, can_retry: true, retried_by: null, created_at, ...extra,
  });
  const runs = [
    run('run_later', '2026-12-16T11:05:00Z'),
    run('run_refused', '2026-12-16T10:59:30Z', { error_source: 'document' }),
    run('run_told', '2026-12-16T10:59:00Z', { completed_at: '2026-12-16T11:00:01Z' }),
    run('run_older', '2026-12-15T09:00:00Z'),
    // Pressed before that notification came, but it failed only later and has its own.
    run('run_overlapping', '2026-12-16T10:59:50Z', { completed_at: '2026-12-16T11:20:00Z' }),
  ];
  const posted: string[] = [];
  request.mockImplementation(async (path: string, init?: RequestInit) => {
    if (init?.method === 'POST') { posted.push(JSON.parse(init.body as string).retry_of); return run('run_new', '2026-12-16T12:00:00Z', { status: 'completed' }); }
    if (path === '/api/v1/package-configurations/pcfg_1') return { entry: { id: 'dlv_entry' } };
    if (path.endsWith('/fix')) return { state: 'none', can_send: true, agent_name: 'Atlas', conversation_id: null };
    return path.includes('?') ? { items: runs } : runs.find((item) => path.endsWith(`/${item.run_id}`));
  });
  inbox.set({
    items: [{ notification_id: 'n1', kind: 'task.failed', title: "Log didn't go through", body: 'Garden', href: '/apps/pcfg_1?action=log', created_at: '2026-12-16T11:00:00Z', read_at: null } as InboxItem],
    unreadCount: 1, loading: false, error: null, cursor: null, unreadOnly: false, initialized: true,
  });
  render(InboxList);
  expect(await screen.findByRole('button', { name: 'Ask Atlas to fix it' })).toBeEnabled();
  await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
  expect(await screen.findByText('Done')).toBeVisible();
  expect(posted).toEqual(['run_told']);
});

it('opens other documents in the workspace', async () => {
  await show('/d/dlv_doc');
  await waitFor(() => expect(open).toHaveBeenCalledWith(expect.objectContaining({ id: 'dlv_doc' })));
  expect(goto).not.toHaveBeenCalled();
});
