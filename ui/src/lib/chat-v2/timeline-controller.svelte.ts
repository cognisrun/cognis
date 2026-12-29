import { offlineCache } from '$lib/offline/cache';
import { withRequestDeadline } from '$lib/api/fetch';
import { asApiError } from '$lib/api/client';
import { documentCoordination } from '$lib/document-coordination';
import { chatV2Api, type ChatV2ApiClient } from './api';
import { ChatV2Store } from './store.svelte';
import { isAcceptedUserInput, isConfirmedUserEcho, type ChatV2ClientState } from './sync-engine';
import type { ChatRealtimeFrame, ChatSnapshot, MessageTimelineItem, QueueMessage, SideThreadDeltaMessage, SideThreadUpdatedMessage, TimelineBackfillResponse, TimelineScope } from './types';
import type { CognisWebSocketEvent, WebSocketScopeInvalidatedEvent } from '$lib/types/api';
import { invalidatesTimeline } from './invalidation';
import { unconfirmedCompactionIds } from './compaction-scope';

type TimelineApi = Pick<ChatV2ApiClient, 'snapshot' | 'sync' | 'timeline'>
  & Partial<Pick<ChatV2ApiClient, 'messageAdmission' | 'messageAdmissionByClient' | 'activityOverview'>>;
/** The realtime socket surface a timeline uses: the event stream and the ref-counted wire subscription. */
export interface TimelineRealtime {
  subscribe: (listener: (event: any) => void) => () => void;
  acquireChatV2: (scope: TimelineScope, cursor: string) => void;
  updateChatV2Cursor: (scope: TimelineScope, cursor: string) => void;
  releaseChatV2: (scopeKey: string) => void;
}
export type TimelinePhase = 'idle' | 'loading' | 'ready' | 'error' | 'identity-required';
export class TimelineOwnershipError extends Error {
  readonly code = 'timeline_owner_changed';
  constructor(message = 'Your account or server context changed. Verify your session, then try again.') {
    super(message);
    this.name = 'TimelineOwnershipError';
  }
}
const RESIDENT_LIMIT = 20;
const MAX_SYNC_PAGES = 8;
const LIVE_SAVE_DEBOUNCE_MS = 1_500;
const TURN_RECONCILE_DELAY_MS = 40;
/** Events after which a conversation's canonical history can differ from what its frames carried:
 * turn boundaries, finished delegations and workflows, and session lifecycle (compaction rotation, reset, recap,
 * handoff). */
const TURN_EVENTS = new Set([
  'queued_messages_updated', 'user_message', 'turn_started', 'message_complete', 'turn_settled',
  'delegation_completed', 'delegation_failed', 'workflow_step_completed',
  'workflow_completed', 'workflow_failed', 'workflow_cancelled',
  'session_compacted', 'session_reset', 'recap_available', 'handoff_available',
]);

interface LiveView { background: boolean; onSync: () => void }
interface LiveState {
  realtime: TimelineRealtime;
  views: Set<LiveView>;
  unsubscribe: () => void;
  /** The controller's own interest in the loads it starts; aborted when the last view detaches. */
  consumer: AbortController;
  wireScopeKey: string | null;
  turnTimer: ReturnType<typeof setTimeout> | null;
  reconnectTimer: ReturnType<typeof setTimeout> | null;
  saveTimer: ReturnType<typeof setTimeout> | null;
  /** Queued messages that just left the queue, so their admission echo can be promoted in place. */
  recentQueued: Map<string, QueueMessage>;
}
const registry = new Map<string, TimelineController>();

async function yieldBeforeProjection(): Promise<void> {
  await new Promise<void>((resolve) => {
    let task: ReturnType<typeof setTimeout> | undefined;
    const finish = () => {
      clearTimeout(watchdog);
      if (task !== undefined) clearTimeout(task);
      resolve();
    };
    const watchdog = setTimeout(finish, 100);
    const scheduler = (globalThis as typeof globalThis & { scheduler?: { yield?: () => Promise<void> } }).scheduler;
    if (scheduler?.yield) {
      try { void scheduler.yield().then(finish, finish); } catch { task = setTimeout(finish, 0); }
    } else task = setTimeout(finish, 0);
  });
}

function usable(state: ChatV2ClientState | null | undefined, scope: TimelineScope): state is ChatV2ClientState {
  return Boolean(state?.cursor && Array.isArray(state.timelineItems)
    && (!state.scopeKey || state.scopeKey === scope.key)
    && (!scope.conversation_id || !state.conversationId || state.conversationId === scope.conversation_id));
}

async function budget<T>(operation: Promise<T>, fallback: T): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([operation.catch(() => fallback), new Promise<T>((resolve) => {
      timer = setTimeout(() => resolve(fallback), 400);
    })]);
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}

interface Flight<T> {
  controller: AbortController;
  promise: Promise<T>;
  consumers: number;
  forceSnapshot?: boolean;
  discardCachedHistory?: boolean;
  dirty?: boolean;
}

/** One timeline owner per account and scope. Views own scroll and WS references,
 * never cached timeline copies or bootstrap policy. No timers run while idle.
 */
