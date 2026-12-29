import { get } from 'svelte/store';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { WorkItem } from '$lib/types/api';
import type { WorkOriginRef } from './workItems';

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  read: vi.fn(),
  start: vi.fn(),
  listener: null as null | ((event: any) => void),
}));
vi.mock('$lib/api/client', () => ({ api: { workItems: { list: mocks.list, get: mocks.read, start: mocks.start } } }));
vi.mock('$lib/ws/client', async () => ({
  wsState: (await import('svelte/store')).writable({ status: 'connected' }),
  wsClient: { subscribe: (listener: (event: any) => void) => {
    mocks.listener = listener; return () => { mocks.listener = null; };
  } },
}));

const DOC: WorkOriginRef = { type: 'document', id: 'doc_a' };
const item = (id: string, state: WorkItem['state'], anchor: string | null, origin: WorkOriginRef = DOC): WorkItem => ({
  id, kind: 'task', title: `Work ${id}`, agent_id: 'agent_a', project_id: null,
  origin: { ...origin, anchor }, external: null, state, waiting: null, step: null,
  last_result: null, failure: null, open_url: `/tasks/${id}`, started_at: null,
  updated_at: '2026-12-18T10:00:00Z', actions: ['open'],
});
const page = (items: WorkItem[], revision: number) => ({ items, next_cursor: null, revision });

let store: typeof import('./workItems');

beforeEach(async () => {
  vi.resetModules();
  mocks.list.mockReset();
  mocks.read.mockReset().mockRejectedValue(new Error('not found'));
  store = await import('./workItems');
});
afterEach(() => store.resetWorkItemsForTests());

it('reads one list per origin and serves every anchor from it', async () => {
  mocks.list.mockImplementation(async ({ origin_id }: { origin_id: string }) =>
    origin_id === 'doc_a'
      ? page([item('task:1', 'running', 'fbt_1'), item('task:2', 'done', 'action:go:7')], 3)
      : page([item('task:9', 'running', null, { type: 'document', id: 'doc_b' })], 3));
  const seen: ReturnType<typeof store.workItemsFor>[] = [
    store.workItemsFor(DOC), store.workItemsFor(DOC), store.workItemsFor({ type: 'document', id: 'doc_b' }),
  ];
  const stops = seen.map((s) => s.subscribe(() => {}));
  await vi.waitFor(() => expect(get(seen[0])).toHaveLength(2));

  expect(mocks.list).toHaveBeenCalledTimes(2);
  expect(store.anchoredItems(get(seen[1]), 'fbt_1').map((i) => i.id)).toEqual(['task:1']);
  expect(store.anchoredItems(get(seen[1]), 'action:go:7').map((i) => i.state)).toEqual(['done']);
  expect(get(seen[2]).map((i) => i.id)).toEqual(['task:9']);
  stops.forEach((stop) => stop());
});

it('refetches only when an invalidation is newer than the list it read', async () => {
  mocks.list.mockResolvedValueOnce(page([item('task:1', 'running', null)], 5));
  const live = store.workItemsFor(DOC);
  const stop = live.subscribe(() => {});
  await vi.waitFor(() => expect(get(live)).toHaveLength(1));

  mocks.listener?.({ type: 'work_invalidated', revision: '5' });
  mocks.listener?.({ type: 'work_invalidated', revision: '4' });
  await Promise.resolve();
  expect(mocks.list).toHaveBeenCalledTimes(1);

  mocks.list.mockResolvedValueOnce(page([item('task:1', 'waiting_for_you', null)], 6));
  mocks.listener?.({ type: 'work_invalidated', revision: '6' });
  await vi.waitFor(() => expect(get(live)[0].state).toBe('waiting_for_you'));
  expect(mocks.list).toHaveBeenCalledTimes(2);
  stop();
});

