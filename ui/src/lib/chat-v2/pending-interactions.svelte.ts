import { SvelteSet } from 'svelte/reactivity';
import { api, asApiError } from '$lib/api/client';
import { wsClient, wsState } from '$lib/ws/client';
import type { Notification } from '$lib/types/api';

/** What the pending requests are read by: a conversation, or a task (whose requests are routed to its source conversation). */
export interface PendingQuery {
  conversationId?: string | null;
  taskId?: string | null;
}

type ResolvePayload = Parameters<typeof api.notifications.resolve>[1];

const INTERACTION_EVENTS = new Set([
  'escalation',
  'escalation_resolved',
  'workflow_gate',
  'workflow_gate_resolved',
  'workflow_step_question',
  'workflow_step_question_resolved',
  'auth_challenge',
  'auth_challenge_resolved',
  'credential_request',
  'credential_request_resolved',
]);
const STATE_EVENTS = new Set(['conversation_state_delta', 'conversation_runtime_snapshot', 'sidebar_conversation_upsert']);

/**
 * Decisions in flight, across every model: one request is listed by a
 * conversation and by its task, and must not be decided twice meanwhile.
 */
const resolving = new SvelteSet<string>();
/** Requests this page decided; the timeline can still name one until its next frame arrives. */
const decided = new Set<string>();

/**
 * Send one decision unless some view is already deciding the same request.
 * False when it is; a failed decision throws. Every form that decides a
 * request goes through here, with or without a model.
 */
export async function decidePending(notificationId: string, payload: ResolvePayload): Promise<boolean> {
  if (resolving.has(notificationId)) return false;
  resolving.add(notificationId);
  try {
    await api.notifications.resolve(notificationId, payload);
    decided.add(notificationId);
    return true;
  } finally {
    resolving.delete(notificationId);
  }
}

interface InteractionEvent {
  type?: string;
  conversation_id?: unknown;
  task_id?: unknown;
  managed_origin_conversation_id?: unknown;
  payload?: unknown;
  reason?: string;
  notification_id?: string;
}

/**
 * The one model of the requests that wait for the user: approvals, questions,
 * gates, sign-in challenges and credential requests. Every surface that shows
 * them reads this model (the conversation controller owns the conversation's),
 * so a request is read, kept live and resolved in one place. A model reads
 * and listens only while at least one view watches it, and forgets its items
 * when the last view leaves.
 */
export class PendingInteractions {
  /** Requests read from the server, newest first; a view decides which of them it shows. */
  items = $state.raw<Notification[]>([]);
  loading = $state(true);
  error = $state('');

  private watchers = 0;
  private generation = 0;
  private refreshTimer: ReturnType<typeof setTimeout> | null = null;
  private readController: AbortController | null = null;
  private stops: (() => void)[] = [];
  private connectionInitialized = false;
  private wasConnected = false;

  constructor(readonly query: PendingQuery) {}

  /** Whether this request is being decided, by any view. */
  isBusy(notificationId: string): boolean {
    return resolving.has(notificationId);
  }

  private get enabled(): boolean {
    return Boolean(this.query.taskId || this.query.conversationId);
  }

  /** Read and keep current while a view shows the requests. Returns the view's release. */
  watch(): () => void {
    this.watchers += 1;
    if (this.watchers === 1) this.start();
    let watching = true;
    return () => {
      if (!watching) return;
      watching = false;
      this.watchers -= 1;
      if (this.watchers === 0) this.stop();
    };
  }

  async refresh(): Promise<void> {
    if (this.watchers === 0 || !this.enabled) return;
    const generation = ++this.generation;
    this.readController?.abort();
    const controller = new AbortController();
    this.readController = controller;
    try {
      const { taskId, conversationId } = this.query;
      const next = taskId
        ? await api.notifications.list(null, { signal: controller.signal, taskId })
        : await api.notifications.list(conversationId, { signal: controller.signal });
      if (generation !== this.generation) return;
      this.items = next;
      this.error = '';
    } catch (caught) {
      if (controller.signal.aborted || generation !== this.generation) return;
      this.error = asApiError(caught).message;
    } finally {
      if (this.readController === controller) this.readController = null;
      if (generation === this.generation) this.loading = false;
    }
  }

  /** Resolve one request; false when it is already being decided or the decision failed (the error is shown). */
  async resolve(notification: Notification, payload: ResolvePayload): Promise<boolean> {
    this.error = '';
    let decided: boolean;
    try {
      decided = await decidePending(notification.notification_id, payload);
    } catch (caught) {
      this.error = asApiError(caught).message;
      return false;
    }
    if (!decided) return false;
    this.items = this.items.filter((item) => item.notification_id !== notification.notification_id);
    await this.refresh();
    return true;
  }