export class TimelineController {
  readonly store: ChatV2Store;
  private disposeProjection: () => void;
  private stopCoordination: () => void;
  phase: TimelinePhase = $state('idle');
  reconciled = $state(false);
  error: unknown = $state.raw(null);
  private valid = true;
  private ownership = new AbortController();
  get ownerSignal(): AbortSignal { return this.ownership.signal; }

  onInvalidated(listener: (error: TimelineOwnershipError) => void): () => void {
    const notify = () => listener(this.ownerSignal.reason);
    if (this.ownerSignal.aborted) notify();
    else this.ownerSignal.addEventListener('abort', notify, { once: true });
    return () => this.ownerSignal.removeEventListener('abort', notify);
  }
  private references = 0;
  private hydration: Promise<void> | null = null;
  private persistedRevision = -1;
  private persistWrite: Promise<boolean> | null = null;
  private revalidateHistoryStart = false;
  private lineageGeneration = 0;
  private admissionChecks = new Map<string, string>();
  private admissionFingerprint: string | null = null;
  private admissionFlights = new Set<string>();
  private admissionDirty = new Set<string>();
  private compactionCheck: string | null = null;
  private compactionFlight: Promise<void> | null = null;
  private compactionDirty = false;
  private flight: Flight<ChatSnapshot | null> | null = null;
  private backfills = new Map<string, Flight<TimelineBackfillResponse | null>>();
  private live: LiveState | null = null;
  /** A side thread's session has no live frames: its answer streams as deltas (highest seq seen, seq of the shown row). */
  private streamSeq = 0;

  constructor(readonly scope: TimelineScope, readonly owner: string | null, private readonly api: TimelineApi) {
    let store!: ChatV2Store;
    // Derived projections must outlive the component that first opens a scope.
    this.disposeProjection = $effect.root(() => { store = new ChatV2Store(); });
    this.store = store;
    // Lost local storage (a resumed iOS app) keeps the shown timeline: its leases end, so no request goes out,
    // and the same account verified again continues it. Another account, server or login discards it.
    this.stopCoordination = documentCoordination().onInvalidated((reason) => {
      if (reason === 'changed') this.invalidate();
    });
  }

  get retained(): boolean { return this.references > 0 || this.flight !== null || this.backfills.size > 0; }
  get hasConsumers(): boolean { return this.references > 0; }
  usesProvider(api: TimelineApi): boolean { return this.api === api; }
  get current(): boolean { return this.valid && this.owner === offlineCache.currentOwner; }

  retain(): void { this.references += 1; }
  release(): void {
    this.references = Math.max(0, this.references - 1);
    if (!this.owner && this.references === 0) this.invalidate();
    trim();
  }

  invalidate(): void {
    if (!this.valid) return;
    this.valid = false;
    this.stopCoordination();
    const key = `${this.owner}\u0000${this.scope.key}`;
    if (registry.get(key) === this) registry.delete(key);
    const error = new TimelineOwnershipError();
    this.store.reset();
    this.reconciled = false;
    this.phase = 'identity-required';
    this.error = error;
    this.ownership.abort(error);
    this.stopLive();
    this.flight?.controller.abort(error);
    for (const flight of this.backfills.values()) flight.controller.abort(error);
    this.disposeProjection();
  }

  private assertCurrent(signal?: AbortSignal): void {
    if (!this.current) throw this.ownerSignal.reason ?? new TimelineOwnershipError();
    signal?.throwIfAborted();
  }

  admitInvalidation(event: WebSocketScopeInvalidatedEvent): boolean {
    if (!this.current || !invalidatesTimeline(this.store.snapshot.scope ?? this.scope, event)) return false;
    this.reconciled = false;
    if (this.flight) this.flight.dirty = true;
    return true;
  }

  private replaceLineage(): void {
    this.lineageGeneration += 1;
    this.admissionChecks.clear();
    this.admissionFingerprint = null;
    for (const flight of this.backfills.values()) flight.controller.abort();
    this.backfills.clear();
  }

  async hydrate(): Promise<void> {
    this.assertCurrent();
    if (this.store.snapshot.cursor || !this.owner) return;
    this.hydration ??= withRequestDeadline(() => this.readDevice(), { signal: this.ownerSignal, timeoutMs: 0 });
    await this.hydration;
  }

