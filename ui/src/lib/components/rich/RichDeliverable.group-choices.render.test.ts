import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import RichDeliverable from './RichDeliverable.svelte';
import './blocks/DataTableBlock.svelte';
import './blocks/ItemListBlock.svelte';
import './blocks/FilterBlock.svelte';
import './blocks/ItemFilterBlock.svelte';
import { DOCUMENT_ACTION_CLIENT } from './actions';
import { DOCUMENT_DATA_CLIENT, type DocumentDataClient } from './live-data';
import { contributedPaletteItems } from '$lib/palette/contributions';
import { contributedMatches } from '$lib/palette/model';

// A page of areas: its title is the remembered choice, its groups can be acted on as a whole.
const id = `dlv_${'a'.repeat(32)}`;
const columns = ['key', 'title', 'grp', 'area', 'page', 'verbs'].map((key) => ({ key, label: key }));
const list = (group: Record<string, unknown>) => ({
  type: 'data_table', id: 'list', layout: 'items', row_key: 'key', columns, rows: { query: 'SELECT 1' }, item: { title_column: 'title', group: { column: 'grp', ...group } },
});
const payload = {
  type: 'dashboard', title: 'Work', language: 'en', data_sources: { state: { artifact: `art_${'b'.repeat(32)}` } },
  params: { area: { type: 'enum', options: { query: 'SELECT 1' } } },
  actions: { act: { label: 'Act', workflow: 'wf', inputs: {
    group: { type: 'text', label: 'Group', required: true }, verb: { type: 'text', label: 'Verb', required: true } } } },
  pages: [
    { id: 'today', title: 'Today', blocks: [list({ page_column: 'page', page_param: 'area', page_value_column: 'area' })] },
    { id: 'areas', title: 'Areas', blocks: [{ type: 'select', variant: 'title', param: 'area', title: 'Area' },
      { type: 'item_filter', id: 'bar', search_columns: ['title'] }, list({ choose: { run: 'act', inputs: { group: 'grp' }, choice_input: 'verb', options_column: 'verbs' } })] },
  ],
};
const rows = [
  { key: 'a1', title: 'Disk 1', grp: 'Disk', area: 'ops', page: 'areas', verbs: '[{"value":"ack","label":"Acknowledge"}]' },
  { key: 'a2', title: 'Disk 2', grp: 'Disk', area: 'ops', page: 'areas', verbs: '[{"value":"ack","label":"Acknowledge"}]' },
  { key: 'b1', title: 'Api', grp: 'Api', area: 'ops', page: 'areas', verbs: null },
];
const asked: unknown[] = [];
let current = rows;
let changed: (event: { head_id: string | null; heads: Record<string, string | null> }) => void = () => {};
const data = {
  async evaluate(params: Record<string, unknown>, page?: string) {
    asked.push([page, params.area]);
    return { deliverable_id: id, source_vector: {}, params: { area: params.area ?? 'desk' }, options: { area: ['desk', 'ops'] }, option_labels: { area: ['Desk · 0', 'Operations · 3'] },
      invalid_params: [], blocks: { '$.pages[0].blocks[0]': { status: 'fresh', fields: { rows: current }, error: null, source_time: null }, '$.pages[1].blocks[2]': { status: 'fresh', fields: { rows: current }, error: null, source_time: null } },
      evaluated_at: '2026-01-01T00:00:00Z', evaluator_version: 'rich-data-1' };
  },
  watch: (handler: typeof changed) => { changed = handler; return () => {}; },
} as unknown as DocumentDataClient;
const run = vi.fn(async (..._call: unknown[]) => ({ id: 'run', state: 'running' }));
const actions = { list: async () => ({ items: [], can_act: true, can_inspect: true, work_origin: null }), run };
const show = () => render(RichDeliverable, { props: { surface: 'standalone', instanceId: id, payload, title: 'Work', audioEnabled: false },
  context: new Map<symbol, unknown>([[DOCUMENT_DATA_CLIENT, data], [DOCUMENT_ACTION_CLIENT, actions]]) });

