import { getContext, setContext } from 'svelte';

import type { MiniChatAnchor } from '$lib/chat/mini-chat';

/**
 * The signed-in app opens a conversation an agent works in as a mini chat next to what it is about
 * (a document button, a follow-up, a comment). Standalone and public viewers never provide it: the
 * mini chat needs the app's chat surface, which must not enter their bundle.
 */
export interface ConversationOpenRequest {
  conversationId: string;
  anchor: MiniChatAnchor;
  title: string;
  /** One line of context under the title: the request or comment it is about. */
  context: string;
}
export type ConversationOpener = (request: ConversationOpenRequest) => void;

const key = Symbol('feedback-conversation-opener');

export function provideConversationOpener(opener: ConversationOpener): void {
  setContext(key, opener);
}

/** Call during component initialisation; null outside the signed-in app. */
export function conversationOpener(): ConversationOpener | null {
  return getContext<ConversationOpener | undefined>(key) ?? null;
}

/** An anchor that is one element, with focus returning to it; `layer` is the modal layer it sits in. */
export function elementAnchor(
  element: () => HTMLElement | null | undefined,
  layer?: () => HTMLElement | null,
): MiniChatAnchor {
  return {
    layer,
    rects: () => {
      const rect = element()?.getBoundingClientRect();
      return rect ? [{ left: rect.left, top: rect.top, width: rect.width, height: rect.height }] : [];
    },
    focus: () => element() ?? null,
  };
}
