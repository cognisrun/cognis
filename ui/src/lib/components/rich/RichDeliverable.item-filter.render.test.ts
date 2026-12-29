import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import RichDeliverable from './RichDeliverable.svelte';
import './blocks/DataTableBlock.svelte';
import './blocks/ItemListBlock.svelte';
import './blocks/ItemFilterBlock.svelte';
import './blocks/FilterBlock.svelte';
import { DOCUMENT_ACTION_CLIENT } from './actions';
import { DOCUMENT_DATA_CLIENT, type DocumentDataClient } from './live-data';
import { contributedPaletteItems } from '$lib/palette/contributions';
import { contributedMatches } from '$lib/palette/model';

const list = (id: string, rows: Record<string, unknown>[]) => ({
  type: 'data_table', id, layout: 'items', title: id, row_key: 'key', hide_when_empty: true,
  columns: ['key', 'title', 'area', 'owner', 'labels', 'text'].map((key) => ({ key, label: key })), rows, item: { title_column: 'title' },
});
const payload = () => ({
  type: 'dashboard', language: 'en', blocks: [
    { type: 'item_filter', id: 'bar', search_columns: ['title', 'text', 'labels'], facets: [
      { column: 'area', label: 'Area' }, { column: 'labels', label: 'Labels' },
      { column: 'owner', label: 'Owner', values: [{ value: 'me', label: 'You' }] },
    ] },
    { type: 'section', id: 'inner', blocks: [list('First', [
      { key: 'a', title: 'Žluťoučký import', area: 'Code', owner: 'me', labels: '["bug","p1"]', text: 'api#100 alice' },
      { key: 'b', title: 'Pay the invoice', area: 'Office', owner: 'me', labels: '[]', text: 'mail' },
    ])] },
    list('Second', [{ key: 'c', title: 'Review the change', area: 'Code', owner: 'me', labels: '["bug"]', text: 'web#7 bob' }]),
  ],
});
const openPanel = async () => {
  await fireEvent.click(await screen.findByRole('button', { name: /^Filter/ }));
  return screen.findByRole('dialog', { name: 'Filters' });
};
const titles = () => [...document.querySelectorAll('[data-item-key]')].map((row) => row.getAttribute('data-item-key'));
const show = () => render(RichDeliverable, { surface: 'embedded', instanceId: 'dlv_filter', payload: payload() });

beforeEach(() => localStorage.clear());
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it('searches every list of the page at once, without accents, and empties lists without a match', async () => {
  show();
  const search = await screen.findByRole('searchbox', { name: 'Search' });
  await waitFor(() => expect(titles()).toEqual(['a', 'b', 'c']));
  await fireEvent.input(search, { target: { value: 'zlutoucky ALICE' } });
  await waitFor(() => expect(titles()).toEqual(['a']));
  expect(screen.getByText('1 of 3').getAttribute('role')).toBe('status');
  expect(screen.queryByRole('heading', { name: 'Second' })).toBeNull();
  await fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
  await waitFor(() => expect(titles()).toEqual(['a', 'b', 'c']));
});

it('offers only facets with more than one value and remembers the choice on this device', async () => {
  const first = show();
  await waitFor(() => expect(titles()).toHaveLength(3));
  await openPanel();
  const area = await waitFor(() => { const menu = document.querySelector('summary[aria-label^="Area:"]'); expect(menu).toBeTruthy(); return menu!; });
  // Everyone's owner is the reader: nothing to choose.
  expect(document.querySelector('summary[aria-label^="Owner:"]')).toBeNull();
  expect(document.querySelector('summary[aria-label^="Labels:"]')).toBeTruthy();
  const details = area.closest('details')!;
  details.open = true;
  await fireEvent(details, new Event('toggle'));
  await fireEvent.click(await screen.findByRole('menuitemcheckbox', { name: /Office/ }));
  await waitFor(() => expect(titles()).toEqual(['b']));
  first.unmount();
  show();
  await waitFor(() => expect(titles()).toEqual(['b']));
});

it('puts the rows of an open list in Spotlight, only for a search', async () => {
  // jsdom lays nothing out: every element counts as drawn.
  vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockReturnValue(document.body);
  show();
  await waitFor(() => expect(titles()).toHaveLength(3));
  expect(contributedMatches(get(contributedPaletteItems), '')).toEqual([]);
  await waitFor(() => expect(contributedMatches(get(contributedPaletteItems), 'invoice').map((item) => item.title)).toEqual(['Pay the invoice']));
});