  /**
   * The question a typed message answers: the conversation refuses new messages while one of its own
   * questions waits. The oldest one listed here, else the one the timeline's waiting tool call names
   * (this list can lag behind the timeline). Never one already decided here, and never a sign-in
   * challenge: its code is a secret and goes only through the pending panel, never the drafted composer.
   */
  textReplyTarget(waitingNotificationId: string | null): string | null {
    const conversationId = this.query.conversationId;
    const listed = this.items
      .filter((item) => item.status === 'pending'
        && item.conversation_id === conversationId
        && item.notification_type === 'step_question'
        && !decided.has(item.notification_id))
      .sort((a, b) => (Date.parse(a.created_at ?? '') || 0) - (Date.parse(b.created_at ?? '') || 0));
    if (listed[0]) return listed[0].notification_id;
    if (!waitingNotificationId || decided.has(waitingNotificationId)) return null;
    // The timeline names a sign-in challenge too; leave it to the panel.
    const known = this.items.find((item) => item.notification_id === waitingNotificationId);
    return known && known.notification_type !== 'step_question' ? null : waitingNotificationId;
  }

  /** Answer a question with typed text; false when it is already being decided. A failed answer throws. */
  async replyWithText(notificationId: string, text: string): Promise<boolean> {
    const decided = await decidePending(notificationId, { decision: 'continue', response: text });
    if (!decided) return false;
    this.items = this.items.filter((item) => item.notification_id !== notificationId);
    await this.refresh();
    return true;
  }

  dispose(): void {
    this.watchers = 0;
    this.stop();
  }

  private start(): void {
    this.loading = true;
    this.items = [];
    this.error = '';
    if (!this.enabled) {
      this.loading = false;
      return;
    }
    this.stops.push(wsClient.subscribe((event) => this.onEvent(event as InteractionEvent)));
    this.stops.push(wsState.subscribe((state) => {
      const connected = state.status === 'connected';
      if (this.connectionInitialized && connected && !this.wasConnected) this.scheduleRefresh();
      this.wasConnected = connected;
      this.connectionInitialized = true;
    }));
    if (typeof window !== 'undefined') {
      const refreshVisible = () => { if (document.visibilityState === 'visible') this.scheduleRefresh(); };
      window.addEventListener('focus', refreshVisible);
      document.addEventListener('visibilitychange', refreshVisible);
      this.stops.push(() => {
        window.removeEventListener('focus', refreshVisible);
        document.removeEventListener('visibilitychange', refreshVisible);
      });
    }
    void this.refresh();
  }

  private stop(): void {
    this.generation += 1;
    this.readController?.abort();
    this.readController = null;
    if (this.refreshTimer !== null) clearTimeout(this.refreshTimer);
    this.refreshTimer = null;
    for (const stop of this.stops.splice(0)) stop();
    this.connectionInitialized = false;
    this.wasConnected = false;
    this.items = [];
    this.loading = true;
  }

  private scheduleRefresh(): void {
    if (this.refreshTimer !== null) clearTimeout(this.refreshTimer);
    this.refreshTimer = setTimeout(() => {
      this.refreshTimer = null;
      void this.refresh();
    }, 50);
  }

  private matches(event: InteractionEvent): boolean {
    const { taskId, conversationId } = this.query;
    if (taskId) return event.task_id === taskId;
    if (event.conversation_id === conversationId) return true;
    if (event.managed_origin_conversation_id === conversationId) return true;
    if (!event.payload || typeof event.payload !== 'object' || Array.isArray(event.payload)) return false;
    return (event.payload as Record<string, unknown>).managed_origin_conversation_id === conversationId;
  }

  private onEvent(event: InteractionEvent): void {
    if (!event.type || !this.matches(event)) return;
    if (INTERACTION_EVENTS.has(event.type)) {
      if (event.type.endsWith('_resolved') && event.notification_id) {
        // Retire reads taken before the decision; they cannot resurrect its form.
        this.generation += 1;
        this.readController?.abort();
        this.items = this.items.filter((item) => item.notification_id !== event.notification_id);
      }
      this.scheduleRefresh();
    } else if (STATE_EVENTS.has(event.type)
      || (event.type === 'scope_invalidated' && event.reason === 'notification_state_changed')) {
      this.scheduleRefresh();
    }
  }
}
