import { afterEach, describe, expect, it, vi } from 'vitest';
import { conversationTimelineScope, sessionTimelineScope, type ChatRealtimeFrame, type ChatSnapshot, type ChatSyncResponse, type TimelineScope } from './types';

const device = vi.hoisted(() => ({ owner: 'timeline-live@cognis.test' as string | null, ownerChanged: () => {} }));
vi.mock('$lib/offline/cache', () => ({
  offlineCache: {
    get currentOwner() { return device.owner; },
    onOwnerChange: (listener: () => void) => { device.ownerChanged = listener; },
    get: async () => null,
    put: vi.fn(async () => true),
  },
}));
import { acquireTimeline, clearTimelineMemory } from './timeline-controller.svelte';

const scope = conversationTimelineScope('timeline-live');

function snapshot(forScope: TimelineScope = scope): ChatSnapshot {
  return {
    schema_version: 2, projection_version: 'test', scope: forScope,
    conversation: { conversation_id: 'timeline-live', agent_id: 'fixture', status: 'active' },
    cursor: 'cursor:0', server_time: '',
    timeline: { items: [], has_more_before: false, before_cursor: null },
    state: { state_version: 1, active_turn: {}, pending: {}, active_session: {}, capabilities: [] },
    queue: { messages: [], queued_count: 0 }, runtime: null,
  } as unknown as ChatSnapshot;
}

function api(forScope: TimelineScope = scope, ops: () => unknown[] = () => []) {
  return {
    snapshot: vi.fn(async () => snapshot(forScope)),
    sync: vi.fn(async (_scope: unknown, cursor: string): Promise<ChatSyncResponse> => ({
      schema_version: 2, projection_version: 'test', conversation_id: 'timeline-live', scope: forScope,
      cursor_before: cursor, cursor_after: ops().length ? `${cursor}+` : cursor, has_more: false, ops: ops(), runtime: null,
      reset_required: false, server_time: '',
    } as ChatSyncResponse)),
    timeline: vi.fn(),
  };
}

function socket() {
  const listeners = new Set<(event: unknown) => void>();
  return {
    listeners,
    emit: (event: unknown) => { for (const listener of [...listeners]) listener(event); },
    subscribe: vi.fn((listener: (event: unknown) => void) => {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    }),
    acquireChatV2: vi.fn(),
    updateChatV2Cursor: vi.fn(),
    releaseChatV2: vi.fn(),
  };
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  clearTimelineMemory();
  device.owner = 'timeline-live@cognis.test';
});

describe('timeline realtime ownership', () => {
  it('reconciles a burst of turn events once for every attached view', async () => {
    const client = api();
    const realtime = socket();
    const first = acquireTimeline(scope, client);
    const second = acquireTimeline(scope, client);
    expect(second.controller).toBe(first.controller);
    const announced = vi.fn();
    const detachFirst = first.controller.attachLive(realtime, { onSync: announced });
    const detachSecond = second.controller.attachLive(realtime, { background: true, onSync: announced });
    await first.controller.load();

    expect(realtime.listeners.size).toBe(1);
    expect(realtime.acquireChatV2).toHaveBeenCalledOnce();
    expect(realtime.acquireChatV2).toHaveBeenCalledWith(scope, 'cursor:0');
    vi.useFakeTimers();
    for (const type of ['turn_started', 'message_complete', 'turn_settled']) {
      realtime.emit({ type, conversation_id: scope.conversation_id });
    }
    await vi.advanceTimersByTimeAsync(100);
    vi.useRealTimers();
    await vi.waitFor(() => expect(first.controller.reconciled).toBe(true));

    expect(client.sync).toHaveBeenCalledOnce();
    expect(announced).toHaveBeenCalledTimes(2);
    detachFirst();
    expect(realtime.releaseChatV2).not.toHaveBeenCalled();
    detachSecond();
    expect(realtime.listeners.size).toBe(0);
    expect(realtime.releaseChatV2).toHaveBeenCalledWith(scope.key);
    first.release();
    second.release();
  });

  it('spreads reconnect catch-up only while every attached view is in the background', async () => {
    const client = api();
    const realtime = socket();
    const lease = acquireTimeline(scope, client);
    const detachBackground = lease.controller.attachLive(realtime, { background: true });
    await lease.controller.load();
    vi.useFakeTimers();
    vi.spyOn(Math, 'random').mockReturnValue(0);

    realtime.emit({ type: 'reconnected' });
    await vi.advanceTimersByTimeAsync(149);
    expect(client.sync).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(client.sync).toHaveBeenCalledOnce();

    // A foreground view opened during a background catch-up delay does not wait it out.
    vi.mocked(Math.random).mockReturnValue(1);
    realtime.emit({ type: 'reconnected' });
    await vi.advanceTimersByTimeAsync(10);
    const detachForeground = lease.controller.attachLive(realtime);
    await vi.advanceTimersByTimeAsync(40);
    expect(client.sync).toHaveBeenCalledTimes(2);
    detachForeground();
    detachBackground();
    lease.release();
  });

  it('applies a frame once and moves the wire cursor; an owner change releases the wire', async () => {
    const client = api();
    const realtime = socket();
    const lease = acquireTimeline(scope, client);
    lease.controller.attachLive(realtime);
    lease.controller.attachLive(realtime, { background: true });
    await lease.controller.load();
    realtime.emit({
      type: 'chat_v2_frame', schema_version: 2, projection_version: 'test', scope,
      conversation_id: scope.conversation_id, cursor_before: 'cursor:0', cursor_after: 'cursor:1',
      ops: [{ op: 'upsert_item', item: {
        id: 'live-row', kind: 'message', role: 'assistant', message_id: 'live-row', content: 'Live row',
        sort_key: '0001', source_refs: [], stable: true, status: 'complete', attachments: [], partial: false,
      } }],
      runtime: null, server_time: '',
    } as unknown as ChatRealtimeFrame);

    expect(lease.controller.store.visibleItems.filter(item => item.id === 'live-row')).toHaveLength(1);
    expect(lease.controller.store.snapshot.cursor).toBe('cursor:1');
    expect(realtime.updateChatV2Cursor).toHaveBeenLastCalledWith(scope, 'cursor:1');
    device.owner = 'other-owner@cognis.test';
    device.ownerChanged();
    expect(realtime.listeners.size).toBe(0);
    expect(realtime.releaseChatV2).toHaveBeenCalledOnce();
    lease.release();
  });

  it('catches up once when it goes live after its history loaded, and a view load joins that sync', async () => {
    const client = api();
    const realtime = socket();
    const lease = acquireTimeline(scope, client);
    // A view that subscribes only after its own load (the chat page attaches once its controller module loads).
    await lease.controller.load();
    expect(client.snapshot).toHaveBeenCalledOnce();
    const announced = vi.fn();
    const detach = lease.controller.attachLive(realtime, { onSync: announced });
    await lease.controller.load();

    expect(realtime.acquireChatV2).toHaveBeenCalledWith(scope, 'cursor:0');
    expect(client.sync).toHaveBeenCalledOnce();
    expect(client.sync).toHaveBeenCalledWith(scope, 'cursor:0', expect.anything());
    expect(announced).toHaveBeenCalledOnce();
    // A second view joins the live stream without another catch-up.
    const detachSecond = lease.controller.attachLive(realtime);
    await Promise.resolve();
    expect(client.sync).toHaveBeenCalledOnce();
    detachSecond();
    detach();
    lease.release();
  });

  it('ignores late runtime-only frames the timeline already holds', async () => {
    const client = api();
    const realtime = socket();
    const lease = acquireTimeline(scope, client);
    const detach = lease.controller.attachLive(realtime);
    await lease.controller.load();
    expect(client.snapshot).toHaveBeenCalledOnce();
    vi.useFakeTimers();

    // Sent before the load moved the cursor past them; they carry nothing new.
    for (let frame = 0; frame < 5; frame += 1) {
      realtime.emit({
        type: 'chat_v2_frame', schema_version: 2, projection_version: 'test', scope,
        conversation_id: scope.conversation_id, cursor_before: 'cursor:old', cursor_after: 'cursor:old',
        ops: [], runtime: null, server_time: '',
      } as unknown as ChatRealtimeFrame);
    }
    await vi.advanceTimersByTimeAsync(2_000);

    expect(client.snapshot).toHaveBeenCalledOnce();
    expect(client.sync).not.toHaveBeenCalled();
    expect(lease.controller.store.snapshot.cursor).toBe('cursor:0');
    detach();
    lease.release();
  });
});