it('coalesces a burst of invalidations into at most one read plus one trailing read', async () => {
  vi.useFakeTimers();
  try {
    mocks.list.mockResolvedValueOnce(page([item('task:1', 'running', null)], 1));
    const live = store.workItemsFor(DOC);
    const stop = live.subscribe(() => {});
    await vi.advanceTimersByTimeAsync(0);
    expect(mocks.list).toHaveBeenCalledTimes(1);

    // Twenty frames 10 ms apart while each read takes 30 ms; the last read has the newest state.
    let newest = 1;
    mocks.list.mockImplementation(() => new Promise((done) => {
      setTimeout(() => done(page([item('task:1', newest === 21 ? 'done' : 'running', null)], newest)), 30);
    }));
    for (let revision = 2; revision <= 21; revision += 1) {
      newest = revision;
      mocks.listener?.({ type: 'work_invalidated', revision: String(revision) });
      await vi.advanceTimersByTimeAsync(10);
    }
    await vi.advanceTimersByTimeAsync(1_000);

    expect(mocks.list.mock.calls.length - 1).toBeLessThanOrEqual(2);
    expect(get(live).map((i) => i.state)).toEqual(['done']);

    // Nothing newer than what was read: no more reads, later or ever.
    const reads = mocks.list.mock.calls.length;
    mocks.listener?.({ type: 'work_invalidated', revision: '21' });
    await vi.advanceTimersByTimeAsync(2_000);
    expect(mocks.list.mock.calls.length).toBe(reads);
    stop();
  } finally {
    vi.useRealTimers();
  }
});

it('reads once more for frames that arrive while a read is in flight', async () => {
  vi.useFakeTimers();
  try {
    mocks.list.mockResolvedValueOnce(page([item('task:1', 'running', null)], 1));
    const live = store.workItemsFor(DOC);
    const stop = live.subscribe(() => {});
    await vi.advanceTimersByTimeAsync(0);

    let finish!: (value: ReturnType<typeof page>) => void;
    mocks.list.mockReturnValueOnce(new Promise((done) => { finish = done; }));
    mocks.listener?.({ type: 'work_invalidated', revision: '2' });
    await vi.advanceTimersByTimeAsync(1_000);
    expect(mocks.list).toHaveBeenCalledTimes(2);

    mocks.listener?.({ type: 'work_invalidated', revision: '3' });
    mocks.listener?.({ type: 'work_invalidated', revision: '4' });
    await vi.advanceTimersByTimeAsync(1_000);
    expect(mocks.list).toHaveBeenCalledTimes(2);

    mocks.list.mockResolvedValueOnce(page([item('task:1', 'done', null)], 4));
    finish(page([item('task:1', 'waiting_for_you', null)], 2));
    await vi.advanceTimersByTimeAsync(1_000);
    expect(mocks.list).toHaveBeenCalledTimes(3);
    expect(get(live).map((i) => i.state)).toEqual(['done']);
    stop();
  } finally {
    vi.useRealTimers();
  }
});

it('shows started work at once and lets the server state replace it', async () => {
  mocks.list.mockResolvedValueOnce(page([], 1));
  const live = store.workItemsFor(DOC);
  const stop = live.subscribe(() => {});
  await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(1));

  store.insertOptimisticWork({ ...DOC, anchor: 'fbt_1' }, { id: 'task:7', title: 'Plan the trip' });
  const shown = store.anchoredItems(get(live), 'fbt_1');
  expect(shown.map((i) => [i.id, i.state, i.optimistic])).toEqual([['task:7', 'queued', true]]);

  // A list read that does not have the task yet keeps the placeholder…
  mocks.list.mockResolvedValueOnce(page([item('task:3', 'done', null)], 2));
  mocks.listener?.({ type: 'work_invalidated', revision: '2' });
  await vi.waitFor(() => expect(get(live).map((i) => i.id).sort()).toEqual(['task:3', 'task:7']));

  // …and the first read that has it replaces it.
  mocks.list.mockResolvedValueOnce(page([item('task:7', 'running', 'fbt_1'), item('task:3', 'done', null)], 3));
  mocks.listener?.({ type: 'work_invalidated', revision: '3' });
  await vi.waitFor(() => expect(get(live).find((i) => i.id === 'task:7')?.state).toBe('running'));
  expect(get(live).find((i) => i.id === 'task:7')?.optimistic).toBeUndefined();
  stop();
});