beforeAll(async () => { await import('./ActionRunsPanel.svelte'); });
beforeEach(() => { current = rows; localStorage.clear(); asked.length = 0; run.mockClear(); history.replaceState({}, '', '/work'); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it('opens the group\'s page on the group\'s own value', async () => {
  show();
  await fireEvent.click(await screen.findByRole('button', { name: /Disk.*full|full.*Disk/i }));
  await waitFor(() => expect(asked).toContainEqual(['areas', 'ops']));
  expect((await screen.findByRole('tab', { name: 'Areas' })).getAttribute('aria-selected')).toBe('true');
});

it('acts on a whole group once, only where its row offers it', async () => {
  history.replaceState({}, '', '/work#areas');
  show();
  await screen.findByRole('button', { name: 'Acknowledge: Disk' });
  expect(screen.queryByRole('button', { name: /: Api$/ })).toBeNull();
  // A filter hides one of the two: the button says it still acts on both.
  await fireEvent.input(screen.getByRole('searchbox', { name: 'Search' }), { target: { value: 'disk 1' } });
  expect(await screen.findByRole('button', { name: 'Acknowledge · whole group (2): Disk' })).toBeTruthy();
  await fireEvent.input(screen.getByRole('searchbox', { name: 'Search' }), { target: { value: '' } });
  await fireEvent.click(await screen.findByRole('button', { name: 'Acknowledge: Disk' }));
  await waitFor(() => expect(run).toHaveBeenCalledTimes(1));
  expect(JSON.stringify(run.mock.calls[0])).toContain('"group":"Disk","verb":"ack"');
});

it('offers each value of a page title in Spotlight', async () => {
  vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockReturnValue(document.body);
  show();
  const found = () => contributedMatches(get(contributedPaletteItems), 'operations');
  await waitFor(() => expect(found().map((item) => item.title)).toEqual(['Areas: Operations · 3']));
  found()[0].run?.();
  await waitFor(() => expect(asked).toContainEqual(['areas', 'ops']));
});

const resize = (value: number) => { Object.defineProperty(window, 'innerWidth', { configurable: true, value }); window.dispatchEvent(new Event('resize')); };

it('keeps the actions of a closed group in its menu on a phone', async () => {
  const width = window.innerWidth;
  history.replaceState({}, '', '/work#areas');
  show();
  await screen.findByRole('button', { name: 'Acknowledge: Disk' });
  resize(390);
  try {
    // An open group shows them as buttons, a closed one only in its menu.
    expect(await screen.findByRole('button', { name: 'Acknowledge: Disk' })).toBeTruthy();
    await fireEvent.click(await screen.findByRole('button', { name: 'Collapse Disk' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Acknowledge: Disk' })).toBeNull());
    await fireEvent.click(screen.getByRole('button', { name: 'Actions for Disk' }));
    await fireEvent.click(await screen.findByRole('menuitem', { name: 'Acknowledge' }));
    await waitFor(() => expect(run).toHaveBeenCalledTimes(1));
  } finally { resize(width); }
});

it('offers Back after a link to a page, not after its tab', async () => {
  show();
  await fireEvent.click(await screen.findByRole('button', { name: /Disk.*full|full.*Disk/i }));
  const back = () => screen.queryByRole('button', { name: '‹ Back' });
  await waitFor(() => expect(back()).not.toBeNull());
  await fireEvent.click(screen.getByRole('tab', { name: 'Today' }));
  await waitFor(() => expect(screen.getByRole('tab', { name: 'Today' }).getAttribute('aria-selected')).toBe('true'));
  await fireEvent.click(screen.getByRole('tab', { name: 'Areas' }));
  await waitFor(() => expect(screen.getByRole('tab', { name: 'Areas' }).getAttribute('aria-selected')).toBe('true'));
  expect(back()).toBeNull();
});

it('says that a group action is on its way and that a refused one cannot just be retried', async () => {
  history.replaceState({}, '', '/work#areas');
  let refuse: (error: Error) => void = () => {};
  run.mockImplementationOnce(() => new Promise((_resolve, reject) => { refuse = reject; }));
  show();
  await fireEvent.click(await screen.findByRole('button', { name: 'Acknowledge: Disk' }));
  await screen.findByText(/Sending: Acknowledge/);
  // Nothing to press twice while it is on its way, also after a look at another page.
  await fireEvent.click(screen.getByRole('tab', { name: 'Today' }));
  await fireEvent.click(screen.getByRole('tab', { name: 'Areas' }));
  await screen.findByText(/Sending: Acknowledge/);
  expect(screen.queryByRole('button', { name: 'Acknowledge: Disk' })).toBeNull();
  // The group is the same group when a sweep replaced every row in it meanwhile.
  current = rows.map((row) => ({ ...row, key: `${row.key}-new` }));
  changed({ head_id: id, heads: { state: 'rev_2' } });
  await waitFor(() => expect(document.querySelector('[data-item-key="a1-new"]')).toBeTruthy());
  expect(screen.queryByRole('button', { name: 'Acknowledge: Disk' })).toBeNull();
  refuse(new Error('This group changed.'));
  await screen.findByRole('button', { name: 'Acknowledge: Disk' });
  expect(screen.queryByText(/Sending: Acknowledge/)).toBeNull();
  const { toastStore } = await import('$lib/stores/toasts');
  const shown = get(toastStore)[0];
  expect(`${shown.title} ${shown.message}`).toBe('Failed: Acknowledge, Disk. This group changed.');
  expect(shown.action).toBeNull();
});
