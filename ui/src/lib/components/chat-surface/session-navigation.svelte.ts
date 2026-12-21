import { get } from 'svelte/store';
import { api, asApiError } from '$lib/api/client';
import { childViewForWorkstream, childViewScope, fallbackWorkstream, resolveChildWorkstreamIdentity } from '$lib/childView';
import type { ConversationController } from '$lib/chat-v2/conversation-controller.svelte';
import { sessionTimelineScope, type TimelineScope, type WorkstreamRef } from '$lib/chat-v2/types';
import { FocusedSessionIdentityLoader } from '$lib/focusedSessionIdentity';
import { backgroundWork } from '$lib/stores/backgroundWork';
import { addToast } from '$lib/stores/toasts';

/** A delegate, sub-session or managed conversation opened in place of the conversation. */
export type SelectedSession = {
  sessionId: string;
  conversationId: string;
  title: string;
  node: WorkstreamRef | null;
};

type NavigationSource = {
  /** The conversation's controller, when held; its overviews name the opened workstreams. */
  controller: () => ConversationController | null;
  /** The conversation whose work tree this is (a managed chat's controlling root). */
  rootConversationId: () => string;
  /** The conversation's own timeline (a task step or session transcript for logs). */
  rootScope: () => TimelineScope;
  /** Opening this session returns to the conversation itself. */
  activeSessionId: () => string;
};

/**
 * The one nested-session stack of a chat surface: cards and the work tree open
 * a delegate, sub-session or managed conversation in place, and Back returns to
 * its structural parent. Every surface (page, window, panel, logs) uses it.
 */
export class SessionNavigation {
  selected = $state<SelectedSession | null>(null);
  private trail = $state<(SelectedSession | null)[]>([]);
  private generation = 0;
  private readonly identities = new FocusedSessionIdentityLoader(
    (sessionId, signal) => api.sessions.detail(sessionId, { signal }),
  );

  constructor(private readonly source: NavigationSource) {}

  /** The timeline shown: the opened session's, or the conversation's own. */
  get scope(): TimelineScope {
    const selected = this.selected;
    if (!selected) return this.source.rootScope();
    return selected.node
      ? childViewScope(childViewForWorkstream(selected.node, this.source.rootConversationId()))
      : sessionTimelineScope(selected.sessionId, selected.conversationId);
  }

  /** The conversation Back leads to. */
  get parentConversationId(): string {
    return this.trail.at(-1)?.conversationId ?? this.source.rootConversationId();
  }

  /** Open a session from a card (session id only) or the work tree (its node). Resolves to whether it opened one. */
  async view(sessionId: string, node?: WorkstreamRef): Promise<boolean> {
    const generation = ++this.generation;
    if (sessionId === this.source.activeSessionId() || (node && node.key === node.root_key)) {
      this.reset();
      return false;
    }
    if (sessionId === this.selected?.sessionId) return true;
    // Cards have only the session ID; resolve the same workstream the tree uses.
    const owner = this.source.controller();
    if (!node && owner) {
      try {
        node = await owner.workstream(this.scope, item => item.session_id === sessionId
          || Boolean(item.backing_session_ids?.includes(sessionId)));
      } catch {
        // An unavailable tree still opens the session through its identity below.
      }
      if (generation !== this.generation || !this.holds(owner)) return false;
    }
    // A session outside the loaded tree (a deeper delegate) is opened under its
    // own conversation, read from the session endpoint before any of its data.
    if (!node?.conversation_id) {
      const rootId = this.source.rootConversationId();
      const work = get(backgroundWork).items.filter(item => item.controller_conversation_id === rootId);
      try {
        node = await resolveChildWorkstreamIdentity(
          node ?? fallbackWorkstream(sessionId, rootId, work),
          id => this.identities.resolve(id),
        ) ?? undefined;
      } catch (error) {
        if (generation === this.generation) addToast(asApiError(error).message, 'error', 4000, 'Unable to open session');
        return false;
      }
      if (generation !== this.generation || !node) return false;
    }
    this.trail = [...this.trail, this.selected];
    this.selected = {
      sessionId: node?.session_id ?? sessionId,
      conversationId: node?.conversation_id ?? this.source.rootConversationId(),
      title: node?.title ?? `Session ${sessionId.slice(0, 12)}`,
      node: node ?? null,
    };
    return true;
  }

  /** Back to the opened session's structural parent, or along the trail when the tree is unavailable. */
  async back(): Promise<void> {
    const generation = ++this.generation;
    const selected = this.selected;
    const owner = this.source.controller();
    // A child of the root goes back to the conversation, not to a sibling opened before it.
    if (selected?.node?.parent_key && selected.node.parent_key === selected.node.root_key) {
      this.reset();
      return;
    }
    if (owner && selected?.node?.parent_key) {
      try {
        const parent = await owner.workstream(this.source.rootScope(), item => item.key === selected.node?.parent_key);
        if (generation !== this.generation || !this.holds(owner)) return;
        if (parent && parent.key !== parent.root_key) {
          this.selected = {
            sessionId: parent.session_id,
            conversationId: parent.conversation_id ?? this.source.rootConversationId(),
            title: parent.title,
            node: parent,
          };
          this.trail = this.trail.slice(0, -1);
          return;
        }
      } catch {
        // Return through the locally retained trail when the tree is offline.
      }
      if (generation !== this.generation) return;
    }
    this.selected = this.trail.at(-1) ?? null;
    this.trail = this.trail.slice(0, -1);
  }

  /** A managed conversation's parent link: true when that conversation is on the trail and was opened. */
  toParentConversation(conversationId: string): boolean {
    const index = this.trail.map(session => session?.conversationId).lastIndexOf(conversationId);
    const root = conversationId === this.source.rootConversationId();
    if (!root && index < 0) return false;
    this.generation += 1;
    this.selected = root ? null : this.trail[index];
    this.trail = root ? [] : this.trail.slice(0, index);
    return true;
  }

  /**
   * Re-read the opened session's node from a fresh tree so its execution metadata catches up.
   * The opened session and scope stay as they are; true when a newer node was applied.
   */
  async refreshSelected(): Promise<boolean> {
    const selected = this.selected;
    const owner = this.source.controller();
    if (!selected?.node || !owner) return false;
    const generation = this.generation;
    const key = selected.node.key;
    const overview = await owner.overview(this.source.rootScope(), { refresh: true });
    if (generation !== this.generation || this.selected !== selected || !this.holds(owner)) return false;
    const node = overview.workstreams.find(item => item.key === key);
    if (!node || node.session_id !== selected.sessionId) return false;
    this.selected = { ...selected, title: node.title || selected.title, node };
    return true;
  }

  /** Back to the conversation itself; also cancels a navigation still resolving. */
  reset(): void {
    this.generation += 1;
    this.identities.cancel();
    this.selected = null;
    this.trail = [];
  }

  private holds(owner: ConversationController | null): boolean {
    return owner === this.source.controller() && (!owner || owner.current);
  }
}