it('drops a placeholder the server files under another origin', async () => {
  mocks.list.mockResolvedValueOnce(page([], 1));
  const live = store.workItemsFor(DOC);
  const stop = live.subscribe(() => {});
  await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(1));
  mocks.read.mockResolvedValueOnce(item('task:8', 'running', null, { type: 'chat', id: 'conv_x' }));

  store.insertOptimisticWork({ ...DOC, anchor: 'fbt_1' }, { id: 'task:8', title: 'Elsewhere' });
  expect(get(live)).toHaveLength(1);
  await vi.waitFor(() => expect(get(live)).toHaveLength(0));
  stop();
});

it('reads the dashboard states in one request, for the chosen project', async () => {
  mocks.list.mockResolvedValue(page([
    { ...item('task:1', 'waiting_for_you', null), project_id: 'proj_a' },
    { ...item('task:2', 'running', null), project_id: 'proj_a' },
  ], 4));
  const scope = { states: ['waiting_for_you', 'running'] as WorkItem['state'][], project_id: 'proj_a' };
  const view = store.workScope(scope);
  const stop = view.subscribe(() => {});
  await vi.waitFor(() => expect(get(view).loaded).toBe(true));

  expect(mocks.list).toHaveBeenCalledTimes(1);
  expect(mocks.list.mock.calls[0][0]).toMatchObject({ state: ['waiting_for_you', 'running'], project_id: 'proj_a' });
  expect(get(view).items.map((i) => i.id).sort()).toEqual(['task:1', 'task:2']);

  // Work of another project never enters the list, and an answered item moves with its state.
  store.upsertWorkItem({ ...item('task:3', 'running', null), project_id: 'proj_b' });
  store.upsertWorkItem({ ...item('task:1', 'done', null), project_id: 'proj_a' });
  expect(get(view).items.map((i) => i.id)).toEqual(['task:2']);
  stop();
});

it('shows started work in a state list at once and refreshes it on the next frame', async () => {
  mocks.list.mockResolvedValueOnce(page([], 1));
  const view = store.workScope({ states: ['queued', 'running'] });
  const stop = view.subscribe(() => {});
  await vi.waitFor(() => expect(get(view).loaded).toBe(true));

  store.insertOptimisticWork({ ...DOC, anchor: 'action:go' }, { id: 'task:9', title: 'Plan the trip' });
  expect(get(view).items.map((i) => [i.id, i.optimistic])).toEqual([['task:9', true]]);

  mocks.list.mockResolvedValueOnce(page([item('task:9', 'running', 'action:go')], 2));
  mocks.listener?.({ type: 'work_invalidated', revision: '2' });
  await vi.waitFor(() => expect(get(view).items[0].optimistic).toBeUndefined());
  expect(get(view).items[0].state).toBe('running');
  stop();
});

it('replaces a start placeholder with the server item, and a read that began before keeps it', async () => {
  mocks.list.mockResolvedValueOnce(page([], 1));
  const live = store.workItemsFor(DOC);
  const stop = live.subscribe(() => {});
  await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(1));

  const seen: string[][] = [];
  const watch = live.subscribe((items) => seen.push(items.map((i) => i.id)));
  store.insertOptimisticWork({ ...DOC, anchor: 'work:review:k1' }, { id: 'pending:work:review:k1', title: 'Review' });
  // A read that started before the work existed answers after the reply.
  let finish!: (value: ReturnType<typeof page>) => void;
  mocks.list.mockReturnValueOnce(new Promise((done) => { finish = done; }));
  mocks.listener?.({ type: 'work_invalidated', revision: '2' });
  await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(2));
  store.settleOptimisticWork('pending:work:review:k1', item('conv:1', 'running', 'work:review:k1'));
  finish(page([], 2));
  await new Promise((done) => setTimeout(done, 0));

  expect(get(live).map((i) => [i.id, i.state])).toEqual([['conv:1', 'running']]);
  // Never an empty list between the click and the server's item.
  expect(seen.slice(1).every((ids) => ids.length === 1)).toBe(true);
  // The next read that lists it takes over.
  mocks.list.mockResolvedValueOnce(page([item('conv:1', 'waiting_for_you', 'work:review:k1')], 3));
  mocks.listener?.({ type: 'work_invalidated', revision: '3' });
  await vi.waitFor(() => expect(get(live)[0].state).toBe('waiting_for_you'));
  watch();
  stop();
});

