import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { request } from '$lib/feedback/transport';
import { resetWorkItemsForTests } from '$lib/stores/workItems';
import type { WorkItem } from '$lib/types/api';
import RichDeliverable from './RichDeliverable.svelte';

const mocks = vi.hoisted(() => ({ list: vi.fn(), get: vi.fn(), snapshot: vi.fn(), listener: null as null | ((event: unknown) => void) }));
vi.mock('$lib/feedback/transport', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/feedback/transport')>(),
  request: vi.fn(),
}));
vi.mock('$lib/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('$lib/api/client')>();
  return { ...actual, api: { ...actual.api, workItems: { ...actual.api.workItems, list: mocks.list, get: mocks.get } } };
});
vi.mock('$lib/chat-v2/api', () => ({ chatV2Api: { snapshot: mocks.snapshot } }));
vi.mock('$lib/ws/client', async () => ({
  wsState: (await import('svelte/store')).writable({ status: 'connected' }),
  wsClient: { subscribe: (listener: (event: unknown) => void) => { mocks.listener = listener; return () => { mocks.listener = null; }; } },
}));

const id = 'dlv_' + 'a'.repeat(32);
const now = new Date().toISOString();
const item = (key: string, state: WorkItem['state'], agent = 'agent_a', updated = now): WorkItem => ({
  id: `task:${key}`, kind: 'task', title: `Work ${key}`, agent_id: agent, project_id: null,
  origin: { type: 'document', id, anchor: null }, external: null, state, waiting: null, step: null,
  last_result: null, failure: null, open_url: `/tasks/${key}`, started_at: null, updated_at: updated, actions: ['open'],
});
let canAct = true;

beforeAll(async () => {
  // jsdom has no animations; the detail sheet slides in.
  Element.prototype.animate ??= () => ({ cancel() {}, finished: Promise.resolve(), currentTime: 0, onfinish: null }) as unknown as Animation;
  await Promise.all([import('./blocks/WorkBlocks.svelte'), import('./blocks/ItemFilterBlock.svelte'), import('./blocks/DataTableBlock.svelte'), import('./blocks/ItemListBlock.svelte')]);
});
beforeEach(() => {
  canAct = true;
  mocks.get.mockReset().mockRejectedValue(new Error('gone'));
  mocks.snapshot.mockReset().mockRejectedValue(new Error('gone'));
  localStorage.clear();
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.mocked(request).mockImplementation((async () => ({
    items: [], can_act: canAct, can_inspect: canAct,
    work_origin: canAct ? { type: 'document', id, anchor: null } : null,
  })) as never);
  mocks.list.mockResolvedValue({ revision: 1, next_cursor: null, items: [
    item('r1', 'running'), item('r2', 'running', 'agent_b'), item('w1', 'waiting_for_you'),
    item('d1', 'done'), item('d0', 'done', 'agent_a', '2020-01-01T10:00:00Z'), item('f1', 'failed'),
  ] });
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); mocks.list.mockReset(); resetWorkItemsForTests(); });

function show(block: Record<string, unknown> = {}) {
  render(RichDeliverable, { props: { instanceId: id, surface: 'standalone', payload: {
    actions: { noop: { label: 'Noop', chat: 'Do nothing.' } },
    blocks: [{ type: 'work_list', title: 'Agents now', ...block }],
  } } });
}
const group = (name: RegExp) => screen.getByRole('list', { name });

