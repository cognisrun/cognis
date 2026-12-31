import { untrack } from 'svelte';
import { api } from '$lib/api/client';
import { offlineCache } from '$lib/offline/cache';
import { DocumentDrafts } from '$lib/offline/document-drafts';
import { wsClient } from '$lib/ws/client';
import { getActivityOverviewEntry, requestActivityOverview } from '$lib/activityOverviewCache';
import { recordRuntimeForSession, type RuntimeBySession } from '$lib/agent-quick-switch';
import type { Agent, AttachmentRef, Conversation, ConversationContext, RuntimeSelection, Session } from '$lib/types/api';
import { chatV2Api } from './api';
import { conversationOrigin, type ConversationOrigin } from './conversation-origin';
import { dispatchChatComposerMessage } from './composer-dispatch';
import { createIndexedDbChatV2Outbox, createMemoryChatV2Outbox, type ChatV2Outbox, type OutboxEntry } from './outbox';
import { OutboxRetryScheduler } from './outbox-retry';
import { remoteAgent } from '$lib/chat/remote-agents';
import { drainConversationOutbox, updateFailedOutboxEntry, type FailedOutboxAction } from './outbox-send';
import { shouldAwaitCanonicalUserMessage } from './oversized-message';
import { PendingInteractions } from './pending-interactions.svelte';
import { acquireTimeline, TimelineOwnershipError, type TimelineController } from './timeline-controller.svelte';
import {
  conversationTimelineScope,
  type ActivityOverviewResponse,
  type CancelTurnV2Response,
  type ChatMode,
  type CommandV2Response,
  type ConversationSummary,
  type SendMessageV2Response,
  type TimelineScope,
  type WorkstreamRef,
} from './types';
import { composerTextForEntry, stashUnsentMessage } from './unsent-recovery';

const registry = new Map<string, ConversationController>();
/**
 * Retry delays of a failed access read: the composer waits for it, so a lost read must not end it. Opening a chat
 * posts `opened`/read marks, and any client mutation aborts in-flight coalesced metadata reads, this one included.
 */
const ACCESS_RETRY_BASE_MS = 250;
const ACCESS_RETRY_MAX_MS = 30_000;

function summaryOf(conversation: Conversation): ConversationSummary {
  return {
    conversation_id: conversation.conversation_id,
    title: conversation.title,
    agent_id: conversation.agent_id,
    agent_profile_id: conversation.agent_profile_id,
    project_id: conversation.project_id,
    status: conversation.status,
    active_session_id: conversation.active_session_id,
    last_message_at: conversation.last_message_at,
    remote_agent: conversation.remote_agent,
  };
}

/**
 * The one owner of a conversation's behaviour in this document, shared by
 * every view that shows it: the live summary, the runtime selection of the
 * active session, the caller's access and agent, the session lineage and the
 * send pipeline and the requests waiting for the user. Views own layout and
 * input only.
 */
export class ConversationController {
  readonly send: ConversationSend;
  private readonly rootTimeline: ReturnType<typeof acquireTimeline>;
  private readonly stopInvalidation: () => void;
  private readonly disposeEffects: () => void;
  private references = 0;
  /** Disposed, or invalidated with its account or document authority. A closed controller never acts. */
  closed = $state(false);
  private detail: ConversationSummary | null = $state.raw(null);
  /** The task or controlling conversation behind this one, from the same detail read. */
  private detailOrigin: ConversationOrigin | null = $state.raw(null);
  /** The channel context, from the same detail read; the sync stream does not carry it. */
  private detailContext: ConversationContext | null = $state.raw(null);
  /**
   * The work item that controls this conversation (agent work started from a document), from the same detail
   * read: its owner writes to the agent through the item, never to the conversation. Null for any other chat.
   */
  workItem: { id: string; closed: boolean } | null = $state.raw(null);
  private readOnly: boolean | null = $state(null);
  private detailRequested = false;
  /** Bumped after a failed detail read's backoff, so the read runs again while a view still shows the conversation. */
  private detailRetry = $state(0);
  private detailFailures = 0;
  private detailRetryTimer: ReturnType<typeof setTimeout> | null = null;
  private accessWatchers = $state(0);
  private agentRequested: string | null = null;
  /** The conversation's agent, read once a view shows the conversation; null until read or when unreadable. */
  agent: Agent | null = $state.raw(null);
  private runtimeBySession: RuntimeBySession = $state.raw({});
  private runtimeWatchers = $state(0);
  private runtimeReads = new Set<string>();
  private sawActiveTurn = false;
  private finishedTurns = 0;
  private lineageWatchers = $state(0);
  private rootSessionsRead: string | null = null;
  // Only the newest root-session read may apply; an older one can predate a session end.
  private rootSessionsRequest = 0;
  /** The conversation's root sessions, newest first; empty until read. */
  rootSessions: Session[] = $state.raw([]);
  private readonly pendingByTask = new Map<string, PendingInteractions>();
  /** The requests routed to this conversation: approvals, questions, gates, sign-in and credential requests. */
  readonly pending: PendingInteractions;

