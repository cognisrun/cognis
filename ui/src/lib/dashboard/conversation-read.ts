import type { Conversation } from '$lib/types/api';
import { hostAllowsObservation } from '$lib/native/host';

export interface DashboardConversationReadDependencies {
  markRead(conversationId: string): Promise<unknown>;
  optimisticRead(conversationId: string, readThrough: string | null): void;
  reconcile(): Promise<void>;
  isRetryable(error: unknown): boolean;
}

export interface ObservedConversationReadDependencies {
  markRead(conversationId: string): Promise<unknown>;
  optimisticRead(conversationId: string, readThrough: string | null): void;
  isObserved(conversationId: string): boolean;
  reconcile(): void;
}

export interface ObservedConversationVersion {
  conversationId: string;
  version: string;
  readThrough: string | null;
}

const MAX_MARK_READ_ATTEMPTS = 2;

/** The conversation as read through `readThrough`; every unread indicator applies a read the same way. */
export function withConversationRead<T extends { has_unread?: boolean | null; last_read_at?: string | null }>(
  conversation: T,
  readThrough: string | null,
): T {
  return { ...conversation, has_unread: false, ...(readThrough ? { last_read_at: readThrough } : {}) };
}

/**
 * The latest read per chat made from this page, shared by the chat page and the dashboards. A response or a
 * kept picture from before the read still says unread; it is shown as read up to this time.
 */
const knownReads = new Map<string, string>();

export function recordConversationRead(conversationId: string, readThrough: string | null | undefined): void {
  if (!readThrough) return;
  const known = knownReads.get(conversationId);
  if (!known || Date.parse(readThrough) > Date.parse(known)) knownReads.set(conversationId, readThrough);
}

/** A read the server did not store no longer hides the unread state. */
export function forgetConversationRead(conversationId: string): void {
  knownReads.delete(conversationId);
}

/** Forgets every read (logout): read state is personal. */
export function forgetConversationReads(): void {
  knownReads.clear();
}

/** The conversation with a read from this page applied; a message newer than that read stays unread. */
export function withKnownRead<T extends {
  conversation_id: string;
  has_unread?: boolean | null;
  last_message_at?: string | null;
  last_read_at?: string | null;
}>(conversation: T): T {
  const readThrough = knownReads.get(conversation.conversation_id);
  if (!readThrough || !conversation.last_message_at) return conversation;
  const readAt = Date.parse(readThrough);
  if (Date.parse(conversation.last_message_at) > readAt) return conversation;
  // Only a row from before the read changes: its read time also decides whether a session outcome was seen.
  if (!conversation.has_unread && conversation.last_read_at && Date.parse(conversation.last_read_at) >= readAt) {
    return conversation;
  }
  return withConversationRead(conversation, readThrough);
}

export class ObservedConversationReadTracker {
  private attemptedVersions = new Map<string, string>();
  private inFlight = new Map<string, Promise<void>>();
  private pending = new Map<string, ObservedConversationVersion>();
  private unsent = new Set<string>();

  constructor(private readonly dependencies: ObservedConversationReadDependencies) {}

  /** True while a read is owed to the server: the chat was out of sight, or the request failed. */
  owesRead(conversationId: string): boolean {
    return this.unsent.has(conversationId);
  }

  /** Opening a chat always reads it, also when the version known here was read before. */
  opened(observation: ObservedConversationVersion): Promise<void> | null {
    this.attemptedVersions.delete(observation.conversationId);
    return this.observe(observation);
  }

  observe(observation: ObservedConversationVersion): Promise<void> | null {
    if (!hostAllowsObservation() || !this.dependencies.isObserved(observation.conversationId)) {
      this.unsent.add(observation.conversationId);
      return null;
    }
    if (this.attemptedVersions.get(observation.conversationId) === observation.version) return null;

    const existing = this.inFlight.get(observation.conversationId);
    if (existing) {
      this.pending.set(observation.conversationId, observation);
      return existing;
    }

    this.attemptedVersions.set(observation.conversationId, observation.version);
    this.unsent.delete(observation.conversationId);
    recordConversationRead(observation.conversationId, observation.readThrough);
    this.dependencies.optimisticRead(observation.conversationId, observation.readThrough);
    const operation = this.dependencies.markRead(observation.conversationId)
      .then(
        () => undefined,
        () => {
          if (this.attemptedVersions.get(observation.conversationId) === observation.version) {
            this.attemptedVersions.delete(observation.conversationId);
          }
          this.unsent.add(observation.conversationId);
          forgetConversationRead(observation.conversationId);
          this.dependencies.reconcile();
        },
      )
      .finally(() => {
        if (this.inFlight.get(observation.conversationId) === operation) {
          this.inFlight.delete(observation.conversationId);
        }
        const pending = this.pending.get(observation.conversationId);
        this.pending.delete(observation.conversationId);
        if (
          pending
          && this.dependencies.isObserved(pending.conversationId)
          && this.attemptedVersions.get(pending.conversationId) !== pending.version
        ) {
          void this.observe(pending);
        }
      });
    this.inFlight.set(observation.conversationId, operation);
    return operation;
  }
}