it('shows matches past a list limit', async () => {
  const value = payload();
  const second = value.blocks[2] as ReturnType<typeof list>;
  second.rows = Array.from({ length: 4 }, (_, n) => ({ key: `s${n}`, title: n === 3 ? 'Last one' : `Row ${n}`, area: 'Code', owner: 'me', labels: '[]', text: '' }));
  (second.item as Record<string, unknown>).limit = 2;
  render(RichDeliverable, { surface: 'embedded', instanceId: 'dlv_filter', payload: value });
  await waitFor(() => expect(titles()).toEqual(['a', 'b', 's0', 's1']));
  await fireEvent.input(screen.getByRole('searchbox', { name: 'Search' }), { target: { value: 'last' } });
  await waitFor(() => expect(titles()).toEqual(['s3']));
});

it('focuses the search with / only when one search is in view', async () => {
  vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockReturnValue(document.body);
  show();
  const search = await screen.findByRole('searchbox', { name: 'Search' });
  await fireEvent.keyDown(document.body, { key: '/' });
  await waitFor(() => expect(document.activeElement).toBe(search));
  search.blur();
  render(RichDeliverable, { surface: 'embedded', instanceId: 'dlv_other', payload: payload() });
  await waitFor(() => expect(screen.getAllByRole('searchbox', { name: 'Search' })).toHaveLength(2));
  await fireEvent.keyDown(document.body, { key: '/' });
  expect(document.activeElement).toBe(document.body);
});

it('offers rows in Spotlight only from the window in front', async () => {
  vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockReturnValue(document.body);
  const pane = document.body.appendChild(document.createElement('div'));
  pane.className = 'workspace-window';
  pane.dataset.focused = 'true';
  render(RichDeliverable, { target: pane, props: { surface: 'embedded', instanceId: 'dlv_filter', payload: payload() } });
  const found = () => contributedMatches(get(contributedPaletteItems), 'invoice').length;
  await waitFor(() => expect(found()).toBe(1));
  pane.dataset.focused = 'false';
  expect(found()).toBe(0);
  pane.remove();
});

it('leaves out board columns without a match only while something filters', async () => {
  render(RichDeliverable, { surface: 'embedded', instanceId: 'dlv_board', payload: { type: 'dashboard', language: 'en', blocks: [
    { type: 'item_filter', id: 'bar', search_columns: ['title'] },
    { ...list('Work', [
      { key: 'a', title: 'Fix the import', stage: 'ready' }, { key: 'b', title: 'Pay the invoice', stage: 'done' },
    ]), columns: ['key', 'title', 'stage'].map((key) => ({ key, label: key })), item: { title_column: 'title', group: { column: 'stage', layout: 'columns' } } },
  ] } });
  const columns = () => [...document.querySelectorAll('[data-item-group]')].map((column) => column.getAttribute('data-item-group'));
  await waitFor(() => expect(columns()).toEqual(['ready', 'done']));
  await fireEvent.input(screen.getByRole('searchbox', { name: 'Search' }), { target: { value: 'invoice' } });
  await waitFor(() => expect(columns()).toEqual(['done']));
  await fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
  await waitFor(() => expect(columns()).toEqual(['ready', 'done']));
});

it('shows the values with the most rows as one-tap filters, and other active facets as chips to remove', async () => {
  const value = payload();
  Object.assign(value.blocks[0], { quick_column: 'area' });
  render(RichDeliverable, { surface: 'embedded', instanceId: 'dlv_filter', payload: value });
  const code = await screen.findByRole('button', { name: 'Code 2' });
  const bar = screen.getByRole('group', { name: 'Filters' });
  expect(within(bar).getAllByRole('button').map((button) => button.textContent?.trim())).toEqual(['Code 2', 'Office 1', 'Filter']);
  await fireEvent.click(code);
  await waitFor(() => expect(titles()).toEqual(['a', 'c']));
  expect(code.getAttribute('aria-pressed')).toBe('true');
  expect(within(bar).queryByRole('button', { name: /^Remove filter/ })).toBeNull();
  const panel = await openPanel();
  const labels = panel.querySelector('summary[aria-label^="Labels:"]')!.closest('details')!;
  labels.open = true;
  await fireEvent(labels, new Event('toggle'));
  await fireEvent.click(await screen.findByRole('menuitemcheckbox', { name: /p1/ }));
  await waitFor(() => expect(titles()).toEqual(['a']));
  expect(within(bar).getByText('1 of 3')).toBeTruthy();
  await fireEvent.click(within(bar).getByRole('button', { name: 'Remove filter p1' }));
  await waitFor(() => expect(titles()).toEqual(['a', 'c']));
  await fireEvent.click(code);
  await waitFor(() => expect(titles()).toEqual(['a', 'b', 'c']));
  expect(within(bar).queryByRole('status')).toBeNull();
});

