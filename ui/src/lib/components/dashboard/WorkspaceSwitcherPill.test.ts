import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { WorkspaceManager } from '$lib/dashboard/workspace';
import WorkspaceSwitcherPill from './WorkspaceSwitcherPill.svelte';

const safe = { x: 0, y: 0, width: 390, height: 700 };

function managerWithWindows(): WorkspaceManager {
  const manager = new WorkspaceManager('desktop', safe);
  manager.open({ kind: 'task', entityId: 'task-1', title: 'Migrate invoices', status: 'running', canonicalHref: '/tasks/task-1' });
  manager.open({ kind: 'attention', entityId: 'action-1', title: 'Supplier reminders', status: 'pending', canonicalHref: '/tasks/task-2' });
  manager.open({ kind: 'deliverable', entityId: 'dlv-1', title: 'Kitchen plan', canonicalHref: '/d/dlv-1' });
  return manager;
}

describe('WorkspaceSwitcherPill', () => {
  beforeEach(() => {
    // The window list is a Sheet, which animates.
    Element.prototype.animate = vi.fn(() => ({ cancel() {}, finish() {}, onfinish: null, finished: Promise.resolve() })) as unknown as typeof Element.prototype.animate;
  });

  it('counts the open windows and those waiting for the person', () => {
    const manager = managerWithWindows();
    render(WorkspaceSwitcherPill, { windows: get(manager), onOpen: vi.fn(), onClose: vi.fn() });

    expect(screen.getByTestId('workspace-switcher-pill')).toHaveTextContent('3 open · 1 waits for you');
  });

  it('shows nothing while no window is open', () => {
    render(WorkspaceSwitcherPill, { windows: [], onOpen: vi.fn(), onClose: vi.fn() });
    expect(screen.queryByTestId('workspace-switcher-pill')).toBeNull();
  });

  it('lists the windows with their state and opens the one chosen', async () => {
    const manager = managerWithWindows();
    const onOpen = vi.fn();
    render(WorkspaceSwitcherPill, { windows: get(manager), onOpen, onClose: vi.fn() });

    await fireEvent.click(screen.getByTestId('workspace-switcher-pill'));
    const sheet = await screen.findByTestId('workspace-switcher-sheet');
    const request = within(sheet).getByTestId('workspace-switcher-row-attention:action-1');
    expect(request).toHaveTextContent('Supplier reminders');
    expect(request).toHaveTextContent('Waits for you');
    expect(within(sheet).getByTestId('workspace-switcher-row-task:task-1')).toHaveTextContent('Work is active');

    await fireEvent.click(within(request).getByText('Supplier reminders'));
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ key: 'attention:action-1' }));
    await waitFor(() => expect(screen.queryByTestId('workspace-switcher-sheet')).toBeNull());
  });

  it('closes a window with its close button or a swipe to the left', async () => {
    const manager = managerWithWindows();
    const onClose = vi.fn();
    render(WorkspaceSwitcherPill, { windows: get(manager), onOpen: vi.fn(), onClose });
    await fireEvent.click(screen.getByTestId('workspace-switcher-pill'));

    await fireEvent.click(await screen.findByTestId('workspace-switcher-close-task:task-1'));
    expect(onClose).toHaveBeenLastCalledWith(expect.objectContaining({ key: 'task:task-1' }));

    const row = screen.getByTestId('workspace-switcher-row-deliverable:dlv-1').querySelector('.switcher-row')!;
    await fireEvent.pointerDown(row, { pointerId: 2, pointerType: 'touch', clientX: 300 });
    await fireEvent.pointerMove(row, { pointerId: 2, pointerType: 'touch', clientX: 240 });
    await fireEvent.pointerUp(row, { pointerId: 2, pointerType: 'touch', clientX: 240 });
    expect(onClose).toHaveBeenCalledTimes(1);

    await fireEvent.pointerDown(row, { pointerId: 3, pointerType: 'touch', clientX: 300 });
    await fireEvent.pointerMove(row, { pointerId: 3, pointerType: 'touch', clientX: 180 });
    await fireEvent.pointerUp(row, { pointerId: 3, pointerType: 'touch', clientX: 180 });
    expect(onClose).toHaveBeenLastCalledWith(expect.objectContaining({ key: 'deliverable:dlv-1' }));
  });

  it('keeps focus in the sheet when a row is closed from the keyboard', async () => {
    const manager = managerWithWindows();
    let closing: Promise<void> = Promise.resolve();
    const props = { windows: get(manager), onOpen: vi.fn(), onClose: (window: { key: string }) => { closing = manager.close(window.key); } };
    const { rerender } = render(WorkspaceSwitcherPill, props);
    await fireEvent.click(screen.getByTestId('workspace-switcher-pill'));
    const close = await screen.findByTestId('workspace-switcher-close-attention:action-1');
    close.focus();

    await fireEvent.click(close);
    await closing;
    expect(get(manager).map((window) => window.key)).not.toContain('attention:action-1');
    await rerender({ ...props, windows: get(manager) });
    // Focus moves to the row that took the closed one's place, still inside the sheet.
    const sheet = screen.getByTestId('workspace-switcher-sheet');
    const closedAt = props.windows.findIndex((window) => window.key === 'attention:action-1');
    expect(sheet.querySelectorAll('.switcher-row-open')).toHaveLength(2);
    await waitFor(() => expect(document.activeElement).toBe(sheet.querySelectorAll('.switcher-row-open')[Math.min(closedAt, 1)]));
  });

});