export class DashboardConversationProjectionGate {
  private generation = 0;

  begin(): number {
    this.generation += 1;
    return this.generation;
  }

  invalidate(): void {
    this.generation += 1;
  }

  isCurrent(generation: number): boolean {
    return generation === this.generation;
  }
}

export class DashboardConversationReadTracker {
  private openConversationIds = new Set<string>();
  private loadedScopes = new Set<string>();
  private pendingInitialLoads = new Map<string, Conversation>();
  private attemptedUnreadVersions = new Map<string, string>();
  private inFlight = new Map<string, Promise<void>>();
  private pendingUnread = new Map<string, Conversation>();

  constructor(private readonly dependencies: DashboardConversationReadDependencies) {}

  open(conversationId: string): void {
    this.openConversationIds.add(conversationId);
    const pending = this.pendingInitialLoads.get(conversationId);
    if (!pending) return;
    this.pendingInitialLoads.delete(conversationId);
    void this.initialLoaded(pending);
  }

  suspend(conversationId: string): void {
    this.openConversationIds.delete(conversationId);
  }

  close(conversationId?: string): void {
    if (conversationId) {
      this.openConversationIds.delete(conversationId);
      this.loadedScopes.delete(`conversation:${conversationId}`);
      this.pendingInitialLoads.delete(conversationId);
      return;
    }
    this.openConversationIds.clear();
    this.loadedScopes.clear();
    this.pendingInitialLoads.clear();
  }

  /** The native window is in front again: read what loaded or arrived behind it. */
  resume(conversations: Conversation[]): void {
    if (!hostAllowsObservation()) return;
    for (const conversation of [...this.pendingInitialLoads.values()]) {
      if (!this.openConversationIds.has(conversation.conversation_id)) continue;
      this.pendingInitialLoads.delete(conversation.conversation_id);
      void this.initialLoaded(conversation);
    }
    void this.observe(conversations);
  }

  initialLoaded(conversation: Conversation): Promise<void> | null {
    if (!hostAllowsObservation() || !this.openConversationIds.has(conversation.conversation_id)) {
      this.pendingInitialLoads.set(conversation.conversation_id, conversation);
      return null;
    }
    const scopeKey = `conversation:${conversation.conversation_id}`;
    if (this.loadedScopes.has(scopeKey)) return null;
    this.loadedScopes.add(scopeKey);
    return this.markRead(conversation);
  }

  observe(conversations: Conversation[]): Promise<void> | null {
    if (!hostAllowsObservation()) return null;
    const unread = conversations.filter((conversation) => (
      this.openConversationIds.has(conversation.conversation_id)
      && this.loadedScopes.has(`conversation:${conversation.conversation_id}`)
      && conversation.has_unread
      && this.attemptedUnreadVersions.get(conversation.conversation_id) !== this.unreadVersion(conversation)
    ));
    if (unread.length === 0) return null;
    return Promise.all(unread.map((conversation) => this.markRead(conversation))).then(() => undefined);
  }

  private unreadVersion(conversation: Conversation): string {
    return conversation.last_message_at
      ?? conversation.updated_at
      ?? conversation.active_session_id
      ?? 'initial';
  }

  private markRead(conversation: Conversation): Promise<void> {
    const conversationId = conversation.conversation_id;
    const existing = this.inFlight.get(conversationId);
    if (existing) {
      this.pendingUnread.set(conversationId, conversation);
      return existing;
    }

    const version = this.unreadVersion(conversation);
    this.attemptedUnreadVersions.set(conversationId, version);
    recordConversationRead(conversationId, conversation.last_message_at);
    this.dependencies.optimisticRead(conversationId, conversation.last_message_at ?? null);
    const operation = this.runMarkRead(conversationId)
      .then((marked) => {
        // A failed read must stay retryable: the next observation of this version marks it again.
        if (!marked && this.attemptedUnreadVersions.get(conversationId) === version) {
          this.attemptedUnreadVersions.delete(conversationId);
        }
      })
      .finally(() => {
        if (this.inFlight.get(conversationId) === operation) {
          this.inFlight.delete(conversationId);
        }
        const pending = this.pendingUnread.get(conversationId);
        this.pendingUnread.delete(conversationId);
        if (
          pending
          && this.openConversationIds.has(pending.conversation_id)
          && this.unreadVersion(pending) !== version
        ) {
          void this.markRead(pending);
        }
      });
    this.inFlight.set(conversationId, operation);
    return operation;
  }

  private async runMarkRead(conversationId: string): Promise<boolean> {
    for (let attempt = 1; attempt <= MAX_MARK_READ_ATTEMPTS; attempt += 1) {
      try {
        await this.dependencies.markRead(conversationId);
        return true;
      } catch (error) {
        if (attempt < MAX_MARK_READ_ATTEMPTS && this.dependencies.isRetryable(error)) continue;
        forgetConversationRead(conversationId);
        await this.dependencies.reconcile();
        return false;
      }
    }
    return false;
  }
}