it('keeps one row on a phone: the search opens over it and Filter counts the active facets', async () => {
  const width = window.innerWidth;
  const resize = (value: number) => { Object.defineProperty(window, 'innerWidth', { configurable: true, value }); window.dispatchEvent(new Event('resize')); };
  localStorage.setItem('cognis-item-filter:dlv_filter::bar', JSON.stringify({ area: ['Office'] }));
  show();
  resize(390);
  try {
    expect(await screen.findByRole('button', { name: 'Filter, 1 active filters' })).toBeTruthy();
    expect(titles()).toEqual(['b']);
    await fireEvent.click(screen.getByRole('button', { name: 'Remove filter Office' }));
    await fireEvent.click(screen.getByRole('button', { name: 'Search' }));
    const search = await screen.findByRole('searchbox', { name: 'Search' });
    expect(screen.queryByRole('button', { name: 'Filter' })).toBeNull();
    await fireEvent.input(search, { target: { value: 'invoice' } });
    await waitFor(() => expect(titles()).toEqual(['b']));
    await fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    await fireEvent.click(await screen.findByRole('button', { name: 'Remove filter “invoice”' }));
    await waitFor(() => expect(titles()).toEqual(['a', 'b', 'c']));
  } finally { resize(width); }
});

it("leaves out empty board columns while the page's own choice narrows it, in the same filter bar", async () => {
  const rows = (view: string) => [
    { key: 'a', title: 'Fix the import', stage: 'ready' }, { key: 'b', title: 'Pay the invoice', stage: 'done' },
  ].filter((row) => view === 'mine' || (view === 'moved' && row.key === 'b'));
  const id = `dlv_${'a'.repeat(32)}`;
  const board = { type: 'data_table', id: 'work', layout: 'items', title: 'Work', row_key: 'key',
    columns: ['key', 'title', 'stage'].map((key) => ({ key, label: key })), rows: { query: 'SELECT 1' },
    item: { title_column: 'title', group: { column: 'stage', layout: 'columns', move: { run: 'move', targets: ['ready', 'review', 'done'].map((value) => ({ value, label: value })) } } } };
  const client = {
    async evaluate(params: Record<string, unknown>) {
      const view = String(params.view ?? 'mine');
      return { deliverable_id: id, source_vector: {}, params: { view }, options: { view: ['mine', 'moved', 'none'] }, invalid_params: [],
        blocks: { '$.blocks[2]': { status: 'fresh', fields: { rows: rows(view) }, error: null, source_time: null } },
        evaluated_at: '2026-01-01T00:00:00Z', evaluator_version: 'rich-data-1' };
    },
    watch: () => () => {},
  } as unknown as DocumentDataClient;
  render(RichDeliverable, { props: { surface: 'embedded', instanceId: id, payload: {
    type: 'dashboard', language: 'en', data_sources: { state: { artifact: `art_${'b'.repeat(32)}` } },
    params: { view: { type: 'enum', options: ['mine', 'moved', 'none'], default: 'mine' } },
    blocks: [{ type: 'segmented', param: 'view', title: 'Show' }, { type: 'item_filter', id: 'bar', search_columns: ['title'] }, board],
  } }, context: new Map([[DOCUMENT_DATA_CLIENT, client]]) });
  const columns = () => [...document.querySelectorAll('[data-item-group]')].map((column) => column.getAttribute('data-item-group'));
  await waitFor(() => expect(columns()).toEqual(['ready', 'review', 'done']));
  const bar = await openPanel();
  await fireEvent.click(await within(bar).findByRole('button', { name: 'moved' }));
  await waitFor(() => expect(columns()).toEqual(['done']));
  // An empty board keeps its columns.
  await fireEvent.click(within(bar).getByRole('button', { name: 'none' }));
  await waitFor(() => expect(columns()).toEqual(['ready', 'review', 'done']));
});

it("ends the filter bar with the page's own button standing right before it", async () => {
  render(RichDeliverable, { surface: 'embedded', payload: { type: 'dashboard', language: 'en', blocks: [
    { type: 'actions', items: [{ run: 'add', label: 'Add work', icon: 'plus' }] },
    { type: 'item_filter', id: 'bar', search_columns: ['title'] }, list('Work', [{ key: 'a', title: 'Fix the import' }]),
  ] } });
  const bar = await screen.findByRole('group', { name: 'Filters' });
  await waitFor(() => expect(within(bar).getByText('Add work')).toBeTruthy());
});

