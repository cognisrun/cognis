import { getContext, setContext } from 'svelte';
import { writable, type Readable, type Writable } from 'svelte/store';
import type { ChatHeaderMenuItem } from './header-menu-definition';

/**
 * A host that shows a chat (a workspace window, a panel, a dock) lends the chat a place in its own header row.
 * The chat renders its header actions there, so the host has one header row and every host the same actions.
 */
const KEY = Symbol('chat-header-slot');
const ITEMS_KEY = Symbol('chat-header-host-items');

/** The host's slot; bind the element in its header row to it. */
export function provideChatHeaderSlot(): Writable<HTMLElement | null> {
  const slot = writable<HTMLElement | null>(null);
  setContext(KEY, slot);
  return slot;
}

/** The nearest host's slot, taken by one chat: chats nested inside it do not see it. */
export function takeChatHeaderSlot(): Writable<HTMLElement | null> | undefined {
  const slot = getContext<Writable<HTMLElement | null> | undefined>(KEY);
  setContext(KEY, undefined);
  return slot;
}

/**
 * Items the host adds to the chat's "…" menu (a window's layout and full page), so the header has one "…".
 * A chat that shows its header actions claims the menu and releases it when they go away; a host shows its own
 * menu while no chat holds the claim (the chat is loading or failed), so its actions stay reachable.
 */
export interface ChatHeaderHost extends Readable<ChatHeaderMenuItem[]> {
  claimMenu(): () => void;
}

export function provideChatHeaderHost(host: ChatHeaderHost): void {
  setContext(ITEMS_KEY, host);
}

/** The nearest host's menu contribution, taken by one chat like its slot. */
export function takeChatHeaderHost(): ChatHeaderHost | undefined {
  const host = getContext<ChatHeaderHost | undefined>(ITEMS_KEY);
  setContext(ITEMS_KEY, undefined);
  return host;
}
