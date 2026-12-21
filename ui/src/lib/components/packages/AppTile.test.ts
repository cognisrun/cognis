import { createRawSnippet } from 'svelte';
import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import AppTile from './AppTile.svelte';

const content = createRawSnippet(() => ({ render: () => '<span>Team Journal</span>' }));
const entry = { kind: 'deliverable' as const, id: 'dlv_entry1', title: null };
const props = (overrides: Record<string, unknown> = {}) => ({
  id: 'pcfg_1', title: 'Team Journal', entry, anchorProps: { 'data-testid': 'tile' }, children: content, ...overrides,
});

describe('app tile', () => {
  it('launches the entry document on a plain click', () => {
    render(AppTile, props());
    expect(screen.getByTestId('tile')).toHaveAttribute('href', '/d/dlv_entry1?from=apps');
  });

  it('launches the app page when the app has no entry document', () => {
    render(AppTile, props({ entry: null }));
    expect(screen.getByTestId('tile')).toHaveAttribute('href', '/apps/pcfg_1');
  });

  it('opens the menu with Open and App details on right-click, without the browser menu', async () => {
    render(AppTile, props());
    const notPrevented = await fireEvent.contextMenu(screen.getByTestId('tile'));
    expect(notPrevented).toBe(false);
    const menu = screen.getByRole('menu', { name: 'Team Journal options' });
    expect(within(menu).getByRole('menuitem', { name: 'Open' })).toHaveAttribute('href', '/d/dlv_entry1?from=apps');
    expect(within(menu).getByRole('menuitem', { name: 'App details' })).toHaveAttribute('href', '/apps/pcfg_1');
  });

  it('opens the same menu from the More options button with the keyboard', async () => {
    render(AppTile, props());
    // A summary is the disclosure button; it carries no tabindex, so Tab reaches it.
    const more = screen.getByLabelText('More options for Team Journal');
    expect(more.tagName).toBe('SUMMARY');
    expect(more).not.toHaveAttribute('tabindex');
    more.focus();
    expect(more).toHaveFocus();
    // Enter and Space on a focused summary dispatch this click.
    await fireEvent.click(more);
    const menu = screen.getByRole('menu', { name: 'Team Journal options' });
    expect(within(menu).getAllByRole('menuitem').map((item) => item.textContent?.trim())).toEqual(['Open', 'App details']);
  });

  it('has no separate Open item for an app without an entry document', async () => {
    render(AppTile, props({ entry: null }));
    await fireEvent.contextMenu(screen.getByTestId('tile'));
    const menu = screen.getByRole('menu', { name: 'Team Journal options' });
    expect(within(menu).getAllByRole('menuitem').map((item) => item.textContent?.trim())).toEqual(['App details']);
  });
});
