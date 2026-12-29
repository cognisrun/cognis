import { cleanup, fireEvent, render, screen, within } from '@testing-library/svelte';
import { readable } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { itemCopy } from '$lib/items/copy';
import type { ItemWork, WorkVerb } from '$lib/items/types';
import type { WorkItem } from '$lib/types/api';
import StartWorkSheet from './StartWorkSheet.svelte';
import WorkItemCard from './WorkItemCard.svelte';

const { startRowWork } = vi.hoisted(() => ({ startRowWork: vi.fn() }));

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$lib/stores/workItems', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/stores/workItems')>()),
  startRowWork,
  workAgents: readable(new Map()),
}));

const fix: WorkVerb = { id: 'fix', label: 'Fix', mode: 'task', workflow: 'wf_fix' };
const work: ItemWork = {
  verbs: [fix],
  agents: [{ id: 'worker', max_parallel: 2 }],
  pipelines: [
    {
      id: 'fix_and_ship', label: 'Fix and ship', workflow: 'wf_pipeline', authorize_default: ['investigate'],
      stages: [
        { id: 'investigate', label: 'Investigate', kind: 'agent' },
        { id: 'reply', label: 'Reply to the reporter', kind: 'communication' },
        { id: 'publish', label: 'Publish', kind: 'action', authorizable: false },
      ],
    },
    { id: 'triage', label: 'Triage only', workflow: 'wf_triage', stages: [{ id: 'look', label: 'Look', kind: 'agent' }],
      when: { column: 'state', equals: 'new' } },
  ],
  context: { system_column: 'system' },
};

function open(verbs: WorkVerb[] = [fix]) {
  const anchor = document.createElement('button');
  document.body.append(anchor);
  return render(StartWorkSheet, { props: {
    anchor, rowAnchor: () => anchor, documentId: 'dlv_board', origin: { type: 'document', id: 'dlv_board' } as never,
    blockId: 'issues', rowKey: 'ISS-1', params: {}, row: { title: 'Login fails', system: 'tracker', state: 'open' },
    titleColumn: 'title', columnLabel: (key: string) => key, verbs, work, copy: itemCopy('en'),
    onclose: vi.fn(),
  } });
}

describe('StartWorkSheet pipelines and authorization', () => {
  beforeEach(() => startRowWork.mockReset().mockResolvedValue({ created: true, work_item: {} }));
  afterEach(cleanup);

  it('offers the pipelines that apply to the row, preselects the first and its default stages', () => {
    open();
    const pipeline = screen.getByRole('combobox', { name: 'Pipeline' });
    // `triage` applies only to new rows; the verb's own workflow stays available.
    expect([...(pipeline as HTMLSelectElement).options].map((option) => option.textContent)).toEqual(['Fix and ship', 'Standard']);
    const stages = within(screen.getByTestId('start-work-stages'));
    expect(stages.getByRole('switch', { name: 'Investigate' })).toBeChecked();
    expect(stages.getByRole('switch', { name: 'Reply to the reporter' })).not.toBeChecked();
    const never = stages.getByRole('switch', { name: /Publish/ });
    expect(never).toBeDisabled();
    expect(never).not.toBeChecked();
  });

  it('sends the pipeline and exactly the switched-on stages', async () => {
    open();
    await fireEvent.click(screen.getByRole('switch', { name: 'Reply to the reporter' }));
    await fireEvent.click(screen.getByRole('switch', { name: 'Investigate' }));
    await fireEvent.click(screen.getByTestId('start-work-submit'));
    expect(startRowWork.mock.calls[0][2]).toMatchObject({ verb: 'fix', pipeline: 'fix_and_ship', authorize: ['reply'] });
  });

  it('runs the verb on its own without a pipeline or authorization', async () => {
    open();
    await fireEvent.change(screen.getByRole('combobox', { name: 'Pipeline' }), { target: { value: '' } });
    expect(screen.queryByTestId('start-work-stages')).toBeNull();
    await fireEvent.click(screen.getByTestId('start-work-submit'));
    const request = startRowWork.mock.calls[0][2];
    expect(request).not.toHaveProperty('pipeline');
    expect(request).not.toHaveProperty('authorize');
  });

  it('offers no pipeline to a conversation verb', () => {
    open([{ id: 'discuss', label: 'Discuss', mode: 'conversation' }]);
    expect(screen.queryByTestId('start-work-pipeline')).toBeNull();
    expect(screen.queryByTestId('start-work-stages')).toBeNull();
  });
});

describe('WorkItemCard cost', () => {
  afterEach(cleanup);
  const item: WorkItem = {
    id: 'task:t-1', kind: 'task', title: 'Fix login', agent_id: null, project_id: null, origin: null, external: null,
    state: 'running', waiting: null, step: null, last_result: null, failure: null, open_url: '/tasks/t-1',
    started_at: null, updated_at: '2026-12-24T10:00:00Z', actions: [], todos: [],
  };

  it('shows a priced cost as an estimate', () => {
    render(WorkItemCard, { item: { ...item, cost_usd: 0.4249 }, now: Date.now(), language: 'en' });
    expect(screen.getByTestId('work-cost').textContent).toContain('≈ $0.42');
  });

  it('never shows unpriced usage as zero', () => {
    render(WorkItemCard, { item: { ...item, cost_usd: null }, now: Date.now(), language: 'en' });
    expect(screen.queryByTestId('work-cost')).toBeNull();
  });
});
