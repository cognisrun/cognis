import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import RichDeliverable from '$lib/components/rich/RichDeliverable.svelte';
import '$lib/components/rich/blocks/DataTableBlock.svelte';
import '$lib/components/rich/blocks/ItemListBlock.svelte';

const list = (id: string) => ({ type: 'data_table', id, title: id, layout: 'items', row_key: 'key', columns: [{ key: 'title', label: 'Title' }],
  rows: [{ key: id, title: `Item of ${id}` }], item: { title_column: 'title' } });
// The list right above the hint row.
const hinted = () => document.querySelector('.item-keys')?.previousElementSibling?.getAttribute('aria-label');

beforeEach(() => {
  localStorage.clear();
  // jsdom lays nothing out: every list counts as shown.
  vi.spyOn(Element.prototype, 'getClientRects').mockReturnValue([{}] as unknown as DOMRectList);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it('moves the keyboard hints to a clicked list only after the click', async () => {
  render(RichDeliverable, { surface: 'embedded', payload: { type: 'dashboard', language: 'en', blocks: [list('First'), list('Second')] } });
  await waitFor(() => expect(hinted()).toBe('First'));
  const second = screen.getByRole('listbox', { name: 'Second' });
  const row = second.querySelector<HTMLElement>('[data-item-key]')!;
  await fireEvent.pointerDown(row);
  await fireEvent.focusIn(row);
  expect(hinted()).toBe('First');
  await fireEvent.pointerUp(row);
  await waitFor(() => expect(hinted()).toBe('Second'));
});
