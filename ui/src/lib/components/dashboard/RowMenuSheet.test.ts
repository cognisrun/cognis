import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { rowMenuPlan } from '$lib/components/items/row-swipe';
import RowMenuSheet from './RowMenuSheet.svelte';

beforeEach(() => {
  // The sheet animates.
  Element.prototype.animate = vi.fn(() => ({ cancel() {}, finish() {}, onfinish: null, finished: Promise.resolve() })) as unknown as typeof Element.prototype.animate;
});
afterEach(cleanup);

describe('a row menu never offers a single choice', () => {
  it('plans nothing, the one action, or a menu by the number of actions', () => {
    expect([0, 1, 2, 3].map(rowMenuPlan)).toEqual(['none', 'run', 'menu', 'menu']);
  });

  it('runs the only action at once and shows no sheet', async () => {
    const onSelect = vi.fn();
    const onClose = vi.fn();
    render(RowMenuSheet, { open: true, label: 'Conversation actions', subtitle: 'Sync protocol', options: [{ id: 'dock', label: 'Keep in Dock' }], onSelect, onClose });
    await vi.waitFor(() => expect(onSelect).toHaveBeenCalledExactlyOnceWith('dock'));
    expect(onClose).toHaveBeenCalledOnce();
    expect(screen.queryByTestId('row-menu')).not.toBeInTheDocument();
  });

  it('shows two or more actions with what they act on and a Cancel row that runs nothing', async () => {
    const onSelect = vi.fn();
    const onClose = vi.fn();
    render(RowMenuSheet, {
      open: true, label: 'Conversation actions', subtitle: 'Sync protocol',
      options: [{ id: 'dock', label: 'Keep in Dock' }, { id: 'read', label: 'Mark as read' }], onSelect, onClose,
    });
    expect(await screen.findByRole('button', { name: 'Keep in Dock' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Mark as read' })).toBeInTheDocument();
    expect(screen.getByTestId('row-menu-subtitle')).toHaveTextContent('Sync protocol');
    expect(onSelect).not.toHaveBeenCalled();
    await fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(onClose).toHaveBeenCalledOnce();
    expect(onSelect).not.toHaveBeenCalled();
  });
});