  private async readDevice(): Promise<void> {
    const watermark = this.store.refreshWatermark();
    const canonical = await budget(offlineCache.get<{ state: ChatV2ClientState }>('timeline', this.scope.key, this.owner), null);
    let state = canonical?.state;
    // Read-only migration for deployed v1 device records. Remove this reader
    // when pre-timeline-registry device caches are no longer supported. All new
    // timeline writes use `timeline`; route records now contain metadata only.
    if (!state) {
      const [scoped, page] = await Promise.all([
        budget(offlineCache.get<{ state: ChatV2ClientState; savedAt: number }>('scoped-view', this.scope.key, this.owner), null),
        this.scope.kind === 'conversation' && this.scope.conversation_id
          ? budget(offlineCache.get<{ chatV2State?: ChatV2ClientState; fetchedAt: number }>('conversation-view', this.scope.conversation_id, this.owner), null)
          : null,
      ]);
      state = (scoped?.savedAt ?? 0) >= (page?.fetchedAt ?? 0)
        ? scoped?.state ?? page?.chatV2State : page?.chatV2State ?? scoped?.state;
    }
    this.assertCurrent();
    if (usable(state, this.scope) && this.store.refreshWatermark().mutationRevision === watermark.mutationRevision) {
      this.store.restoreState(state);
      this.store.settleRuntimeOverlay();
      this.replaceLineage();
      // Device state from older controllers can claim no older history when a
      // window ended inside the root session. Incremental sync never revises
      // pagination, so such an unconfirmed claim reloads one snapshot.
      this.revalidateHistoryStart = !state.hasMoreBefore && state.historyStartConfirmed !== true;
      this.phase = 'ready';
      this.persist();
    }
  }

  /** Attach a view to the one realtime listener of this timeline. The listener
   * applies frames, admits invalidations, catches up after a reconnect and
   * reconciles turn events once, however many views show the timeline. Each
   * load it starts is announced through `onSync` so a view can join it.
   * Background views spread their reconnect catch-up; one foreground view
   * makes it immediate.
   */
  attachLive(realtime: TimelineRealtime, options: { background?: boolean; onSync?: () => void } = {}): () => void {
    if (!this.current || this.scope.missing_stream === true) return () => undefined;
    if (this.live && this.live.realtime !== realtime) {
      throw new Error('This timeline is already live on another realtime client.');
    }
    const loadedBeforeLive = !this.live && this.store.snapshot.cursor !== null && this.flight === null;
    const live = this.live ?? this.startLive(realtime);
    const view: LiveView = { background: options.background === true, onSync: options.onSync ?? (() => undefined) };
    live.views.add(view);
    // A foreground view does not wait out a background view's reconnect jitter.
    if (!view.background && live.reconnectTimer !== null) this.scheduleReconnect(live);
    this.publishCursor();
    // History loaded before the stream was subscribed can miss what happened in between (a view that attaches
    // after its own load, a resident timeline shown again); the subscription does not replay it. Catch up once;
    // a view's own load joins this flight.
    if (loadedBeforeLive) void this.liveLoad(false);
    let attached = true;
    return () => {
      if (!attached) return;
      attached = false;
      live.views.delete(view);
      if (this.live === live && live.views.size === 0) this.stopLive();
    };
  }

  private startLive(realtime: TimelineRealtime): LiveState {
    const live: LiveState = {
      realtime, views: new Set(), unsubscribe: () => undefined, consumer: new AbortController(),
      wireScopeKey: null, turnTimer: null, reconnectTimer: null, saveTimer: null, recentQueued: new Map(),
    };
    this.live = live;
    live.unsubscribe = realtime.subscribe((event: CognisWebSocketEvent | ChatRealtimeFrame) => this.receive(live, event));
    return live;
  }

  private stopLive(): void {
    const live = this.live;
    if (!live) return;
    this.live = null;
    live.unsubscribe();
    for (const timer of [live.turnTimer, live.reconnectTimer, live.saveTimer]) {
      if (timer !== null) clearTimeout(timer);
    }
    live.consumer.abort();
    if (live.wireScopeKey) live.realtime.releaseChatV2(live.wireScopeKey);
    if (this.current) this.saveLive();
  }

  private saveLive(): void {
    this.persist();
    void this.reconcileAdmissions();
    void this.reconcileCompactions();
  }

  /** Subscribe the wire at the current cursor, or move the subscription forward. */
  private publishCursor(cursor = this.store.snapshot.cursor): void {
    const live = this.live;
    if (!live || !cursor || !this.current) return;
    const scope = this.store.snapshot.scope ?? this.scope;
    if (scope.missing_stream === true) return;
    if (live.wireScopeKey === scope.key) {
      live.realtime.updateChatV2Cursor(scope, cursor);
      return;
    }
    if (live.wireScopeKey) live.realtime.releaseChatV2(live.wireScopeKey);
    live.realtime.acquireChatV2(scope, cursor);
    live.wireScopeKey = scope.key;
  }

  /** Bring a shown timeline up to date after a local change such as an admission
   * receipt; attached views join the load. A timeline no view shows is only
   * saved: its next open catches up from the cursor.
   */
  reconcile(): Promise<void> {
    if (!this.current) return Promise.resolve();
    if (this.live) return this.liveLoad(false);
    this.persist();
    return Promise.resolve();
  }

  /** One reconciliation for every attached view; each view joins the flight. */
  private liveLoad(invalidate: boolean): Promise<void> {
    if (!this.current) return Promise.resolve();
    const live = this.live;
    const pending = this.load({ signal: live?.consumer.signal, invalidate }).then(() => undefined, () => {
      // Views that joined report the failure; the next event or reconnect retries.
    });
    for (const view of [...live?.views ?? []]) view.onSync();
    return pending;
  }

