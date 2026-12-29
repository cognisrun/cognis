import { get } from 'svelte/store';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { closeMiniChat, miniChatRequest } from '$lib/chat/mini-chat';
import { SideThreadStore } from './store.svelte';
import type { SideThread } from './types';

function thread(overrides: Partial<SideThread> = {}): SideThread {
  return {
    thread_id: 't1', conversation_id: 'c1', kind: 'btw', status: 'running', anchor: null, after_item_id: 'm1',
    question: 'why?', answer_preview: null, turn_count: 1, follow_up_allowed: false,
    created_at: '2026-11-22T10:00:00Z', updated_at: '2026-11-22T10:00:01Z', ...overrides,
  };
}
const explain = (id: string, item: string) => thread({
  thread_id: id, kind: 'explain', after_item_id: null,
  anchor: { source_item_id: item, source_event_id: null, field_path: ['content'], start: 0, end: 4, text_digest: 'd' },
});

function harness(listed: SideThread[] = []) {
  let listener: (event: { type: string }) => void = () => {};
  let status: (value: { status: string }) => void = () => {};
  const api = {
    listSideThreads: vi.fn(async () => listed),
    createSideThread: vi.fn(async (_c: string, request: { kind: string }) => explain('new', 'm1')),
    sendSideThreadMessage: vi.fn(async () => thread({ turn_count: 2 })),
  };
  const realtime = {
    subscribe: (fn: typeof listener) => { listener = fn; return () => {}; },
    state: { subscribe: (fn: typeof status) => { status = fn; fn({ status: 'connected' }); return () => {}; } },
  };
  const store = new SideThreadStore(api, realtime);
  return { store, api, emit: (event: { type: string; thread?: SideThread }) => listener(event), connection: (s: string) => status({ status: s }) };
}

describe('SideThreadStore', () => {
  afterEach(() => closeMiniChat());

  it('loads the caller threads and groups them by anchor item and kind', async () => {
    const { store } = harness([explain('e1', 'm1'), explain('e2', 'm2'), thread()]);
    store.bind('c1', true);
    await vi.waitFor(() => expect(Object.keys(store.threads)).toHaveLength(3));
    expect(store.explainFor('m1').map((t) => t.thread_id)).toEqual(['e1']);
    expect(store.btwThreads().map((t) => t.thread_id)).toEqual(['t1']);
  });

  it('applies side_thread_updated and ignores an older snapshot', () => {
    const { store, emit } = harness();
    store.bind('c1', true);
    emit({ type: 'side_thread_updated', thread: thread({ status: 'completed', answer_preview: 'done', updated_at: '2026-11-22T10:00:05Z' }) });
    emit({ type: 'side_thread_updated', thread: thread({ status: 'running', updated_at: '2026-11-22T10:00:02Z' }) });
    expect(store.threads.t1.status).toBe('completed');
    expect(store.threads.t1.answer_preview).toBe('done');
  });

  it('keeps the question when an update omits it', () => {
    const { store, emit } = harness();
    store.bind('c1', true);
    emit({ type: 'side_thread_updated', thread: thread({ question: 'Why Postgres?' }) });
    emit({ type: 'side_thread_updated', thread: thread({ question: '', status: 'completed', updated_at: '2026-11-22T10:00:05Z' }) });
    expect(store.threads.t1.question).toBe('Why Postgres?');
    expect(store.threads.t1.status).toBe('completed');
    emit({ type: 'side_thread_updated', thread: thread({ question: 'Edited?', updated_at: '2026-11-22T10:00:06Z' }) });
    expect(store.threads.t1.question).toBe('Edited?');
  });

  it('drops updates for another conversation and clears state when the conversation changes', async () => {
    const { store, emit } = harness();
    store.bind('c1', true);
    emit({ type: 'side_thread_updated', thread: thread({ conversation_id: 'other' }) });
    expect(store.threads).toEqual({});
    emit({ type: 'side_thread_updated', thread: thread() });
    store.bind('c2', true);
    expect(store.threads).toEqual({});
  });

  it('rereads the list after the socket reconnects', async () => {
    const { store, api, connection } = harness();
    store.bind('c1', true);
    await vi.waitFor(() => expect(api.listSideThreads).toHaveBeenCalledTimes(1));
    connection('reconnecting');
    connection('connected');
    await vi.waitFor(() => expect(api.listSideThreads).toHaveBeenCalledTimes(2));
  });

  it('creates an Explain thread and opens it in the mini chat with the quote', async () => {
    const { store, api } = harness();
    store.bind('c1', true);
    await store.createExplain({ anchor: explain('x', 'm1').anchor!, quote: 'quote' });
    expect(api.createSideThread).toHaveBeenCalledWith('c1', expect.objectContaining({ kind: 'explain', quote: 'quote' }));
    expect(get(miniChatRequest)).toMatchObject({ conversationId: 'c1', sideThreadId: 'new', title: 'Explanation', context: 'quote' });
    expect(store.explainFor('m1')).toHaveLength(1);
  });

  it('opens a /btw question in the mini chat with its question', () => {
    const { store } = harness();
    store.bind('c1', true);
    store.startBtw(thread({ question: 'Why Postgres?' }));
    expect(get(miniChatRequest)).toMatchObject({ conversationId: 'c1', sideThreadId: 't1', title: 'Side question', context: 'Why Postgres?' });
  });

  it('is disabled where side threads may not be started', () => {
    const { store } = harness();
    store.bind('c1', false);
    expect(store.enabled).toBe(false);
  });
});