describe('side thread live answer', () => {
  const thread = sessionTimelineScope('side-thread-1');
  const delta = (seq: number, text: string, extra: Record<string, unknown> = {}) => ({
    type: 'side_thread_delta', thread_id: 'side-thread-1', conversation_id: 'timeline-live',
    turn_id: 'turn-1', cycle: 0, text, seq, ...extra,
  });
  const streamed = (controller: { store: { visibleItems: Array<{ id: string; content?: string | null }> } }) =>
    controller.store.visibleItems.filter(item => item.id.startsWith('side-thread-stream:')).map(item => item.content);

  it('streams the answer as one row, ignores stale and foreign deltas, and hands over to the saved message', async () => {
    let saved: unknown[] = [];
    const client = api(thread, () => saved);
    const realtime = socket();
    const lease = acquireTimeline(thread, client);
    const detach = lease.controller.attachLive(realtime);
    await lease.controller.load();

    realtime.emit(delta(1, 'It uses'));
    realtime.emit(delta(2, 'It uses JSONB'));
    realtime.emit(delta(2, 'duplicate seq'));
    realtime.emit(delta(9, 'another thread', { thread_id: 'side-thread-2' }));
    expect(streamed(lease.controller)).toEqual(['It uses JSONB']);

    // The answer was saved, then the update announces it: the sync brings it in and the live row goes.
    saved = [{ op: 'upsert_item', item: {
      id: 'answer', kind: 'message', role: 'assistant', message_id: 'answer', content: 'It uses JSONB.',
      turn_id: 'turn-1', turn_cycle_index: 0, sort_key: '0001', source_refs: [], stable: true, status: 'complete', attachments: [], partial: false,
    } }];
    realtime.emit({ type: 'side_thread_updated', conversation_id: 'timeline-live', thread: { thread_id: 'side-thread-1' } });
    await vi.waitFor(() => expect(streamed(lease.controller)).toEqual([]));
    expect(client.sync).toHaveBeenCalled();
    expect(lease.controller.store.visibleItems.map(item => item.id)).toEqual(['answer']);

    // The next cycle streams again below it.
    realtime.emit(delta(3, 'And more', { cycle: 1 }));
    expect(streamed(lease.controller)).toEqual(['And more']);
    detach();
    lease.release();
  });

  it('ignores side thread events in a conversation timeline', async () => {
    const client = api();
    const realtime = socket();
    const lease = acquireTimeline(scope, client);
    const detach = lease.controller.attachLive(realtime);
    await lease.controller.load();
    realtime.emit(delta(1, 'not here', { thread_id: 'timeline-live' }));
    expect(streamed(lease.controller)).toEqual([]);
    detach();
    lease.release();
  });
});