  /** Catch up history missed while disconnected. Background views are spread
   * out so a reconnect does not burst REST syncs.
   */
  private scheduleReconnect(live: LiveState): void {
    if (live.reconnectTimer !== null) clearTimeout(live.reconnectTimer);
    const foreground = [...live.views].some(view => !view.background);
    live.reconnectTimer = setTimeout(() => {
      live.reconnectTimer = null;
      if (this.live === live) void this.liveLoad(true);
    }, foreground ? TURN_RECONCILE_DELAY_MS : 150 + Math.round(Math.random() * 850));
  }

  private receive(live: LiveState, event: CognisWebSocketEvent | ChatRealtimeFrame): void {
    if (this.live !== live || !this.current) return;
    const scope = this.scope;
    // A side thread is the child session its id names; the parent conversation's id rides on its events.
    if (event.type === 'side_thread_delta' || event.type === 'side_thread_updated') {
      if (scope.kind === 'session' && scope.session_id) this.receiveSideThread(live, event, scope.session_id);
      return;
    }
    if ('conversation_id' in event && event.conversation_id && event.conversation_id !== scope.conversation_id) return;
    if (event.type === 'chat_v2_frame') {
      if ((event.scope?.key ?? scope.key) !== scope.key) return;
      const result = this.store.applyRealtime(event);
      if (result.outcome === 'cursor_mismatch' || result.outcome === 'reset_required') {
        void this.liveLoad(true);
        return;
      }
      // A frame the store already holds changes nothing.
      if (result.outcome === 'duplicate') return;
      // The store's accepted cursor: a runtime-only frame does not advance it.
      this.publishCursor();
      if (live.saveTimer !== null) clearTimeout(live.saveTimer);
      live.saveTimer = setTimeout(() => {
        live.saveTimer = null;
        if (this.live === live && this.current) this.saveLive();
      }, LIVE_SAVE_DEBOUNCE_MS);
      return;
    }
    if (event.type === 'scope_invalidated') {
      // A running load already re-reads: admitInvalidation marked it dirty.
      if (this.admitInvalidation(event) && !this.flight) void this.liveLoad(false);
      return;
    }
    if (event.type === 'reconnected') {
      this.scheduleReconnect(live);
      return;
    }
    if (scope.kind !== 'conversation') return;
    if (event.type === 'queued_messages_updated') {
      const next = new Set(event.messages.map(message => message.client_message_id).filter(Boolean));
      for (const queued of this.store.visibleQueue.messages) {
        if (queued.client_message_id && !next.has(queued.client_message_id)) {
          live.recentQueued.set(queued.client_message_id, queued);
        }
      }
      this.store.replaceQueue({ messages: event.messages, queued_count: event.queued_count });
    }
    if (event.type === 'user_message' && event.client_message_id) {
      const admitted = this.store.visibleQueue.messages.find(queued => queued.client_message_id === event.client_message_id)
        ?? live.recentQueued.get(event.client_message_id);
      this.store.promoteQueuedUser({
        content: event.content || admitted?.content || '',
        attachments: event.attachments ?? admitted?.attachments,
        clientMessageId: event.client_message_id,
        createdAt: admitted?.created_at ?? event.timestamp ?? undefined,
        chatMode: event.chat_mode,
      });
      live.recentQueued.delete(event.client_message_id);
    }
    if (TURN_EVENTS.has(event.type)) {
      if (live.turnTimer !== null) clearTimeout(live.turnTimer);
      live.turnTimer = setTimeout(() => {
        live.turnTimer = null;
        if (this.live === live) void this.liveLoad(true);
      }, TURN_RECONCILE_DELAY_MS);
    }
  }

  private receiveSideThread(live: LiveState, event: SideThreadDeltaMessage | SideThreadUpdatedMessage, threadId: string): void {
    if (event.type === 'side_thread_delta') {
      if (event.thread_id !== threadId || event.seq <= this.streamSeq) return;
      this.streamSeq = event.seq;
      const now = new Date().toISOString();
      this.store.setStreamingRow({
        id: `side-thread-stream:${event.turn_id}:${event.cycle}`, kind: 'message', role: 'assistant',
        sort_key: '\uffff', source_refs: [], created_at: now, updated_at: now, stable: false, status: 'running',
        content: event.text, message_id: `side-thread-stream:${event.turn_id}`, turn_id: event.turn_id,
        turn_cycle_index: event.cycle, attachments: [], partial: true, text_streaming: true,
      });
      return;
    }
    if (event.thread?.thread_id !== threadId) return;
    // Each update follows the saved segment of everything streamed so far. Re-read even when a load is
    // already running (it may predate the save); the store hides the streamed row once the saved message
    // of the same turn and cycle is in the transcript, so a failed or stale read never drops the text.
    void this.liveLoad(true);
  }

  persist(): Promise<boolean> | undefined {
    if (!this.current || !this.owner || !usable(this.store.snapshot, this.scope)) return;
    const revision = this.store.refreshWatermark().mutationRevision;
    if (revision === this.persistedRevision) return;
    this.persistedRevision = revision;
    const value = { state: this.store.serializeState({ settleRuntimeOverlay: true }) };
    const write: Promise<boolean> = offlineCache.put('timeline', this.scope.key, value, this.owner).then(saved => {
      if (!saved && this.persistedRevision === revision) this.persistedRevision = -1;
      if (this.persistWrite === write) this.persistWrite = null;
      return saved;
    });
    this.persistWrite = write;
    return write;
  }