describe('Rich work list', () => {
  it('lists the document work grouped by state, done only for today', async () => {
    show();
    await waitFor(() => expect(screen.getByText('Work r1')).toBeVisible(), { timeout: 20000 });
    expect(mocks.list).toHaveBeenCalledWith(expect.objectContaining({ origin_type: 'document', origin_id: id }));
    const order = [...document.querySelectorAll('[data-work-group]')].map((node) => node.getAttribute('data-work-group'));
    expect(order).toEqual(['waiting', 'running', 'done', 'failed']);
    expect(within(group(/in progress/i)).getAllByRole('listitem')).toHaveLength(2);
    expect(within(group(/finished/i)).getByText('Work d1')).toBeVisible();
    expect(screen.queryByText('Work d0')).toBeNull();
    expect(within(group(/failed/i)).getByText('Work f1')).toBeVisible();
  }, 40000);

  it('follows the work_invalidated push', async () => {
    show();
    await waitFor(() => expect(screen.getByText('Work r1')).toBeVisible(), { timeout: 20000 });
    mocks.list.mockResolvedValue({ revision: 2, next_cursor: null, items: [item('r1', 'failed')] });
    mocks.listener?.({ type: 'work_invalidated', revision: '2' });
    await waitFor(() => expect(within(group(/failed/i)).getByText('Work r1')).toBeVisible());
    expect(screen.queryByText('Work r2')).toBeNull();
  }, 40000);

  it('caps each group and filters by agent', async () => {
    show({ limit: 1, filter: { agent: 'agent_a' } });
    await waitFor(() => expect(screen.getByText('Work r1')).toBeVisible(), { timeout: 20000 });
    expect(screen.queryByText('Work r2')).toBeNull();
    expect(within(group(/in progress/i)).getAllByRole('listitem')).toHaveLength(1);
  }, 40000);

  it('hides when nothing runs and it hides when empty, and appears once work starts', async () => {
    mocks.list.mockResolvedValue({ revision: 1, next_cursor: null, items: [] });
    show({ hide_when_empty: true });
    await waitFor(() => expect(mocks.list).toHaveBeenCalled(), { timeout: 20000 });
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.queryByText('Agents now')).toBeNull();
    expect(screen.queryByText('Nothing is running here')).toBeNull();
    mocks.list.mockResolvedValue({ revision: 2, next_cursor: null, items: [item('r1', 'running')] });
    mocks.listener?.({ type: 'work_invalidated', revision: '2' });
    await waitFor(() => expect(screen.getByText('Work r1')).toBeVisible());
    expect(screen.getByText('Agents now')).toBeVisible();
  }, 40000);

  it('lists only work on items when it asks for it, never a sweep, and follows the page search', async () => {
    const on = (key: string, verb: string, title: string): WorkItem => ({ ...item(key, 'running'),
      origin: { type: 'document', id, anchor: `work:${verb}:${key}` }, external: { system: 'tracker', key, title, url: null } } as WorkItem);
    mocks.list.mockResolvedValue({ revision: 1, next_cursor: null, items: [on('one', 'plan', 'Fix the import'), on('two', 'reply', 'Pay the invoice'),
      item('sweep', 'running'), { ...item('press', 'running'), origin: { type: 'document', id, anchor: 'action:sweep_now' } } as WorkItem] });
    render(RichDeliverable, { props: { instanceId: id, surface: 'standalone', payload: { type: 'dashboard', language: 'en',
      actions: { noop: { label: 'Noop', chat: 'Do nothing.' } }, blocks: [
        { type: 'item_filter', id: 'bar', search_columns: ['title', 'result'] },
        { type: 'work_list', title: 'Working now', filter: { items: true, states: ['running'] }, filter_columns: { title: 'title', key: 'key' } },
        { type: 'data_table', id: 'runs', layout: 'items', title: 'Finished', row_key: 'id', columns: ['id', 'title', 'result'].map((key) => ({ key, label: key })),
          rows: [{ id: 'conv:1', title: 'Rotate the key', result: 'It expires on Friday.' }, { id: 'conv:2', title: 'Old alert', result: 'All is well.' }],
          item: { title_column: 'title', run: { id_column: 'id', result_column: 'result' } } }] } } });
    await waitFor(() => expect(screen.getByText('Work one')).toBeVisible(), { timeout: 20000 });
    expect(screen.getByText('Work two')).toBeVisible();
    expect(screen.queryByText('Work sweep')).toBeNull();
    expect(screen.queryByText('Work press')).toBeNull();
    const search = await screen.findByRole('searchbox');
    await fireEvent.input(search, { target: { value: 'import' } });
    await waitFor(() => expect(screen.queryByText('Work two')).toBeNull());
    expect(screen.getByText('Work one')).toBeVisible();
    // The search reads the results, not only the titles.
    await fireEvent.input(search, { target: { value: 'friday' } });
    await waitFor(() => expect(screen.queryByText('Old alert')).toBeNull());
    await fireEvent.click(screen.getByText('Rotate the key'));
    // The work itself is gone: the recorded result still opens.
    expect(await screen.findByText('The conversation is no longer available.', {}, { timeout: 20000 })).toBeVisible();
    expect(within(screen.getByTestId('work-run-recorded')).getByText('It expires on Friday.')).toBeVisible();
  }, 60000);

  it('opens finished work from anywhere on its row: the whole result, what was asked and its conversation', async () => {
    mocks.list.mockResolvedValue({ revision: 1, next_cursor: null, items: [] });
    const said = '## Outcome\n\nThe disk **fills up** in two days. Raise the volume by Friday.';
    mocks.get.mockResolvedValue({ ...item('x', 'done'), id: 'conv:1', kind: 'conversation', open_url: '/chat/conv_1', last_result: { summary: said, at: now } });
    mocks.snapshot.mockResolvedValue({ timeline: { has_more_before: false, items: [{ kind: 'message', role: 'user',
      content: 'Investigate: Disk\nItem: ops disk:1\n> Request from me: no\nRequest from me@example.org: Is it urgent?' }] } });
    render(RichDeliverable, { props: { instanceId: id, surface: 'standalone', payload: { type: 'dashboard', language: 'en',
      actions: { seen: { label: 'Seen', workflow: 'wf', inputs: { id: { type: 'text', label: 'ID' } } } }, blocks: [
        { type: 'data_table', id: 'runs', layout: 'items', title: 'Finished', row_key: 'id', columns: ['id', 'title', 'result', 'cut', 'link', 'label'].map((key) => ({ key, label: key })),
          rows: [{ id: 'conv:1', title: 'Disk', result: said.slice(0, 48), cut: true, link: 'https://example.org/1', label: 'disk:1' }],
          item: { title_column: 'title', source: { label_column: 'label', url_column: 'link' }, done: { run: 'seen', label: 'Seen', inputs: { id: 'id' } },
            run: { id_column: 'id', result_column: 'result', cut_column: 'cut' } } }] } } });
    const row = await screen.findByRole('option', { name: /Disk/ }, { timeout: 20000 });
    // Nothing on the row reads as "finish this": what marks it as seen says so.
    expect((await within(row).findByRole('button', { name: 'Seen: Disk' }, { timeout: 20000 })).textContent?.trim()).toBe('Seen');
    expect(row.querySelector('.item-check')).toBeNull();
    await fireEvent.click(within(row).getByText('disk:1'));
    const run = within(await screen.findByTestId('item-detail-runs', {}, { timeout: 20000 }));
    expect(await run.findByText(/Raise the volume by Friday/)).toBeVisible();
    await waitFor(() => expect(run.getByText('fills up').tagName).toBe('STRONG'));
    expect(await run.findByTestId('work-thread-question', {}, { timeout: 20000 })).toHaveTextContent('Is it urgent?');
    expect(await run.findByRole('button', { name: 'Open conversation' })).toBeVisible();
    expect(run.getByRole('button', { name: 'Seen' })).toBeVisible();
    expect(run.queryByText(/shortened/)).toBeNull();
  }, 60000);

  it('shows nothing to a reader without the work origin', async () => {
    canAct = false;
    show();
    await waitFor(() => expect(request).toHaveBeenCalled(), { timeout: 20000 });
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(mocks.list).not.toHaveBeenCalled();
    expect(screen.queryByText('Agents now')).toBeNull();
  }, 40000);
});