it('goes on into the next list with j and back with k', async () => {
  vi.spyOn(Element.prototype, 'getClientRects').mockReturnValue([{}] as unknown as DOMRectList);
  Element.prototype.scrollIntoView ??= () => {};
  render(RichDeliverable, { surface: 'embedded', payload: { type: 'dashboard', language: 'en', blocks: [
    list('First', [{ key: 'a', title: 'One' }]), list('Second', [{ key: 'b', title: 'Two' }, { key: 'c', title: 'Three' }]),
  ] } });
  const row = (key: string) => document.querySelector<HTMLElement>(`[data-item-key="${key}"]`)!;
  await waitFor(() => expect(row('b')).toBeTruthy());
  row('a').focus();
  await fireEvent.keyDown(row('a'), { key: 'j' });
  expect(document.activeElement).toBe(row('b'));
  await fireEvent.keyDown(row('b'), { key: 'k' });
  expect(document.activeElement).toBe(row('a'));
  vi.restoreAllMocks();
});

const id = `dlv_${'a'.repeat(32)}`;
const evaluated = (params: Record<string, unknown>, blocks: Record<string, unknown>) => ({
  deliverable_id: id, source_vector: {}, params, options: {}, invalid_params: [],
  blocks: Object.fromEntries(Object.entries(blocks).map(([path, fields]) => [path, { status: 'fresh', fields, error: null, source_time: null }])),
  evaluated_at: '2026-01-01T00:00:00Z', evaluator_version: 'rich-data-1',
});
const input = { type: 'text', label: 'Text' };

it('puts saved filters first, turns one on and off, and saves the current one under a name', async () => {
  await import('./ActionRunsPanel.svelte');
  const run = vi.fn(async (..._call: unknown[]) => ({ run_id: 'run', status: 'running' }));
  const base = payload();
  const lists = base.blocks[1] as { blocks: ReturnType<typeof list>[] };
  const bar = { ...base.blocks[0], quick_column: 'area', saved: { query: 'SELECT 1' },
    save: { run: 'keep', inputs: { id: 'id', name: 'name', filter: 'filter', page: 'page' } }, remove: { run: 'forget', inputs: { id: 'id' } } };
  render(RichDeliverable, { props: { surface: 'standalone', instanceId: id, audioEnabled: false, payload: {
    type: 'dashboard', language: 'en', title: 'Work', data_sources: { state: { artifact: `art_${'b'.repeat(32)}` } },
    actions: { keep: { label: 'Keep', workflow: 'wf', inputs: { id: input, name: input, filter: input, page: input } }, forget: { label: 'Forget', workflow: 'wf', inputs: { id: input } } },
    blocks: [bar, lists.blocks[0]],
  } }, context: new Map<symbol, unknown>([
    [DOCUMENT_DATA_CLIENT, { evaluate: async () => evaluated({}, { '$.blocks[0]': { saved: [{ id: 'f1', name: 'Bugs', filter: '{"facets":{"labels":["bug"]},"search":"","params":{}}' }] } }), watch: () => () => {} }],
    [DOCUMENT_ACTION_CLIENT, { list: async () => ({ items: [], can_act: true, can_inspect: true, work_origin: null }), run }],
  ]) });
  const bugs = await screen.findByRole('button', { name: 'Bugs' });
  const row = screen.getByRole('group', { name: 'Filters' });
  expect(within(row).getAllByRole('button')[0]).toBe(bugs);
  await fireEvent.click(bugs);
  await waitFor(() => expect(titles()).toEqual(['a']));
  expect(bugs.getAttribute('aria-pressed')).toBe('true');
  // The saved filter stands for its facets: no second chip says the same.
  expect(within(row).queryByRole('button', { name: /^Remove filter/ })).toBeNull();
  expect(within(row).getByRole('button', { name: 'More for Bugs' })).toBeTruthy();
  await fireEvent.click(bugs);
  await waitFor(() => expect(titles()).toEqual(['a', 'b']));
  await fireEvent.click(screen.getByRole('button', { name: 'Office 1' }));
  const panel = await openPanel();
  await fireEvent.click(within(panel).getByRole('button', { name: 'Save as quick filter' }));
  await fireEvent.input(await screen.findByRole('textbox', { name: 'Filter name' }), { target: { value: 'At the office' } });
  await fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(run).toHaveBeenCalledTimes(1));
  expect(JSON.stringify(run.mock.calls[0])).toContain('"name":"At the office"');
  expect(JSON.stringify(run.mock.calls[0])).toContain('Office');
  expect(await screen.findByRole('button', { name: 'At the office' })).toBeTruthy();
});
