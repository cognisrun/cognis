import { fireEvent, render, screen } from '@testing-library/svelte';
import { get, writable } from 'svelte/store';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { inbox } from '$lib/stores/inbox';
import type { DashboardIssue, DashboardIssuesResponse, WorkItem } from '$lib/types/api';
import NeedsYouSection from './NeedsYouSection.svelte';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
const act = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/client', () => ({
  api: { workItems: { act }, agents: { listAll: () => Promise.resolve([]) } }, asApiError: (error: unknown) => error,
}));
vi.mock('$lib/stores/auth', () => {
  const store = writable({ user: { email: 'owner@example.com', role: 'user' } });
  return { auth: { subscribe: store.subscribe, getSnapshot: () => get(store) } };
});

const issue = (id: string): DashboardIssue => ({
  id, severity: 'warning', kind: 'executor_degraded', title: `Issue ${id}`, detail: 'Degraded',
  resource: { type: 'executor', id, label: id }, observed_at: null, action_url: '/settings',
});
const issues = (count: number): DashboardIssuesResponse => ({
  generated_at: '2026-12-16T00:00:00Z',
  summary: { total: count, critical: 0, warning: count, info: 0, truncated: false },
  issues: Array.from({ length: count }, (_, index) => issue(`i${index}`)),
});
const question: WorkItem = {
  id: 'task:t1', kind: 'task', title: 'Release notes', agent_id: 'atlas', project_id: null,
  origin: { type: 'chat', id: 'c1', anchor: null }, external: null, state: 'waiting_for_you',
  waiting: { kind: 'question', prompt: 'Which branch should the hotfix target?', options: ['main', 'release'], since: null },
  step: null, last_result: null, failure: null, open_url: '/tasks/t1', started_at: null,
  updated_at: '2026-12-16T10:00:00Z', actions: ['answer', 'cancel', 'open'],
};

beforeEach(() => {
  inbox.set({ items: [], unreadCount: 0, loading: false, error: null, cursor: null, unreadOnly: false, initialized: true });
});

describe('Needs you rows', () => {
  it('shows three rows and the rest behind "+N more"', async () => {
    render(NeedsYouSection, { issues: issues(5) });

    expect(screen.getAllByTestId(/^dashboard-issue-i\d$/)).toHaveLength(3);
    await fireEvent.click(screen.getByRole('button', { name: 'Show 2 more' }));
    expect(screen.getAllByTestId(/^dashboard-issue-i\d$/)).toHaveLength(5);
    await fireEvent.click(screen.getByRole('button', { name: 'Show fewer' }));
    expect(screen.getAllByTestId(/^dashboard-issue-i\d$/)).toHaveLength(3);
  });

  it('puts work waiting for an answer first and answers it inline', async () => {
    act.mockResolvedValue({ ...question, state: 'running', waiting: null, actions: ['cancel', 'open'] });
    render(NeedsYouSection, { issues: issues(1), work: [question] });

    const rows = screen.getByRole('list', { name: 'Needs you' }).children;
    expect(rows[0]).toHaveTextContent('Which branch should the hotfix target?');
    await fireEvent.click(screen.getByRole('button', { name: 'release' }));
    expect(act).toHaveBeenCalledWith('task:t1', 'answer', { option: 'release' });
  });

  it('lists unread notifications once and hides read ones', () => {
    inbox.set({
      items: [
        { notification_id: 'n1', kind: 'sharing', title: 'Agent shared with you', body: 'Owner shared an agent.', href: '/agents/x', created_at: '2026-12-16T08:00:00Z', read_at: null },
        { notification_id: 'n2', kind: 'sharing', title: 'Old news', body: '', href: '/', created_at: '2026-12-15T08:00:00Z', read_at: '2026-12-15T09:00:00Z' },
      ],
      unreadCount: 1, loading: false, error: null, cursor: null, unreadOnly: false, initialized: true,
    });
    render(NeedsYouSection, {});

    expect(screen.getByText('Agent shared with you')).toBeInTheDocument();
    expect(screen.queryByText('Old news')).not.toBeInTheDocument();
  });
});