  constructor(readonly conversationId: string, readonly owner: string | null) {
    this.rootTimeline = acquireTimeline(conversationTimelineScope(conversationId));
    this.pending = new PendingInteractions({ conversationId });
    this.stopInvalidation = this.rootTimeline.controller.onInvalidated(() => this.invalidate());
    this.send = new ConversationSend(this);
    this.disposeEffects = $effect.root(() => {
      $effect(() => this.readDetailWhenNeeded());
      $effect(() => this.readAgentWhenShown());
      $effect(() => this.readRuntimeOnRevision());
      $effect(() => this.readRootSessionsOnRotation());
    });
  }

  get current(): boolean {
    return !this.closed && this.owner === offlineCache.currentOwner && this.rootTimeline.controller.current;
  }

  /** The conversation scope's timeline, which also carries the live summary. */
  get conversationTimeline(): TimelineController {
    return this.rootTimeline.controller;
  }

  get origin(): ConversationOrigin | null {
    return this.detailOrigin;
  }

  get context(): ConversationContext | null {
    return this.detailContext;
  }

  /** The live summary from the sync stream; a detail read only when the stream has none. */
  get summary(): ConversationSummary | null {
    const streamed = this.rootTimeline.controller.store.snapshot.conversation;
    return streamed?.conversation_id === this.conversationId ? streamed : this.detail;
  }

  /**
   * The caller may write to this conversation. The sync stream does not carry
   * access, so it is read once with the conversation's detail while a view
   * shows it. Until that read confirms it, views offer no composer and do not
   * send queued messages, so a shared reader never gets editing controls.
   */
  get editableForCaller(): boolean {
    return this.readOnly === false;
  }

  get turnActive(): boolean {
    return this.rootTimeline.controller.store.snapshot.runtime?.has_active_turn === true;
  }

  /** The runtime selection of the active session, when it has been read. */
  get runtime(): RuntimeSelection | null {
    const sessionId = this.summary?.active_session_id;
    return sessionId ? this.runtimeBySession[sessionId] ?? null : null;
  }

  /**
   * The requests of a task. A task's requests are routed to its source
   * conversation, so a task step's transcript reads them by task.
   */
  pendingForTask(taskId: string): PendingInteractions {
    let model = this.pendingByTask.get(taskId);
    if (!model) {
      model = new PendingInteractions({ taskId });
      this.pendingByTask.set(taskId, model);
    }
    return model;
  }

  /** A timeline of this conversation (the conversation itself or one of its sessions). */
  timeline(scope: TimelineScope): ReturnType<typeof acquireTimeline> {
    return acquireTimeline(scope);
  }

  /** Keep the active session's runtime selection current while a view shows it. */
  watchRuntime(): () => void {
    return this.watch('runtimeWatchers');
  }

  /** Keep the root session lineage current while a view needs it. */
  watchLineage(): () => void {
    return this.watch('lineageWatchers');
  }

  /** Read the root sessions again while watched: a session ended without rotating. */
  refreshLineage(): void {
    this.rootSessionsRead = null;
    this.readRootSessionsOnRotation();
  }

  /** Read the caller's access and the conversation's agent while a view shows the conversation. */
  watchAccess(): () => void {
    return this.watch('accessWatchers');
  }

  /** A command changed the runtime of the session that was active when it was sent. */
  applyRuntimeCommand(response: CommandV2Response, sessionId: string | null): void {
    const runtime = response.status === 'completed' ? response.data?.runtime_selection as RuntimeSelection | undefined : undefined;
    if (sessionId && runtime && typeof runtime.revision === 'number') this.recordRuntime(sessionId, runtime);
  }

