import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { WorkItem } from '$lib/types/api';
import WorkInFlightSection from './WorkInFlightSection.svelte';

const { goto, confirmAction, actOnWorkItem } = vi.hoisted(() => ({
  goto: vi.fn(), confirmAction: vi.fn(), actOnWorkItem: vi.fn(),
}));

vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$lib/stores/confirm', () => ({ confirmAction }));
vi.mock('$lib/stores/workItems', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/stores/workItems')>()),
  actOnWorkItem,
}));

const NOW = '2026-12-20T10:00:00Z';
const item = (id: string, overrides: Partial<WorkItem> = {}): WorkItem => ({
  id, kind: 'task', title: `Title of ${id}`, agent_id: null, project_id: null, origin: null, external: null,
  state: 'running', waiting: null, step: null, last_result: null, failure: null, open_url: `/tasks/${id}`,
  started_at: NOW, updated_at: NOW, actions: ['open', 'cancel'], todos: [], ...overrides,
});

function renderWork(work: WorkItem[]) {
  return render(WorkInFlightSection, { work, board: null, schedules: null });
}

describe('Work in flight rows', () => {
  beforeEach(() => {
    goto.mockReset();
    confirmAction.mockReset();
    actOnWorkItem.mockReset();
    Element.prototype.animate = vi.fn().mockReturnValue({ finished: Promise.resolve(), cancel: vi.fn(), addEventListener: vi.fn() }) as never;
  });

  it('names the kind of every row and gives it no inline Open or Cancel button', () => {
    renderWork([
      item('t-1'),
      item('t-2', { state: 'failed', origin: { type: 'schedule', id: 's-1', anchor: null }, actions: ['retry'] }),
      item('c-1', { kind: 'conversation', open_url: '/chat/c-1' }),
    ]);
    const kinds = screen.getAllByTestId('work-kind').map((node) => node.textContent?.replace(/[\s·]+/g, ' ').trim());
    expect(kinds.sort()).toEqual(['Agent conversation', 'Scheduled', 'Task']);
    expect(screen.queryByRole('button', { name: 'Open' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull();
  });

  it('opens the work when the row is tapped', async () => {
    renderWork([item('t-1')]);
    await fireEvent.click(screen.getByRole('button', { name: 'Title of t-1' }));
    expect(goto).toHaveBeenCalledWith('/tasks/t-1');
  });

  it('puts Cancel behind the more menu and always confirms it', async () => {
    confirmAction.mockResolvedValue(false);
    renderWork([item('t-1')]);
    // Cancel is the only action, so the menu is skipped and the confirmation is the first thing shown.
    await fireEvent.click(screen.getByRole('button', { name: 'More actions for Title of t-1' }));
    expect(confirmAction).toHaveBeenCalledWith(expect.objectContaining({ title: 'Cancel this work?' }));
    expect(actOnWorkItem).not.toHaveBeenCalled();

    confirmAction.mockResolvedValue(true);
    await fireEvent.click(screen.getByRole('button', { name: 'More actions for Title of t-1' }));
    await vi.waitFor(() => expect(actOnWorkItem).toHaveBeenCalledWith(expect.objectContaining({ id: 't-1' }), 'cancel'));
  });

  it('offers Retry only on failed work, and no menu at all when nothing applies', async () => {
    renderWork([
      item('t-fail', { state: 'failed', actions: ['open', 'retry', 'cancel'] }),
      item('t-none', { state: 'paused', actions: ['open'] }),
    ]);
    expect(screen.queryByRole('button', { name: 'More actions for Title of t-none' })).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: 'More actions for Title of t-fail' }));
    const menu = screen.getByTestId('row-menu');
    expect(within(menu).getByRole('button', { name: 'Retry' })).toBeInTheDocument();
    expect(within(menu).getByRole('button', { name: 'Cancel…' })).toBeInTheDocument();
    expect(within(menu).queryByRole('button', { name: 'Open full page' })).toBeNull();
  });

  it('shows the todo progress ring of a managed conversation', () => {
    renderWork([
      item('c-1', { kind: 'conversation', todos: [{ content: 'a', status: 'completed' }, { content: 'b', status: 'pending' }] }),
      item('t-1'),
    ]);
    expect(screen.getAllByRole('button', { name: /todo progress: 50% complete/ })).toHaveLength(1);
  });
});
