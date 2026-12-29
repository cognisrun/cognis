import { writable } from 'svelte/store';

import { openHrefInWorkspace, workspaceLinkTarget } from '$lib/dashboard/launcher';

/** The place a mini chat was opened from: its popover points there and focus returns there on close. */
export interface MiniChatAnchor {
  /** Viewport rects of the anchor; read on every placement. */
  rects: () => Array<{ left: number; top: number; width: number; height: number }>;
  /** The control that takes focus back when the mini chat closes; where focus was on open when null. */
  focus?: () => HTMLElement | null;
  /** The modal layer the anchor sits in (a document reader): the phone sheet opens there, above it. */
  layer?: () => HTMLElement | null;
}

export interface MiniChatOptions {
  /** The conversation's address, as a link to it or a window launch names it (`/chat/<id>`). */
  href: string;
  /** Shows this side thread of the conversation instead of the conversation itself. */
  sideThreadId?: string;
  /**
   * The work item that controls the conversation (agent work started from a document): its owner
   * writes to the agent through the item, since the server refuses messages to the conversation itself.
   */
  workItemId?: string;
  anchor: MiniChatAnchor;
  title: string;
  /** One line of context under the title, for example the quoted selection. */
  context?: string;
}

export interface MiniChatRequest extends MiniChatOptions {
  id: number;
  conversationId: string;
}

/** The open mini chat; the app layout shows it. There is at most one. */
export const miniChatRequest = writable<MiniChatRequest | null>(null);

let sequence = 0;

/**
 * Opens a conversation (or one of its side threads) as a mini chat by what it was opened from.
 * The address resolves as a window launch does; one that is not a conversation opens as a link would.
 */
export function openMiniChat(options: MiniChatOptions): void {
  const target = workspaceLinkTarget(new URL(options.href, window.location.href));
  if (target?.kind !== 'conversation') {
    void openHrefInWorkspace(options.href);
    return;
  }
  miniChatRequest.set({ ...options, id: ++sequence, conversationId: target.id });
}

export function closeMiniChat(): void {
  miniChatRequest.set(null);
}