  /** The activity overview of a scope through the shared cache: a fresh entry, or one shared request. */
  overview(scope: TimelineScope, options: { refresh?: boolean; signal?: AbortSignal } = {}): Promise<ActivityOverviewResponse> {
    const cached = options.refresh ? null : getActivityOverviewEntry(scope);
    if (cached?.state === 'fresh') return Promise.resolve(cached.value);
    return requestActivityOverview(scope, signal => chatV2Api.activityOverview(scope, { signal }), { signal: options.signal });
  }

  /** A workstream of a scope's tree: from the fresh cached overview, or one shared read when it is not there yet. */
  async workstream(scope: TimelineScope, match: (node: WorkstreamRef) => boolean): Promise<WorkstreamRef | undefined> {
    const cached = getActivityOverviewEntry(scope);
    const found = cached?.state === 'fresh' ? cached.value.workstreams.find(match) : undefined;
    return found ?? (await this.overview(scope, { refresh: true })).workstreams.find(match);
  }

  retain(): void {
    this.references += 1;
  }

  release(): void {
    this.references = Math.max(0, this.references - 1);
    this.disposeWhenUnused();
  }

  /** Dispose once no view holds the conversation and no send is pending. */
  disposeWhenUnused(): void {
    if (this.references === 0 && this.send.idle) this.close(true);
  }

  invalidate(): void {
    this.close(false);
  }

  private close(current: boolean): void {
    if (this.closed) return;
    this.closed = true;
    const key = `${this.owner}\u0000${this.conversationId}`;
    if (registry.get(key) === this) registry.delete(key);
    this.send.close(current);
    if (this.detailRetryTimer) clearTimeout(this.detailRetryTimer);
    this.detailRetryTimer = null;
    this.pending.dispose();
    for (const model of this.pendingByTask.values()) model.dispose();
    this.pendingByTask.clear();
    this.disposeEffects();
    this.stopInvalidation();
    this.rootTimeline.release();
  }

  private watch(field: 'runtimeWatchers' | 'lineageWatchers' | 'accessWatchers'): () => void {
    // Views register from their own effects; the count must not become their dependency.
    untrack(() => { this[field] += 1; });
    let watching = true;
    return () => {
      if (!watching) return;
      watching = false;
      untrack(() => { this[field] -= 1; });
    };
  }

  private recordRuntime(sessionId: string, selection: RuntimeSelection): void {
    this.runtimeBySession = recordRuntimeForSession(this.runtimeBySession, sessionId, selection);
  }

  /** Once: for the caller's access while a view shows the conversation, or as the summary when the stream has none. */
  private readDetailWhenNeeded(): void {
    void this.detailRetry;
    if (this.accessWatchers === 0) {
      if (this.runtimeWatchers === 0 && this.lineageWatchers === 0) return;
      const timeline = this.rootTimeline.controller;
      if (this.summary || (timeline.phase !== 'error' && timeline.phase !== 'ready')) return;
    }
    // Session logs can open before their step names a conversation.
    if (!this.conversationId) return;
    untrack(() => {
      if (this.detailRequested) return;
      this.detailRequested = true;
      // The state snapshot names the task a task chat belongs to; the header links back to it.
      void api.conversations.detail(this.conversationId, { includeState: true }).then((detail) => {
        if (!this.current) return;
        this.detailFailures = 0;
        this.detail = summaryOf(detail);
        this.detailOrigin = conversationOrigin(detail);
        this.detailContext = detail.context ?? null;
        const workItemId = detail.managed_agent?.work_item_id;
        this.workItem = workItemId
          ? { id: workItemId, closed: detail.managed_agent?.conversation_state === 'closed' } : null;
        this.readOnly = Boolean(detail.is_readonly_for_caller);
      }).catch(() => {
        // Access stays unknown, and views offer no composer until it is confirmed: read again after a backoff
        // (a phone resuming from the background or a slow network fails the first read) for as long as it is needed.
        this.detailRequested = false;
        if (this.closed || this.detailRetryTimer) return;
        const delay = Math.min(ACCESS_RETRY_MAX_MS, ACCESS_RETRY_BASE_MS * 2 ** this.detailFailures);
        this.detailFailures += 1;
        this.detailRetryTimer = setTimeout(() => {
          this.detailRetryTimer = null;
          if (!this.closed) this.detailRetry += 1;
        }, delay);
      });
    });
  }

