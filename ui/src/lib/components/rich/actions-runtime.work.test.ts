import { get, writable } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createActionsRuntime } from './actions-runtime';
import type { ActionRun, ActionState, DocumentActionClient } from './actions';

const mocks = vi.hoisted(() => ({ listener: null as null | (() => void), stop: vi.fn() }));
vi.mock('$lib/stores/workItems', () => ({
  onWorkChanged: (listener: () => void) => { mocks.listener = listener; return () => { mocks.listener = null; mocks.stop(); }; },
  insertOptimisticWork: vi.fn(),
}));
vi.mock('$lib/feedback/transport', () => ({ request: vi.fn() }));

const run = (status: string): ActionRun => ({ run_id: 'run_1', action: 'investigate', status } as unknown as ActionRun);
const initial = (): ActionState => ({
  definitions: {}, interactive: false, items: [], pending: [], canAct: false, canInspect: false, agentName: null, workOrigin: null,
  error: '', open: false, selected: null,
} as unknown as ActionState);

function setup(answer: () => { items: ActionRun[]; work_origin: { type: string; id: string } | null }) {
  const list = vi.fn(async () => ({ ...answer(), can_act: true, can_inspect: true, next_cursor: null }));
  const client = { list } as unknown as DocumentActionClient;
  const state = writable(initial());
  const runtime = createActionsRuntime(state);
  runtime.configure('dlv_doc', { investigate: { label: 'Investigate' } as never }, client);
  runtime.start();
  return { runtime, state, list };
}

describe('actions runtime follows work pushes', () => {
  beforeEach(() => { mocks.listener = null; mocks.stop.mockReset(); });
  afterEach(() => vi.restoreAllMocks());

  it('reads the runs again on a push while a recorded run is unfinished, and stops when it ends', async () => {
    let status = 'running';
    const { list, runtime } = setup(() => ({ items: [run(status)], work_origin: null }));
    await vi.waitFor(() => expect(mocks.listener).not.toBeNull());
    expect(list).toHaveBeenCalledTimes(1);

    status = 'completed';
    mocks.listener!();
    await vi.waitFor(() => expect(list).toHaveBeenCalledTimes(2));
    await vi.waitFor(() => expect(mocks.stop).toHaveBeenCalledOnce());
    runtime.dispose();
  });

  it('follows the pushes of a document that starts agent work, so a run begun on another device shows here', async () => {
    let items: ActionRun[] = [];
    const { list, state, runtime } = setup(() => ({ items, work_origin: { type: 'document', id: 'lin_doc' } }));
    await vi.waitFor(() => expect(mocks.listener).not.toBeNull());

    items = [run('running')];
    mocks.listener!();
    await vi.waitFor(() => expect(list).toHaveBeenCalledTimes(2));
    await vi.waitFor(() => expect(get(state).items.map((entry) => entry.status)).toEqual(['running']));
    runtime.dispose();
    expect(mocks.stop).toHaveBeenCalledOnce();
  });

  it('coalesces a burst of pushes into one read and one more', async () => {
    let release!: () => void;
    const gate = new Promise<void>((done) => { release = done; });
    let reads = 0;
    const { list, runtime } = setup(() => ({ items: [run('running')], work_origin: null }));
    await vi.waitFor(() => expect(mocks.listener).not.toBeNull());
    list.mockImplementation(async () => { reads += 1; await gate; return { items: [run('running')], work_origin: null, can_act: true, can_inspect: true, next_cursor: null } as never; });
    for (let burst = 0; burst < 10; burst += 1) mocks.listener!();
    await vi.waitFor(() => expect(reads).toBe(1));
    release();
    await vi.waitFor(() => expect(reads).toBe(2));
    await new Promise((done) => setTimeout(done, 20));
    expect(reads).toBe(2);
    runtime.dispose();
  });

  it('does not follow work for a document with nothing running and no agent work', async () => {
    const { list, runtime } = setup(() => ({ items: [run('completed')], work_origin: null }));
    await vi.waitFor(() => expect(list).toHaveBeenCalledTimes(1));
    await new Promise((done) => setTimeout(done, 20));
    expect(mocks.listener).toBeNull();
    runtime.dispose();
  });
});

it('finds the end of its own run behind many newer ones', async () => {
  const newer = { ...run('completed'), run_id: 'run_newer', action: 'other' } as ActionRun;
  const list = vi.fn(async (_id: string, query?: { action?: string[]; cursor?: string }) => ({
    items: query?.cursor === 'run_newer' ? [run('completed')] : [newer], work_origin: null, can_act: true, can_inspect: true,
    next_cursor: query?.action?.includes('investigate') && !query.cursor ? 'run_newer' : null,
  }));
  const client = { list, run: async () => run('running') } as unknown as DocumentActionClient;
  const state = writable(initial());
  const runtime = createActionsRuntime(state);
  runtime.configure('dlv_doc', { investigate: { label: 'Investigate' } as never }, client);
  runtime.start();
  await vi.waitFor(() => expect(get(state).canAct).toBe(true));
  const pending = runtime.begin('investigate', { __item: 'a' }, {});
  await runtime.run('investigate', {}, {}, 'key', pending);
  expect(get(state).pending[0].phase).toBe('running');
  await runtime.reload();
  expect(get(state).pending[0].phase).toBe('saved');
  runtime.dispose();
});
