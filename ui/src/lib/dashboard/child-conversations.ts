import { api } from '$lib/api/client';
import type { Conversation } from '$lib/types/api';

/**
 * A managed agent conversation is a child of the conversation that controls it. Reached by drilling in from there it is a
 * step inside that conversation's open item, never an item of its own; opened on its own (Work, Needs you, a notification,
 * search) it is an open item like any chat.
 */
export interface ChildConversation {
  /** A managed agent conversation (a contact's managed channel is not). */
  child: boolean;
  /** Its controller and the root of its chain, when the server names them to the caller (the owner). */
  parents: string[];
}

export function childConversation(
  conversation: Pick<Conversation, 'conversation_id' | 'managed_agent' | 'root_controller_conversation_id'>,
): ChildConversation {
  const managed = conversation.managed_agent;
  if (!managed || managed.kind === 'channel') return { child: false, parents: [] };
  // As in its header's way back: the server names the root only after checking the caller owns it.
  const parents = conversation.root_controller_conversation_id
    ? [managed.controller_conversation_id, conversation.root_controller_conversation_id]
    : [];
  return {
    child: true,
    parents: [...new Set(parents)].filter((id): id is string => Boolean(id) && id !== conversation.conversation_id),
  };
}

const known = new Map<string, Promise<ChildConversation>>();

/** `childConversation` of a conversation, read once; a failed read is not remembered. */
export function readChildConversation(conversationId: string): Promise<ChildConversation> {
  let found = known.get(conversationId);
  if (!found) {
    found = api.conversations.detail(conversationId).then(childConversation);
    known.set(conversationId, found);
    found.catch(() => known.delete(conversationId));
  }
  return found;
}