  private readAgentWhenShown(): void {
    const agentId = this.summary?.agent_id;
    if (this.accessWatchers === 0 || !agentId) return;
    const remote = this.summary?.remote_agent;
    if (remote) {
      // It works on another instance: the chat knows everything about it that there is to know here.
      untrack(() => { if (this.agent?.agent_id !== remote.agent_id) this.agent = remoteAgent(remote); });
      return;
    }
    untrack(() => {
      if (this.agentRequested === agentId) return;
      this.agentRequested = agentId;
      void api.agents.detail(agentId).then((agent) => {
        if (this.current && this.agentRequested === agentId) this.agent = agent;
      }).catch(() => {
        // Without the agent the chat still works; only the profile switcher and agent identity are absent.
        if (this.agentRequested === agentId) this.agentRequested = null;
      });
    });
  }

  /**
   * One read per session revision: a rotation, a pin change, a running turn
   * that finished, or new canonical history while idle (an agent can switch
   * profile during a turn: one seen running may finish by updating its newest
   * row in place, one never seen running shows up only as new history). Not
   * while a turn runs or the timeline is still catching up.
   */
  private readRuntimeOnRevision(): void {
    if (this.runtimeWatchers === 0) return;
    if (this.turnActive) {
      this.sawActiveTurn = true;
      return;
    }
    if (this.sawActiveTurn) {
      this.sawActiveTurn = false;
      this.finishedTurns += 1;
    }
    const timeline = this.rootTimeline.controller;
    const summary = this.summary;
    const sessionId = summary?.active_session_id ?? null;
    const pinned = summary?.agent_profile_id ?? null;
    if (!sessionId || timeline.phase === 'loading') return;
    const newestRow = timeline.store.snapshot.timelineItems.at(-1)?.id ?? null;
    const revision = JSON.stringify([sessionId, pinned, newestRow, this.finishedTurns]);
    if (this.runtimeReads.has(revision)) return;
    this.runtimeReads.add(revision);
    untrack(() => {
      void api.sessions.intarisDetail(sessionId).then((detail) => {
        if (this.current && detail.runtime_selection) this.recordRuntime(sessionId, detail.runtime_selection);
      }).catch(() => {
        // Best-effort indicator; the next revision reads again.
        this.runtimeReads.delete(revision);
      });
    });
  }

  private readRootSessionsOnRotation(): void {
    // Session logs can open before their step names a conversation.
    if (this.lineageWatchers === 0 || !this.conversationId) return;
    const activeSessionId = this.summary?.active_session_id ?? '';
    if (this.rootSessionsRead === activeSessionId) return;
    this.rootSessionsRead = activeSessionId;
    const request = ++this.rootSessionsRequest;
    untrack(() => {
      void api.conversations.sessions(this.conversationId, { rootOnly: true, limit: 200, order: 'desc' }).then((sessions) => {
        if (this.current && request === this.rootSessionsRequest) this.rootSessions = sessions;
      }).catch(() => {
        if (request === this.rootSessionsRequest) this.rootSessionsRead = null;
      });
    });
  }
}

/**
 * The conversation's send pipeline: one durable outbox drain with its retry
 * schedule, optimistic staging and admission reconciliation. It outlives the
 * views that queued a message, so closing or parking a view never waits on a
 * send. The view keeps the composer input and its submission boundary.
 */
export class ConversationSend {
  notice = $state('');
  error = $state('');
  profileBusy = $state(false);
  stopping = $state(false);
  private readonly retry = new OutboxRetryScheduler();
  private readonly admittedListeners = new Set<(entry: OutboxEntry) => void | Promise<void>>();
  private readonly failedListeners = new Set<(entry: OutboxEntry, retryable: boolean, error: unknown) => void>();
  private stops: (() => void)[] = [];
  /** Messages queued by `submit`, settled by the drain (admitted or failed) or by close. */
  private readonly submissions = new Map<string, { admitted: () => void; failed: (error: unknown) => void }>();
  private draining = false;
  private drainAgain = false;
  private inFlightTxnId: string | null = null;
  private closed = false;
  private durableOutbox: ChatV2Outbox | null = null;

  constructor(private readonly conversation: ConversationController) {}