  /** Whether everything this controller shows is in the device cache, so it can be dropped and restored from there. */
  async savedForRelease(): Promise<boolean> {
    if (!this.current) return true;
    if (!this.owner || !usable(this.store.snapshot, this.scope)) return false;
    const write = this.persist() ?? this.persistWrite;
    if (write) return write;
    // An earlier write is no proof: the device cache evicts rows of timelines that stay open. A missing row is not
    // written again (another tab may save a newer one meanwhile); the timeline then stays in memory.
    return (await offlineCache.get('timeline', this.scope.key, this.owner)) !== null;
  }

  /** Resolve HTTP acceptance separately from execution, including after a
   * missed terminal event or device-cache restoration. Never resubmit input.
   */
  async reconcileAdmissions(afterLoad = false): Promise<void> {
    if (!this.current || this.scope.kind !== 'conversation' || !this.scope.conversation_id
      || (!this.api.messageAdmission && !this.api.messageAdmissionByClient)) return;
    if (afterLoad) {
      this.admissionChecks.clear();
      this.admissionFingerprint = null;
    }
    const state = this.store.snapshot;
    const generation = this.lineageGeneration;
    const local = state.localItems.filter((item): item is MessageTimelineItem =>
      item.kind === 'message' && item.role === 'user' && Boolean(item.client_message_id) && item.stable === false);
    if (!local.length) return;
    const checkKey = JSON.stringify([
      state.cursor, state.beforeCursor, state.runtime?.has_active_turn, state.runtime?.active_turn?.turn_id,
      state.runtime?.active_turn?.status,
      state.queue?.messages.map(message => message.client_message_id).sort(),
    ]);
    const fingerprint = JSON.stringify([checkKey, local.map(item => [
      item.id, item.client_txn_id, item.status, item.turn_id,
      state.admissionPlacements[item.client_message_id!]?.clientTxnId,
      state.admissionPlacements[item.client_message_id!]?.status,
      state.admissionPlacements[item.client_message_id!]?.placement,
    ])]);
    // Runtime text chunks do not justify a scan of the canonical timeline or
    // another receipt lookup. Only admission/canonical/lifecycle changes do.
    if (fingerprint === this.admissionFingerprint) return;
    this.admissionFingerprint = fingerprint;
    const canonical = new Set(state.timelineItems.flatMap(item =>
      item.kind === 'message' && item.role === 'user' && item.client_message_id
        ? [item.client_message_id] : []));
    const runtime = new Set(state.runtime?.volatile_items.map(item => item.id));
    const primary = state.runtime?.has_active_turn ? state.runtime.active_turn?.primary_client_message_id : null;
    const queued = new Set(state.queue?.messages.map(message => message.client_message_id));
    const candidates = local.filter(item => !canonical.has(item.client_message_id!)
      && !queued.has(item.client_message_id)
      && !runtime.has(item.id) && item.client_message_id !== primary);
    for (const key of this.admissionChecks.keys()) {
      if (!local.some(item => item.client_message_id === key)) {
        this.admissionChecks.delete(key);
      }
    }
    for (let offset = 0; offset < candidates.length; offset += 8) {
      if (!this.current || generation !== this.lineageGeneration) return;
      const operations: Promise<void>[] = [];
      for (const item of candidates.slice(offset, offset + 8)) {
        if (!item.client_message_id) continue;
        const placement = state.admissionPlacements[item.client_message_id];
        const txn = placement?.clientTxnId ?? item.client_txn_id;
        const key = item.client_message_id;
        const receiptCheck = JSON.stringify([checkKey, txn, item.turn_id]);
        if ((placement && placement.placement !== 'timeline' && placement.placement !== 'queue')
          || !isAcceptedUserInput(item, placement)
          || isConfirmedUserEcho(placement)
          || this.admissionChecks.get(key) === receiptCheck) continue;
        if (this.admissionFlights.has(key)) {
          this.admissionDirty.add(key);
          continue;
        }
        const operation = txn && this.api.messageAdmission
          ? this.api.messageAdmission(this.scope.conversation_id, txn, { signal: this.ownerSignal }, [...canonical])
          : this.api.messageAdmissionByClient?.(this.scope.conversation_id, key, { signal: this.ownerSignal }, [...canonical]);
        if (!operation) continue;
        this.admissionFlights.add(key);
        this.admissionChecks.set(key, receiptCheck);
        operations.push(operation
          .then(response => {
            if (!this.current || this.ownerSignal.aborted || generation !== this.lineageGeneration) return;
            if (response.client_message_id !== key || (txn && response.client_txn_id !== txn)) return;
            this.store.applyAdmissionOutcome(response);
            this.persist();
          }).catch(() => {
            // Unavailable metadata is unknown, never proof of failure or a reason
            // to clear, reorder or resend the user's input.
          }).finally(() => {
            this.admissionFlights.delete(key);
            const dirty = this.admissionDirty.delete(key);
            if (this.current && (dirty || generation !== this.lineageGeneration)) {
              this.admissionFingerprint = null;
              void this.reconcileAdmissions();
            }
          }));
      }
      await Promise.all(operations);
    }
  }

