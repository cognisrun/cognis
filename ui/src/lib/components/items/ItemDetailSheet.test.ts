import { fireEvent, render, screen } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';

import { itemCopy } from '$lib/items/copy';
import type { ItemView } from '$lib/items/types';
import ItemDetailSheet from './ItemDetailSheet.svelte';

const copy = itemCopy('cs');
const item = (slots: ItemView['slots']): ItemView => ({ key: 't1', title: 'Poslat rozpočet Janě', kind: null, note: '', badge: '', priority: null, due: null, source: null, work: [], muted: false, options: [], slots, verbs: [], externalKey: null, holder: null, group: '', lane: '', rank: null, movable: false });
const shown = () => [...document.querySelectorAll<HTMLElement>('[data-item-slot]')].map((button) => button.dataset.itemSlot);

describe('ItemDetailSheet actions', () => {
  it('shows one primary and at most three secondary actions, and keeps the rest behind ⋯', async () => {
    const onpick = vi.fn();
    render(ItemDetailSheet, { open: true, item: item(['done', 'snooze', 'edit', 'delegate', 'ask', 'drop']), copy, onpick, onsavenote: vi.fn(), onclose: vi.fn() });
    expect(shown()).toEqual(['done', 'snooze', 'delegate', 'ask']);
    expect(document.querySelectorAll('.button-filled')).toHaveLength(1);
    await fireEvent.click(screen.getByRole('button', { name: copy.more }));
    await fireEvent.click(await screen.findByRole('menuitem', { name: copy.drop }));
    expect(onpick).toHaveBeenCalledWith('drop', expect.any(HTMLElement));
  });

  it('has no ⋯ when every action is shown, and the destructive one is never in the row', () => {
    render(ItemDetailSheet, { open: true, item: item(['done', 'snooze']), copy, onpick: vi.fn(), onsavenote: vi.fn(), onclose: vi.fn() });
    expect(shown()).toEqual(['done', 'snooze']);
    expect(screen.queryByRole('button', { name: copy.more })).toBeNull();
  });

  it('puts the destructive action behind ⋯ even when the row has room', async () => {
    render(ItemDetailSheet, { open: true, item: item(['done', 'drop']), copy, onpick: vi.fn(), onsavenote: vi.fn(), onclose: vi.fn() });
    expect(shown()).toEqual(['done']);
    await fireEvent.click(screen.getByRole('button', { name: copy.more }));
    expect(await screen.findByRole('menuitem', { name: copy.drop })).toBeTruthy();
  });
});
