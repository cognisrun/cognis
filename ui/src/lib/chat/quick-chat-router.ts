import type { ConversationAgentRoute } from '$lib/types/api';

/** The classifier needs a real sentence; shorter drafts keep the current agent. */
export const MIN_ROUTE_CHARS = 12;
/**
 * Quiet time after the last keystroke before a suggestion is asked for. Long enough that a
 * half-written sentence is not routed between two words and the chip does not jump while typing.
 */
export const ROUTE_DEBOUNCE_MS = 1200;
/** Minimum time between two requests starting. */
export const ROUTE_SPACING_MS = 1500;
/** The server allows 30 requests a minute per user; stay below it. */
const RATE_WINDOW_MS = 60_000;
const RATE_BUDGET = 24;
/** After a 429 the server asked for a pause; keep the current agent for a while. */
const RATE_LIMITED_BACKOFF_MS = 10_000;

export type RouteFetcher = (
  text: string, projectId: string | null, signal: AbortSignal,
) => Promise<ConversationAgentRoute>;

/**
 * Suggests an agent while the person types. Debounced, one request in flight,
 * stale requests cancelled, never more than the server's rate limit; errors
 * leave the current agent untouched. A manual pick (`lock`) ends auto-routing
 * for the draft.
 */
export class QuickChatRouter {
  private timer: ReturnType<typeof setTimeout> | null = null;
  private controller: AbortController | null = null;
  private inflightKey: string | null = null;
  private routedKey: string | null = null;
  private lastStarted = Number.NEGATIVE_INFINITY;
  private blockedUntil = Number.NEGATIVE_INFINITY;
  private starts: number[] = [];
  private locked = false;
  private disposed = false;

  constructor(
    private readonly fetchRoute: RouteFetcher,
    private readonly onRoute: (route: ConversationAgentRoute) => void,
  ) {}

  /** The draft or its project changed. */
  update(text: string, projectId: string | null): void {
    if (this.locked || this.disposed) return;
    const trimmed = text.trim();
    const key = `${projectId ?? ''}\n${trimmed}`;
    if (key === this.routedKey || key === this.inflightKey) return;
    this.cancel();
    if (trimmed.length < MIN_ROUTE_CHARS) return;
    const now = Date.now();
    this.starts = this.starts.filter((at) => now - at < RATE_WINDOW_MS);
    const rateDelay = this.starts.length >= RATE_BUDGET ? this.starts[0] + RATE_WINDOW_MS - now : 0;
    const delay = Math.max(
      ROUTE_DEBOUNCE_MS, this.lastStarted + ROUTE_SPACING_MS - now, this.blockedUntil - now, rateDelay,
    );
    this.timer = setTimeout(() => void this.run(trimmed, projectId, key), delay);
  }

  /** The person chose an agent: stop suggesting for this draft. */
  lock(): void {
    this.locked = true;
    this.cancel();
  }

  dispose(): void {
    this.disposed = true;
    this.cancel();
  }

  private cancel(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.controller?.abort();
    this.controller = null;
    this.inflightKey = null;
  }

  private async run(text: string, projectId: string | null, key: string): Promise<void> {
    this.timer = null;
    const controller = new AbortController();
    this.controller = controller;
    this.inflightKey = key;
    this.lastStarted = Date.now();
    this.starts.push(this.lastStarted);
    try {
      const route = await this.fetchRoute(text, projectId, controller.signal);
      if (controller.signal.aborted || this.locked || this.disposed) return;
      this.routedKey = key;
      this.onRoute(route);
    } catch (error) {
      if (controller.signal.aborted) return;
      if ((error as { status?: number } | null)?.status === 429) this.blockedUntil = Date.now() + RATE_LIMITED_BACKOFF_MS;
      // Any other failure keeps the current agent; the next edit asks again.
    } finally {
      if (this.controller === controller) {
        this.controller = null;
        this.inflightKey = null;
      }
    }
  }
}