  /** Repair deployed, source-free compaction overlays only from positive
   * delegate ownership in the existing metadata graph, never by timestamps.
   */
  async reconcileCompactions(afterLoad = false): Promise<void> {
    if (!this.current || this.scope.kind !== 'conversation' || !this.api.activityOverview) return;
    const ids = unconfirmedCompactionIds(this.store.snapshot);
    if (!ids.length) return;
    const generation = this.lineageGeneration;
    const key = JSON.stringify([generation, ids]);
    if (this.compactionFlight) {
      if (afterLoad || key !== this.compactionCheck) this.compactionDirty = true;
      return this.compactionFlight;
    }
    if (!afterLoad && key === this.compactionCheck) return;
    this.compactionCheck = key;
    this.compactionFlight = this.api.activityOverview(this.scope, {
      detail: 'lightweight', signal: this.ownerSignal,
    }).then(overview => {
      if (!this.current || generation !== this.lineageGeneration) return;
      this.store.reconcileCompactions(overview);
      this.persist();
    }).catch(() => {
      // Unavailable ownership is unknown, not permission to discard a card.
    }).finally(() => {
      this.compactionFlight = null;
      const dirty = this.compactionDirty || generation !== this.lineageGeneration;
      this.compactionDirty = false;
      if (dirty && this.current) {
        this.compactionCheck = null;
        void this.reconcileCompactions();
      }
    });
    await this.compactionFlight;
  }

  /** Equivalent opens/reconnects share the whole snapshot/sync operation.
   * A consumer abort releases only its own interest in the shared fetch.
   */
  load(options: { signal?: AbortSignal; forceSnapshot?: boolean; invalidate?: boolean; discardCachedHistory?: boolean } = {}): Promise<ChatSnapshot | null> {
    this.assertCurrent();
    options.signal?.throwIfAborted();
    const forceSnapshot = options.forceSnapshot === true || options.discardCachedHistory === true;
    if (this.flight?.controller.signal.aborted) this.flight = null;
    // An invalidation is newer information, not just another consumer opening
    // the same view. Keep one trailing intent rather than another transport.
    if (options.invalidate) {
      this.reconciled = false;
      if (this.flight) this.flight.dirty = true;
    }
    if (this.flight && ((forceSnapshot && !this.flight.forceSnapshot)
      || (options.discardCachedHistory && !this.flight.discardCachedHistory))) {
      return this.join(this.flight, options.signal).catch(error => {
        if (options.signal?.aborted || !this.current) throw error;
      }).then(() => this.load(options));
    }
    if (!this.flight) {
      const controller = new AbortController();
      const flight: Flight<ChatSnapshot | null> = {
        controller, consumers: 0, forceSnapshot, discardCachedHistory: options.discardCachedHistory,
        promise: Promise.resolve(null),
      };
      this.flight = flight;
      flight.promise = withRequestDeadline(
        async signal => {
          let snapshot: ChatSnapshot | null = null;
          let forceSnapshot = flight.forceSnapshot === true;
          let discardCachedHistory = flight.discardCachedHistory === true;
          do {
            flight.dirty = false;
            this.reconciled = false;
            snapshot = await this.performLoad(signal, forceSnapshot, discardCachedHistory) ?? snapshot;
            forceSnapshot = false;
            discardCachedHistory = false;
            this.assertCurrent(signal);
            if (flight.dirty) await yieldBeforeProjection();
          } while (flight.dirty);
          this.reconciled = true;
          this.publishCursor();
          return snapshot;
        },
        { signal: AbortSignal.any([controller.signal, this.ownerSignal]), timeoutMs: 15_000 },
      ).catch(error => {
        if (this.current && !controller.signal.aborted) {
          this.error = error;
          this.phase = 'error';
        }
        throw error;
      }).finally(() => {
        if (this.flight === flight) this.flight = null;
        if (this.current && controller.signal.aborted && this.phase === 'loading') {
          this.phase = this.store.snapshot.syncStatus === 'ready' ? 'ready' : 'idle';
        }
        trim();
      });
    }
    return this.join(this.flight, options.signal).then(snapshot => {
      // An invalidation can join after the flight's dirty loop has settled but
      // before its promise is cleared. That newer intent still needs a load.
      if (options.invalidate && !this.reconciled) return this.load(options);
      return snapshot;
    });
  }