  /** Opened on first use: read-only views never touch the outbox. */
  get outbox(): ChatV2Outbox {
    this.durableOutbox ??= typeof indexedDB === 'undefined' ? createMemoryChatV2Outbox() : createIndexedDbChatV2Outbox();
    return this.durableOutbox;
  }

  private get conversationId(): string {
    return this.conversation.conversationId;
  }

  private get usable(): boolean {
    return !this.closed && this.conversation.current;
  }

  /** No drain runs and no retry is scheduled. */
  get idle(): boolean {
    return !this.draining && !this.retry.pending(this.conversationId);
  }

  /** Called after each admitted message, for hosts that refresh their chrome. */
  onAdmitted(listener: (entry: OutboxEntry) => void | Promise<void>): () => void {
    this.admittedListeners.add(listener);
    return () => { this.admittedListeners.delete(listener); };
  }

  /** Called after each failed admission (the row is already marked), for hosts that report it. */
  onFailed(listener: (entry: OutboxEntry, retryable: boolean, error: unknown) => void): () => void {
    this.failedListeners.add(listener);
    return () => { this.failedListeners.delete(listener); };
  }

  /**
   * Show a queued message right away, before its admission. The server stores
   * an oversized message as an attachment, so its row waits for canonical history.
   */
  stage(input: { content: string; attachments?: AttachmentRef[]; clientMessageId: string; chatMode?: ChatMode }): void {
    if (this.usable && !shouldAwaitCanonicalUserMessage(input.content)) {
      this.conversation.conversationTimeline.store.addOptimisticUser(input);
    }
  }

  clearStatus(): void {
    this.notice = '';
    this.error = '';
  }

  /** Show messages still queued from an earlier view, then send them. */
  async resume(): Promise<void> {
    await this.show();
    void this.requestDrain();
  }

  /** Show messages still queued from an earlier view or tab (sent offline or before a reload) without sending them. */
  async show(): Promise<void> {
    if (!this.usable) return;
    try {
      // A preparing reservation was never confirmed; its input is still in the composer.
      const entries = (await this.outbox.list(this.conversationId))
        .filter(entry => entry.status !== 'acked' && entry.status !== 'preparing')
        .sort((left, right) => left.created_at.localeCompare(right.created_at));
      if (!this.usable) return;
      const store = this.conversation.conversationTimeline.store;
      for (const entry of entries) {
        const failed = entry.status === 'failed' || entry.retryable === false;
        // Like `stage`: a pending oversized message waits for canonical history; a failed one shows its row.
        if (!failed && shouldAwaitCanonicalUserMessage(entry.content)) continue;
        if (!store.visibleItems.some(item => item.kind === 'message' && item.client_message_id === entry.client_message_id)) {
          store.addOptimisticUser({
            content: entry.content, attachments: entry.attachments ?? [],
            clientMessageId: entry.client_message_id, chatMode: entry.chat_mode ?? undefined,
          });
        }
        // The entry's attachments carry their failures, for "Send without failed".
        if (failed) store.markOptimisticUserFailed(entry.client_message_id, entry.attachments);
      }
    } catch {
      // Outbox unreadable; the next drain reports nothing and retries on the next trigger.
    }
  }

  /**
   * Send this conversation's queued messages in order. Serialized: a request
   * while a drain runs schedules one more pass. Transient failures schedule a
   * backoff retry; reconnect and coming online drain again.
   */
  async requestDrain(): Promise<void> {
    if (!this.usable) return;
    this.listen();
    if (this.draining) {
      this.drainAgain = true;
      return;
    }
    this.draining = true;
    try {
      do {
        this.drainAgain = false;
        await this.drainOnce();
      } while (this.drainAgain && this.usable);
    } finally {
      this.draining = false;
      this.conversation.disposeWhenUnused();
    }
  }

  /** Retry, discard or trim a failed message from its timeline row. */
  async changeFailed(clientMessageId: string, action: FailedOutboxAction): Promise<void> {
    if (!this.usable) return;
    const entry = (await this.outbox.list(this.conversationId))
      .find(candidate => candidate.client_message_id === clientMessageId);
    if (!entry || !this.usable) return;
    if (!await updateFailedOutboxEntry(this.outbox, entry, action) || !this.usable) return;
    if (action === 'discard') {
      const timeline = this.conversation.conversationTimeline;
      timeline.store.discardFailedUserMessage(clientMessageId);
      await timeline.persist();
    } else {
      await this.requestDrain();
    }
  }

