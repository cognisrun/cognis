import type { Conversation } from '$lib/types/api';

/**
 * Where a conversation came from, for the way back in its header: the task a task-control or
 * task-step chat belongs to, or the conversation that controls a managed agent conversation.
 * The server decides both (the linked task is resolved for its owner, the controller is validated
 * for the caller), so a missing field means there is nothing to link to.
 */
export type ConversationOrigin =
  | { kind: 'task'; taskId: string; title: string | null }
  | { kind: 'managed'; controllerAgentId: string | null; parentConversationId: string | null };

export function conversationOrigin(
  conversation: Pick<Conversation, 'conversation_state' | 'managed_agent' | 'root_controller_conversation_id'> | null | undefined,
): ConversationOrigin | null {
  const state = conversation?.conversation_state;
  if (state?.linked_task_id && (state.conversation_kind === 'task' || state.conversation_kind === 'task_step')) {
    return { kind: 'task', taskId: state.linked_task_id, title: state.task?.title?.trim() || null };
  }
  const managed = conversation?.managed_agent;
  if (managed && managed.kind !== 'channel') {
    return {
      kind: 'managed',
      controllerAgentId: managed.controller_agent_id ?? null,
      // The server returns the root controller only after checking the caller owns it.
      parentConversationId: conversation.root_controller_conversation_id
        ? managed.controller_conversation_id ?? conversation.root_controller_conversation_id
        : null,
    };
  }
  return null;
}