it('a failed start takes its placeholder away', async () => {
  mocks.list.mockResolvedValueOnce(page([], 1));
  const live = store.workItemsFor(DOC);
  const stop = live.subscribe(() => {});
  await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(1));
  store.insertOptimisticWork({ ...DOC, anchor: 'work:review:k1' }, { id: 'pending:work:review:k1', title: 'Review' });
  expect(get(live)).toHaveLength(1);
  store.settleOptimisticWork('pending:work:review:k1', null);
  expect(get(live)).toHaveLength(0);
  stop();
});

it('a start reply older than what a read already showed does not take the card back', async () => {
  mocks.list.mockResolvedValueOnce(page([], 1));
  const live = store.workItemsFor(DOC);
  const stop = live.subscribe(() => {});
  await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(1));
  store.insertOptimisticWork({ ...DOC, anchor: 'work:review:k1' }, { id: 'pending:work:review:k1', title: 'Review' });
  const later = { ...item('conv:1', 'done', 'work:review:k1'), updated_at: '2026-12-23T12:00:05Z' };
  mocks.list.mockResolvedValueOnce(page([later], 2));
  mocks.listener?.({ type: 'work_invalidated', revision: '2' });
  await vi.waitFor(() => expect(get(live).some((i) => i.id === 'conv:1')).toBe(true));
  store.settleOptimisticWork('pending:work:review:k1', { ...item('conv:1', 'queued', 'work:review:k1'), updated_at: '2026-12-23T12:00:00Z' });
  expect(get(live).map((i) => [i.id, i.state])).toEqual([['conv:1', 'done']]);
  stop();
});

it('a read that lists an earlier, finished run under the anchor does not take a new start away', async () => {
  const finished = { ...item('conv:old', 'done', 'work:review:k1'), started_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:05:00Z' };
  mocks.list.mockResolvedValueOnce(page([finished], 1));
  const live = store.workItemsFor(DOC);
  const stop = live.subscribe(() => {});
  await vi.waitFor(() => expect(get(live)).toHaveLength(1));
  store.insertOptimisticWork({ ...DOC, anchor: 'work:review:k1' }, { id: 'pending:work:review:k1', title: 'Review' });

  mocks.list.mockResolvedValueOnce(page([finished], 2));
  mocks.listener?.({ type: 'work_invalidated', revision: '2' });
  await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(2));
  await new Promise((done) => setTimeout(done, 0));
  expect(get(live).map((i) => [i.id, !!i.optimistic])).toEqual([['pending:work:review:k1', true], ['conv:old', false]]);
  stop();
});

it('a first read that lists a finished run does not take a start away that began before the list was ever read', async () => {
  const finished = { ...item('conv:old', 'done', 'work:review:k1'), started_at: new Date(Date.now() - 10_000).toISOString(), updated_at: new Date(Date.now() - 5_000).toISOString() };
  store.insertOptimisticWork({ ...DOC, anchor: 'work:review:k1' }, { id: 'pending:work:review:k1', title: 'Review' });
  mocks.list.mockResolvedValueOnce(page([finished], 1));
  const live = store.workItemsFor(DOC);
  const stop = live.subscribe(() => {});
  await vi.waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(1));
  await new Promise((done) => setTimeout(done, 0));
  expect(get(live).map((i) => [i.id, !!i.optimistic])).toEqual([['pending:work:review:k1', true], ['conv:old', false]]);
  stop();
});