  /** Switch the profile of the active session. Returns the command response. */
  async selectProfile(profileId: string): Promise<CommandV2Response | null> {
    if (this.profileBusy || !this.usable) return null;
    const sessionId = this.conversation.summary?.active_session_id ?? null;
    this.profileBusy = true;
    try {
      const result = await dispatchChatComposerMessage(
        { conversationId: this.conversationId, content: `/profile ${profileId}` }, { outbox: this.outbox });
      if (result.kind !== 'command') return null;
      this.conversation.applyRuntimeCommand(result.response, sessionId);
      return result.response;
    } finally {
      this.profileBusy = false;
    }
  }

  /**
   * Queue a plain message behind the conversation's earlier ones and resolve
   * with its client message id once it is admitted; reject when its admission
   * fails (a transient failure stays queued and is sent later). For callers
   * that wait on the admission itself, such as voice conversation.
   */
  async submit(content: string, chatMode?: ChatMode): Promise<string> {
    if (!this.usable) throw new TimelineOwnershipError();
    const clientMessageId = crypto.randomUUID();
    const timestamp = new Date().toISOString();
    const settled = new Promise<string>((resolve, reject) => {
      this.submissions.set(clientMessageId, { admitted: () => resolve(clientMessageId), failed: reject });
    });
    try {
      await this.outbox.put({
        client_txn_id: clientMessageId, client_message_id: clientMessageId, conversation_id: this.conversationId,
        content, attachments: [], chat_mode: chatMode, status: 'pending', created_at: timestamp, updated_at: timestamp,
      });
    } catch (caught) {
      this.submissions.delete(clientMessageId);
      throw caught;
    }
    void this.requestDrain();
    return settled;
  }

  /** Stop the active turn; null when a stop is already in flight. */
  async stop(): Promise<CancelTurnV2Response | null> {
    if (this.stopping || !this.usable) return null;
    this.stopping = true;
    try {
      const response = await chatV2Api.cancelTurn(this.conversationId, { client_txn_id: crypto.randomUUID() });
      const timeline = this.conversation.conversationTimeline;
      if (this.usable && timeline.store.snapshot.conversationId === this.conversationId) timeline.store.applyCancel(response);
      return response;
    } finally {
      this.stopping = false;
    }
  }

  close(current: boolean): void {
    if (this.closed) return;
    this.closed = true;
    for (const stop of this.stops.splice(0)) stop();
    this.retry.cancelAll();
    this.admittedListeners.clear();
    this.failedListeners.clear();
    for (const submission of this.submissions.values()) submission.failed(new TimelineOwnershipError());
    this.submissions.clear();
    // An in-memory outbox dies with its owner: unsent messages go back to their
    // conversation's draft, except the one a drain is sending right now.
    const outbox = this.durableOutbox;
    if (!current || !outbox || outbox.isDurable()) return;
    const inFlight = this.inFlightTxnId;
    const drafts = new DocumentDrafts();
    void outbox.list(this.conversationId).then(entries => Promise.all(entries
      .filter(entry => entry.client_txn_id !== inFlight && entry.status !== 'acked')
      .map(async (entry) => {
        // Keep an immutable feedback packet out of the editable draft.
        if (!entry.feedback) {
          await stashUnsentMessage(entry.conversation_id, composerTextForEntry(entry), entry.attachments ?? [], drafts);
        }
        await outbox.delete(entry.client_txn_id);
      }))).catch(() => undefined);
  }

  private listen(): void {
    if (this.stops.length) return;
    const drain = () => { void this.requestDrain(); };
    if (typeof window !== 'undefined') {
      window.addEventListener('online', drain);
      this.stops.push(() => window.removeEventListener('online', drain));
    }
    this.stops.push(wsClient.subscribe((event: { type?: string }) => {
      if (event.type === 'reconnected') drain();
    }));
  }