  private async join<T>(flight: Flight<T>, signal?: AbortSignal): Promise<T> {
    this.assertCurrent();
    signal = signal ? AbortSignal.any([signal, this.ownerSignal]) : this.ownerSignal;
    signal?.throwIfAborted();
    flight.consumers += 1;
    let released = false;
    const release = () => {
      if (released) return;
      released = true;
      flight.consumers -= 1;
      if (flight.consumers === 0) flight.controller.abort();
    };
    let listener: (() => void) | undefined;
    try {
      return await Promise.race([
        flight.promise,
        new Promise<never>((_, reject) => {
          if (!signal) return;
          listener = () => {
            release();
            reject(signal.reason ?? new DOMException('View closed', 'AbortError'));
          };
          signal.addEventListener('abort', listener, { once: true });
        }),
      ]);
    } finally {
      if (listener) signal?.removeEventListener('abort', listener);
      release();
    }
  }

  private async performLoad(signal: AbortSignal, forceSnapshot: boolean, discardCachedHistory = false): Promise<ChatSnapshot | null> {
    this.phase = 'loading';
    this.error = null;
    try {
      await this.hydrate();
      this.assertCurrent(signal);
      // A cached copy subscribes before its catch-up so no frame falls in between.
      this.publishCursor();
      if (!forceSnapshot && !this.revalidateHistoryStart && this.store.snapshot.cursor) {
        const seen = new Set<string>();
        for (let page = 0; page < MAX_SYNC_PAGES; page += 1) {
          const cursor = this.store.snapshot.cursor;
          if (!cursor || seen.has(cursor)) throw new Error('Timeline synchronization made no progress. Try again.');
          seen.add(cursor);
          const response = await this.api.sync(this.scope, cursor, { signal });
          this.assertCurrent(signal);
          const result = this.store.applySync(response);
          if (result.outcome === 'reset_required' || result.outcome === 'cursor_mismatch') break;
          if (this.store.snapshot.syncStatus !== 'ready') break;
          if (!response.has_more) {
            this.phase = 'ready';
            this.persist();
            void this.reconcileAdmissions(true);
            void this.reconcileCompactions(true);
            return null;
          }
          if (page === MAX_SYNC_PAGES - 1) throw new Error('Timeline synchronization page limit reached. Try again.');
        }
      }
      const watermark = this.store.refreshWatermark();
      const snapshot = await this.api.snapshot(this.scope, { signal, timeoutMs: 15_000 });
      await yieldBeforeProjection();
      this.assertCurrent(signal);
      if (discardCachedHistory && snapshot.scope?.key !== this.scope.key) throw new Error('Refresh scope changed');
      if (snapshot.conversation.has_message_history && snapshot.timeline.items.length === 0 && !snapshot.timeline.has_more_before) {
        throw new Error('Conversation history is temporarily unavailable. Try again.');
      }
      // Only canonical progress can supersede a required canonical base.
      // Runtime/local admissions use applySnapshot's independent merge rules.
      const applied = !discardCachedHistory && this.store.snapshot.cursor === null && watermark.cursor === null
        ? this.store.replaceFromSnapshotForCanonicalBootstrap(snapshot, watermark, true)
        : this.store.replaceFromSnapshotForRecovery(snapshot, watermark, discardCachedHistory);
      if (discardCachedHistory && !applied) throw new Error('History changed during refresh');
      if (applied) {
        this.replaceLineage();
        this.revalidateHistoryStart = false;
      }
      if (this.store.snapshot.syncStatus !== 'ready') {
        throw new Error('Timeline history changed during recovery. Try again.');
      }
      this.phase = 'ready';
      const persisted = this.persist();
      if (discardCachedHistory && await persisted === false) throw new Error('Could not save refreshed history');
      this.assertCurrent(signal);
      void this.reconcileAdmissions(true);
      void this.reconcileCompactions(true);
      return applied ? snapshot : null;
    } catch (error) {
      if (this.current && !signal.aborted) {
        this.error = error;
        this.phase = 'error';
      }
      throw error;
    }
  }

  /** An upward user action must cross event-only pages without needing another
   * scroll event at an already-reached top edge. DOM anchoring stays view-owned.
   */
  async olderVisible(before: string, signal?: AbortSignal): Promise<TimelineBackfillResponse | null> {
    const generation = this.lineageGeneration;
    const visibleIds = new Set(this.store.visibleItems.map(item => item.id));
    const seen = new Set<string>();
    let response: TimelineBackfillResponse | null = null;
    for (let page = 0; page < 8; page += 1) {
      if (seen.has(before)) break;
      seen.add(before);
      response = await this.older(before, signal);
      if (!response || generation !== this.lineageGeneration) return null;
      if (this.store.visibleItems.some(item => !visibleIds.has(item.id))) break;
      const state = this.store.snapshot;
      if (!state.hasMoreBefore || !state.beforeCursor) break;
      before = state.beforeCursor;
    }
    return response;
  }

