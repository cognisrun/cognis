import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { WorkItem } from '$lib/types/api';
import WorkItemCard from './WorkItemCard.svelte';

const { actOnWorkItem } = vi.hoisted(() => ({ actOnWorkItem: vi.fn() }));

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$lib/stores/workItems', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/stores/workItems')>()),
  actOnWorkItem,
}));

const DRAFT = 'Thanks for the review.\n\n- fixed\n- tested';
const gateItem = (draft: WorkItem['waiting'] extends infer W ? W extends { draft?: infer D } ? D : never : never): WorkItem => ({
  id: 'task:t-1', kind: 'task', title: 'Reply to review', agent_id: null, project_id: null, origin: null, external: null,
  state: 'waiting_for_you',
  waiting: { kind: 'gate', prompt: 'Post this reply?', options: ['continue', 'cancel'], since: null, draft },
  step: null, last_result: null, failure: null, open_url: '/tasks/t-1',
  started_at: null, updated_at: '2026-12-23T10:00:00Z', actions: ['approve', 'deny', 'open', 'cancel'], todos: [],
});

describe('WorkItemCard gate draft', () => {
  beforeEach(() => actOnWorkItem.mockReset().mockResolvedValue(undefined));
  afterEach(cleanup);

  it('shows the draft with Post, Edit draft and Discard, and posts it unchanged without draft_text', async () => {
    render(WorkItemCard, { item: gateItem({ text: DRAFT, format: 'markdown', editable: true, sha256: 'sha-1' }), now: Date.now() });
    expect(screen.getByTestId('work-draft').textContent).toContain('- fixed');
    expect(screen.getByRole('button', { name: 'Edit draft' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull();

    await fireEvent.click(screen.getByRole('button', { name: 'Post' }));
    expect(actOnWorkItem).toHaveBeenCalledWith(expect.objectContaining({ id: 'task:t-1' }), 'approve', { draft_sha256: 'sha-1' });
  });

  it('posts exactly the edited text', async () => {
    render(WorkItemCard, { item: gateItem({ text: DRAFT, format: 'markdown', editable: true, sha256: 'sha-1' }), now: Date.now() });
    await fireEvent.click(screen.getByRole('button', { name: 'Edit draft' }));
    const edited = 'Díky! 👍\n\n  ručně upraveno  ';
    await fireEvent.input(screen.getByRole('textbox', { name: 'Draft' }), { target: { value: edited } });
    await fireEvent.click(screen.getByRole('button', { name: 'Post' }));
    expect(actOnWorkItem).toHaveBeenCalledWith(expect.anything(), 'approve', { draft_sha256: 'sha-1', draft_text: edited });
  });

  it('opening the editor without changing the text still posts without draft_text', async () => {
    render(WorkItemCard, { item: gateItem({ text: DRAFT, format: 'markdown', editable: true, sha256: 'sha-1' }), now: Date.now() });
    await fireEvent.click(screen.getByRole('button', { name: 'Edit draft' }));
    await fireEvent.click(screen.getByRole('button', { name: 'Post' }));
    expect(actOnWorkItem).toHaveBeenCalledWith(expect.anything(), 'approve', { draft_sha256: 'sha-1' });
  });

  it('discards through deny and offers no editor when the gate does not allow edits', async () => {
    render(WorkItemCard, { item: gateItem({ text: DRAFT, format: 'plain', editable: false, sha256: 'sha-1' }), now: Date.now() });
    expect(screen.queryByRole('button', { name: 'Edit draft' })).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    expect(actOnWorkItem).toHaveBeenCalledWith(expect.anything(), 'deny', { draft_sha256: 'sha-1' });
  });

  it('drops an edit made on an older draft when the gate shows a new one', async () => {
    const view = render(WorkItemCard, { item: gateItem({ text: 'First draft', format: 'markdown', editable: true, sha256: 'sha-1' }), now: Date.now() });
    await fireEvent.click(screen.getByRole('button', { name: 'Edit draft' }));
    await fireEvent.input(screen.getByRole('textbox', { name: 'Draft' }), { target: { value: 'Edited first' } });
    await view.rerender({ item: gateItem({ text: 'Second draft', format: 'markdown', editable: true, sha256: 'sha-2' }), now: Date.now() });
    expect(screen.queryByRole('textbox', { name: 'Draft' })).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: 'Post' }));
    expect(actOnWorkItem).toHaveBeenCalledWith(expect.anything(), 'approve', { draft_sha256: 'sha-2' });
  });
});