  private async drainOnce(): Promise<void> {
    const conversationId = this.conversationId;
    this.retry.cancel(conversationId);
    try {
      const result = await drainConversationOutbox({
        outbox: this.outbox,
        conversationId,
        isCurrent: () => this.usable,
        onAdmitted: async (entry, dispatched) => {
          if (dispatched.kind === 'message') await this.reconcileAdmission(dispatched.response);
          this.notice = '';
          this.settleSubmission(entry, null);
          for (const listener of [...this.admittedListeners]) void listener(entry);
        },
        onFailed: (entry, caught, retryable) => this.projectFailure(entry, caught, retryable),
        onInFlight: (entry) => { this.inFlightTxnId = entry?.client_txn_id ?? null; },
      });
      if (result.retryRemaining && this.usable) {
        this.retry.schedule(conversationId, () => { void this.requestDrain(); });
      } else {
        this.retry.reset(conversationId);
      }
    } catch {
      // Outbox unreadable; the next trigger (online, reconnect, reopen) retries.
    }
  }

  private async reconcileAdmission(response: SendMessageV2Response): Promise<void> {
    const timeline = this.conversation.conversationTimeline;
    if (!timeline.current) return;
    timeline.store.applySend(response);
    await timeline.reconcile();
  }

  private async projectFailure(entry: OutboxEntry, caught: unknown, retryable: boolean): Promise<void> {
    const latest = await this.outbox.get(entry.client_txn_id).catch(() => null);
    if (!this.usable) return;
    const store = this.conversation.conversationTimeline.store;
    // A message not staged before its admission (an oversized one) gets its row now, so the failure shows.
    if (!store.visibleItems.some(item => item.kind === 'message' && item.client_message_id === entry.client_message_id)) {
      store.addOptimisticUser({
        content: entry.content, attachments: latest?.attachments ?? entry.attachments ?? [],
        clientMessageId: entry.client_message_id, chatMode: entry.chat_mode ?? undefined,
      });
    }
    store.markOptimisticUserFailed(entry.client_message_id, latest?.attachments);
    if (retryable) {
      this.error = '';
      this.notice = 'Message saved. It will be sent automatically when the connection recovers.';
    } else {
      // Retain queued/unknown outcomes under the original txn. Copying this
      // content back into a composer would manufacture a second admission.
      this.notice = '';
      this.error = caught instanceof Error ? caught.message : 'Could not send the message.';
    }
    this.settleSubmission(entry, caught);
    for (const listener of [...this.failedListeners]) listener(entry, retryable, caught);
  }

  private settleSubmission(entry: OutboxEntry, error: unknown): void {
    const submission = this.submissions.get(entry.client_message_id);
    if (!submission) return;
    this.submissions.delete(entry.client_message_id);
    if (error === null) submission.admitted();
    else submission.failed(error);
  }
}

/**
 * One controller per account and conversation, shared by every view that shows
 * it. An owner change or revoked document authority invalidates the conversation's
 * timeline, which invalidates this controller with it.
 */
export function acquireConversation(conversationId: string): { controller: ConversationController; release: () => void } {
  const owner = offlineCache.currentOwner;
  const key = `${owner}\u0000${conversationId}`;
  // Anonymous synthetic fixtures are not resident account data.
  let controller = owner ? registry.get(key) : undefined;
  if (controller && !controller.current) {
    controller.invalidate();
    controller = undefined;
  }
  if (!controller) {
    controller = new ConversationController(conversationId, owner);
    if (owner) registry.set(key, controller);
  }
  const acquired = controller;
  acquired.retain();
  let released = false;
  return { controller: acquired, release: () => { if (!released) { released = true; acquired.release(); } } };
}

/**
 * A view's hold on the controller of the conversation it shows, for the
 * view's lifetime. Call during component initialisation. It follows the
 * conversation id; `recover()` rebinds after the view's timeline recovered
 * explicitly (same account, validated) from an invalidation that closed the
 * controller. An owner change is never recovered here.
 */
export function holdConversation(conversationId: () => string): {
  readonly controller: ConversationController;
  recover(): void;
} {
  let lease = acquireConversation(untrack(conversationId));
  let controller = $state.raw(lease.controller);
  const rebind = (id: string) => {
    const next = acquireConversation(id);
    lease.release();
    lease = next;
    controller = next.controller;
  };
  $effect.pre(() => {
    const id = conversationId();
    untrack(() => { if (id !== controller.conversationId) rebind(id); });
  });
  $effect(() => () => lease.release());
  return {
    get controller() { return controller; },
    recover() {
      if (controller.closed && controller.owner === offlineCache.currentOwner) rebind(controller.conversationId);
    },
  };
}
