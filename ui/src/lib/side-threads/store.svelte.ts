import { wsClient } from '$lib/ws/client';
import { openMiniChat } from '$lib/chat/mini-chat';
import { sideThreadApi, type SideThreadApi } from './api';
import type { CreateExplainRequest, SideThread, SideThreadUpdatedEvent } from './types';

interface Realtime {
  subscribe(listener: (event: { type: string }) => void): () => void;
  state: { subscribe(run: (value: { status: string }) => void): () => void };
}

/** Where focus returns when a side thread's mini chat closes. */
type FocusTarget = () => HTMLElement | null;

/**
 * Side threads of the open conversation, private to the requester: the list
 * and where each Explain thread is anchored. A thread's transcript, its
 * streaming answer and its follow-ups belong to the mini chat that shows it.
 */
export class SideThreadStore {
  threads = $state<Record<string, SideThread>>({});
  /** Selected text per Explain thread; the thread itself carries only offsets. */
  quotes = $state<Record<string, string>>({});
  /** Explain is offered only where the user may start side threads. */
  enabled = $state(false);
  /** Bumped when a mark registers or drops its geometry, so an open mini chat can re-anchor. */
  markRevision = $state(0);

  private geometry = new Map<string, () => DOMRect[]>();
  private conversationId: string | null = null;
  private generation = 0;
  private unsubscribers: Array<() => void> = [];
  private wasConnected = true;

  constructor(private readonly api: SideThreadApi = sideThreadApi, private readonly realtime: Realtime = wsClient as unknown as Realtime) {}

  get currentConversationId(): string | null { return this.conversationId; }

  /** Follow a conversation. Switching conversations drops every thread of the previous one. */
  bind(conversationId: string | null, enabled: boolean): void {
    this.enabled = enabled && conversationId !== null;
    if (conversationId === this.conversationId) return;
    this.conversationId = conversationId;
    this.generation += 1;
    this.threads = {};
    this.quotes = {};
    this.connect();
    if (conversationId) void this.load();
  }

  dispose(): void {
    this.generation += 1;
    for (const stop of this.unsubscribers) stop();
    this.unsubscribers = [];
  }

  private connect(): void {
    if (this.unsubscribers.length) return;
    this.unsubscribers.push(
      this.realtime.subscribe((event) => {
        const { thread } = event as Partial<SideThreadUpdatedEvent>;
        if (event.type === 'side_thread_updated' && thread) this.upsert(thread);
      }),
      this.realtime.state.subscribe((value) => {
        const connected = value.status === 'connected';
        // Updates sent while the socket was down are not replayed; reread the list.
        if (connected && !this.wasConnected && this.conversationId) void this.load();
        this.wasConnected = connected;
      })
    );
  }

  private async load(): Promise<void> {
    const generation = this.generation;
    const conversationId = this.conversationId;
    if (!conversationId) return;
    let threads: SideThread[];
    try {
      threads = await this.api.listSideThreads(conversationId);
    } catch (error) {
      // Fire-and-forget callers: a failed list keeps the current threads; the
      // next reconnect rereads it.
      console.warn('Failed to load side threads', error);
      return;
    }
    if (generation !== this.generation) return;
    for (const thread of threads) this.upsert(thread);
  }

  /** Apply a server snapshot; an older snapshot never overwrites a newer one. */
  upsert(thread: SideThread): void {
    if (thread.conversation_id !== this.conversationId) return;
    const previous = this.threads[thread.thread_id];
    if (previous && Date.parse(previous.updated_at) > Date.parse(thread.updated_at)) return;
    // A thread's question never goes blank: later updates may omit it.
    const next = !thread.question && previous?.question ? { ...thread, question: previous.question } : thread;
    this.threads = { ...this.threads, [thread.thread_id]: next };
  }

  /** A `/btw` question opens in a mini chat by its card while its first answer streams. */
  startBtw(thread: SideThread): void {
    this.upsert(thread);
    this.open(thread.thread_id);
  }

  async createExplain(request: Omit<CreateExplainRequest, 'kind'>, focus?: FocusTarget): Promise<SideThread> {
    if (!this.conversationId) throw new Error('No conversation is open.');
    const thread = await this.api.createSideThread(this.conversationId, { kind: 'explain', ...request });
    this.upsert(thread);
    this.setQuote(thread.thread_id, request.quote);
    this.open(thread.thread_id, focus);
    return thread;
  }

  /**
   * Show a thread in the mini chat, pointing at its mark (Explain) or its card (`/btw`). Focus returns
   * to `focus`, else to the thread's own way back (its explanation link or card), else where it was.
   * `from` is the control that opened it, so a card shown by two hosts anchors to the one used.
   */
  open(threadId: string, focus?: FocusTarget, from?: HTMLElement): void {
    const thread = this.threads[threadId];
    if (!thread) return;
    const card = () => from?.closest<HTMLElement>('[data-side-thread-card]')
      ?? document.querySelector<HTMLElement>(`[data-side-thread-card="${CSS.escape(threadId)}"]`);
    focus ??= from ? () => (from.isConnected ? from : null) : undefined;
    const link = () => document.querySelector<HTMLElement>(`[data-explanation-link="${CSS.escape(threadId)}"]`);
    const explain = thread.kind === 'explain';
    openMiniChat({
      href: `/chat/${encodeURIComponent(thread.conversation_id)}`,
      sideThreadId: threadId,
      title: explain ? 'Explanation' : 'Side question',
      context: explain ? this.quotes[threadId] ?? '' : thread.question,
      anchor: {
        rects: () => explain ? this.rectsOf(threadId)
          : Array.from(card()?.getClientRects() ?? []),
        focus: () => focus?.() ?? (explain ? link() : card()?.querySelector<HTMLElement>('button')) ?? null,
      },
    });
  }

  setQuote(threadId: string, quote: string): void {
    if (this.quotes[threadId] !== quote) this.quotes = { ...this.quotes, [threadId]: quote };
  }

  explainFor(itemId: string): SideThread[] {
    return this.sorted().filter((thread) => thread.kind === 'explain' && thread.anchor?.source_item_id === itemId);
  }

  btwThreads(): SideThread[] {
    return this.sorted().filter((thread) => thread.kind === 'btw');
  }

  registerGeometry(threadId: string, rects: () => DOMRect[]): () => void {
    this.geometry.set(threadId, rects);
    this.markRevision += 1;
    return () => {
      if (this.geometry.get(threadId) === rects) this.geometry.delete(threadId);
      this.markRevision += 1;
    };
  }

  rectsOf(threadId: string): DOMRect[] {
    void this.markRevision;
    return this.geometry.get(threadId)?.() ?? [];
  }

  private sorted(): SideThread[] {
    return Object.values(this.threads).sort((a, b) => a.created_at.localeCompare(b.created_at));
  }
}