it('lists work about external items, wherever it started, with history on request', async () => {
  const about = (id: string, key: string, state: WorkItem['state']) => ({
    ...item(id, state, null, { type: 'chat', id: 'conv_main' }), external: { system: 'tracker', key, title: null, url: null },
  });
  mocks.list.mockResolvedValue(page([about('conv:1', 'repo#1', 'running')], 1));
  const live = store.workItemsAbout(['repo#2', 'repo#1']);
  const history = store.workItemsAbout(['repo#1'], { history: true });
  const stops = [live.subscribe(() => {}), history.subscribe(() => {})];
  await vi.waitFor(() => expect(get(live)).toHaveLength(1));
  expect(mocks.list.mock.calls.map((call) => call[0])).toEqual(expect.arrayContaining([
    expect.objectContaining({ external_key: ['repo#1', 'repo#2'] }),
    expect.objectContaining({ external_key: ['repo#1'], include_history: true }),
  ]));
  // An item about another key never enters; one about a listed key does.
  store.upsertWorkItem(about('conv:2', 'repo#3', 'running'));
  store.upsertWorkItem(about('conv:3', 'repo#2', 'running'));
  expect(get(live).map((i) => i.id).sort()).toEqual(['conv:1', 'conv:3']);
  stops.forEach((stop) => stop());
});

it('tells board listeners about newer revisions and reconnects only', async () => {
  const listener = vi.fn();
  const stop = store.onWorkChanged(listener);
  mocks.listener?.({ type: 'work_invalidated', revision: '3' });
  mocks.listener?.({ type: 'work_invalidated', revision: '3' });
  mocks.listener?.({ type: 'work_invalidated', revision: '4' });
  expect(listener).toHaveBeenCalledTimes(2);
  stop();
  expect(mocks.listener).toBeNull();
});

it('keeps a row verb busy from the server state until a push says the run is terminal', async () => {
  const { verbStatesByRow } = await import('$lib/components/work/work-item-view');
  const onRow = (state: WorkItem['state']): WorkItem => ({
    ...item('conv:1', state, 'work:investigate:row-1'), kind: 'conversation', actions: state === 'done' ? ['open', 'send'] : ['open'],
  });
  mocks.list.mockResolvedValueOnce(page([onRow('running')], 5));
  const live = store.workItemsFor(DOC);
  const stop = live.subscribe(() => {});
  await vi.waitFor(() => expect(get(live)).toHaveLength(1));
  expect(verbStatesByRow(get(live), DOC)['row-1']?.investigate?.phase).toBe('busy');

  mocks.list.mockResolvedValueOnce(page([onRow('done')], 6));
  mocks.listener?.({ type: 'work_invalidated', revision: '6' });
  await vi.waitFor(() => expect(get(live)[0].state).toBe('done'));
  expect(verbStatesByRow(get(live), DOC)['row-1']?.investigate?.phase).toBe('followup');
  // Another row and another list are not touched by it.
  expect(verbStatesByRow(get(live), DOC)['row-2']).toBeUndefined();
  expect(verbStatesByRow(get(live), { type: 'document', id: 'doc_b' })).toEqual({});
  stop();
});

it('shows a start that is still being accepted as busy, and frees the verb when the start fails', async () => {
  const { verbStatesByRow } = await import('$lib/components/work/work-item-view');
  mocks.list.mockResolvedValue(page([], 1));
  const live = store.workItemsFor(DOC);
  const stop = live.subscribe(() => {});
  await vi.waitFor(() => expect(mocks.list).toHaveBeenCalled());
  let refuse: (error: Error) => void = () => {};
  mocks.start.mockReturnValue(new Promise((_, reject) => { refuse = reject; }));
  const starting = store.startRowWork('doc_a', DOC, { block_id: 'b', key: 'row-1', verb: 'investigate', idempotency_key: 'k', params: {} } as never,
    { title: 'Investigate', agent_id: null });
  expect(verbStatesByRow(get(live), DOC)['row-1']?.investigate?.phase).toBe('busy');
  refuse(new Error('Refused'));
  await expect(starting).rejects.toThrow('Refused');
  expect(verbStatesByRow(get(live), DOC)['row-1']).toBeUndefined();
  stop();
});
