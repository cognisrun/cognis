import { cleanup, render, screen, within } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { WorkItem, WorkItemStage } from '$lib/types/api';
import WorkItemCard from './WorkItemCard.svelte';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

const stage = (id: string, label: string, kind: WorkItemStage['kind'], state: WorkItemStage['state']): WorkItemStage => ({
  id, label, kind, state, owner: { kind: kind === 'watch' ? 'other' : 'agent', id: null },
  started_at: null, finished_at: null, evidence: [],
});

const watching: WorkItem = {
  id: 'task:t-2', kind: 'task', title: 'Fix the login bug', agent_id: null, project_id: null, origin: null, external: null,
  state: 'paused',
  waiting: { kind: 'watch', prompt: 'PR approved and CI green', options: [], since: null, key: 'await_review', generation: 1, deadline: null },
  step: { name: 'await_review', index: 3, count: 4 }, last_result: null, failure: null, open_url: '/tasks/t-2',
  started_at: null, updated_at: '2026-12-23T10:00:00Z', actions: ['open', 'cancel'], todos: [],
  stages: [
    stage('implement', 'Implement', 'agent', 'done'),
    stage('open_pr', 'Open PR', 'agent', 'done'),
    stage('await_review', 'Review and CI', 'watch', 'waiting'),
    stage('merge', 'Merge', 'action', 'pending'),
  ],
};

describe('WorkItemCard stages and watches', () => {
  afterEach(cleanup);

  it('lists every stage in order with its state as text', () => {
    render(WorkItemCard, { item: watching, now: Date.now() });
    const strip = screen.getByRole('list', { name: 'Stages' });
    const rows = within(strip).getAllByRole('listitem');
    expect(rows.map((row) => row.textContent?.replace(/\s+/g, ' ').trim())).toEqual([
      '✓ Implement Finished', '✓ Open PR Finished', '‖ Review and CI Waiting', '· Merge Not started',
    ]);
  });

  it('says the work goes on and what it watches, not that it waits for the person', () => {
    render(WorkItemCard, { item: watching, now: Date.now() });
    expect(screen.getByRole('status').textContent).toBe('In progress');
    expect(screen.getByText('PR approved and CI green')).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).toBeNull();
  });

  it('draws no strip for work without stages', () => {
    render(WorkItemCard, { item: { ...watching, stages: [] }, now: Date.now() });
    expect(screen.queryByRole('list', { name: 'Stages' })).toBeNull();
  });
});