  older(before: string, signal?: AbortSignal): Promise<TimelineBackfillResponse | null> {
    this.assertCurrent();
    signal?.throwIfAborted();
    const generation = this.lineageGeneration;
    const key = `${generation}\u0000${before}`;
    let flight = this.backfills.get(key);
    if (flight?.controller.signal.aborted) {
      this.backfills.delete(key);
      flight = undefined;
    }
    if (!flight) {
      const controller = new AbortController();
      flight = { controller, consumers: 0, promise: Promise.resolve(null) };
      const owned = flight;
      this.backfills.set(key, flight);
      flight.promise = this.api.timeline(this.scope, { before, signal: controller.signal }).then((response) => {
        this.assertCurrent(controller.signal);
        // Scope/projection version alone cannot fence a cursor-lineage reset.
        if (generation !== this.lineageGeneration) return null;
        const admitted = this.store.applyBackfill(response);
        if (admitted) this.persist();
        return admitted ? response : null;
      }).catch(async error => {
        this.assertCurrent(controller.signal);
        if (generation !== this.lineageGeneration) return null;
        if (!['projection_version_changed', 'cursor_expired', 'unsupported_cursor', 'cursor_invalid']
          .includes(asApiError(error).code)) throw error;
        // Recovery replaces the lineage and aborts its backfills, so its
        // lifetime belongs to the scope rather than this obsolete cursor.
        await this.load({ forceSnapshot: true });
        return null;
      }).finally(() => {
        if (this.backfills.get(key) === owned) this.backfills.delete(key);
        trim();
      });
    }
    return this.join(flight, signal);
  }
}

function trim(): void {
  for (const [key, controller] of registry) {
    if (registry.size <= RESIDENT_LIMIT) break;
    if (!controller.retained) {
      controller.invalidate();
      registry.delete(key);
    }
  }
}

export function clearTimelineMemory(): void {
  for (const controller of registry.values()) controller.invalidate();
  registry.clear();
}
offlineCache.onOwnerChange(clearTimelineMemory);

/**
 * Drops the timelines no view holds after saving them to the device cache, which repaints them when they open again.
 * A page in the background is what iOS discards first when it needs memory, largest first.
 */
export async function releaseIdleTimelines(): Promise<void> {
  await Promise.all([...registry].map(async ([key, controller]) => {
    if (controller.retained || !(await controller.savedForRelease())) return;
    // Only a still-hidden page drops it, and only if no view took it while the device cache was written.
    if (document.visibilityState !== 'hidden' || controller.retained || registry.get(key) !== controller) return;
    controller.invalidate();
    registry.delete(key);
  }));
}
if (typeof document !== 'undefined') {
  // After the windows that park while hidden have released their timelines (their unmount runs in a later task).
  const releaseLater = () => {
    setTimeout(() => { if (document.visibilityState === 'hidden') void releaseIdleTimelines(); }, 0);
  };
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') releaseLater(); });
  globalThis.addEventListener('pagehide', releaseLater);
}

export class TimelineProviderConflictError extends Error {
  constructor() {
    super('This timeline is open with another API provider. Close the other view and retry.');
    this.name = 'TimelineProviderConflictError';
  }
}

export function acquireTimeline(scope: TimelineScope, api: TimelineApi = chatV2Api): {
  controller: TimelineController; release: () => void;
} {
  const owner = offlineCache.currentOwner;
  const key = `${owner}\u0000${scope.key}`;
  // Anonymous synthetic fixtures are intentionally not resident account data.
  let controller = owner ? registry.get(key) : undefined;
  if (controller && !controller.usesProvider(api)) {
    if (controller.hasConsumers) throw new TimelineProviderConflictError();
    controller.invalidate();
    registry.delete(key);
    controller = undefined;
  }
  if (!controller) controller = new TimelineController({ ...scope }, owner, api);
  if (owner) {
    registry.delete(key);
    registry.set(key, controller);
  }
  controller.retain();
  trim();
  let released = false;
  return { controller, release: () => { if (!released) { released = true; controller.release(); } } };
}

/** Explicit user recovery, never an automatic owner-change retry. Validate the
 * exact canonical namespace under a bounded lease before acquiring fresh data.
 */
export async function recoverTimeline(
  scope: TimelineScope,
  api: TimelineApi = chatV2Api,
  signal?: AbortSignal,
  previousOwner?: string | null,
): Promise<ReturnType<typeof acquireTimeline>> {
  const coordination = documentCoordination();
  const lease = coordination.capture();
  const owner = offlineCache.currentOwner;
  return withRequestDeadline(async operationSignal => {
    await lease.validate();
    operationSignal.throwIfAborted();
    if (previousOwner !== undefined && owner !== previousOwner) {
      // A view's metadata/composer belongs to its original principal too.
      // A new account/server must reopen the surface, not rebind that state.
      throw new TimelineOwnershipError('The account or server changed. Reopen this view after verifying your session.');
    }
    if (!owner || owner !== offlineCache.currentOwner
      || owner !== coordination.storageName('offline-cache', lease)) {
      throw new TimelineOwnershipError();
    }
    return acquireTimeline(scope, api);
  }, { signal: signal ? AbortSignal.any([signal, lease.signal]) : lease.signal, timeoutMs: 15_000 });
}

export function peekTimeline(scope: TimelineScope): ChatV2ClientState | null {
  return registry.get(`${offlineCache.currentOwner}\u0000${scope.key}`)?.store.snapshot ?? null;
}

export function timelineResourceCounts(): { entries: number; retained: number } {
  return { entries: registry.size, retained: [...registry.values()].filter((entry) => entry.retained).length };
}
