import { api, asApiError } from '$lib/api/client';
import { managedChannelIdentity } from '$lib/managed-channel';
import { confirmAction } from '$lib/stores/confirm';
import { addToast } from '$lib/stores/toasts';
import type { ContextUsage, Conversation, Project, ResourceVisibility } from '$lib/types/api';

/**
 * The conversation facts and settings the chat page and the dashboard chat window both show in their
 * inspector Overview, so the two stay the same.
 */

export function isManagedConversation(conversation: Conversation | null): boolean {
  const contextType = String(conversation?.context?.type ?? '').toLowerCase();
  const managedChannel = String(conversation?.managed_agent?.channel ?? '');
  return contextType === 'agent_work'
    || contextType === 'managed_agent_conversation'
    || managedChannel === 'agent_work'
    || managedChannel === 'managed_agent_conversation';
}

export function conversationChannelLabel(conversation: Conversation): string {
  if (isManagedConversation(conversation)) return 'Agent-managed';
  const t = conversation.context?.type ?? 'unknown';
  if (t === 'a2a') return managedChannelIdentity(conversation)!.channelLabel;
  if (conversation.remote_agent) return conversation.remote_agent.is_external ? 'External agent' : 'Another instance';
  return t.charAt(0).toUpperCase() + t.slice(1).toLowerCase();
}

export function conversationTaskId(conversation: Conversation | null): string | null {
  if (!conversation || conversation.context?.type !== 'task') return null;
  return typeof conversation.context?.ref === 'string' && conversation.context.ref.length > 0
    ? conversation.context.ref
    : null;
}

/** The profile a measured turn ran with, when it is a named one. */
export function contextUsageProfileLabel(usage: ContextUsage | null): string | null {
  if (!usage?.agent_profile_id) return null;
  if (usage.agent_profile_synthetic || usage.agent_profile_id === 'default') return null;
  return usage.agent_profile_id;
}

/**
 * Move a chat to another project (or out of one). A chat without a project becomes shared when it is added to a
 * shared one, so that asks first. `stillCurrent` is checked after the question: the view may show another chat by
 * then. Returns the updated conversation, or null when nothing changed.
 */
export async function moveConversationToProject(
  conversation: Conversation,
  projects: Project[],
  projectId: string | null,
  stillCurrent: () => boolean,
): Promise<Conversation | null> {
  const target = projects.find((project) => project.project_id === projectId) ?? null;
  const targetShared = target
    && (target.is_shared_with_me || (target.grants ?? []).some((grant) => !grant.revoked_at));
  // Use the in-app dialog: the native app's web view answers window.confirm with "no".
  if (
    targetShared
    && (!conversation.project_id || conversation.visibility !== 'private')
    && !(await confirmAction({
      title: `Share with ${target.name}?`,
      message: `"${target.name}" is shared. Project members will be able to read this chat.`,
      confirmLabel: 'Move and share',
      variant: 'primary',
    }))
  ) {
    return null;
  }
  if (!stillCurrent()) return null;
  try {
    const updated = await api.conversations.update(conversation.conversation_id, { project_id: projectId });
    addToast(target ? `Moved to ${target.name}.` : 'Removed from project.', 'success');
    return updated;
  } catch (caughtError) {
    addToast(asApiError(caughtError).message, 'error', 4_000, 'Unable to change project');
    return null;
  }
}

/** Share a project chat with the project or make it private. Returns the conversation as the server has it, or null. */
export async function setConversationVisibility(
  conversation: Conversation,
  visibility: ResourceVisibility,
): Promise<Conversation | null> {
  try {
    const updated = await api.conversations.update(conversation.conversation_id, { visibility });
    addToast(updated.visibility === 'private' ? 'Chat is now private.' : 'Chat is shared with the project.', 'success');
    return updated;
  } catch (caughtError) {
    addToast(asApiError(caughtError).message, 'error', 4_000, 'Unable to change visibility');
    if (conversation.remote_agent?.project_id) {
      // The other instance can have shared it although its answer got lost. The server knows what is possible.
      return await api.conversations.detail(conversation.conversation_id, { includeState: false }).catch(() => null);
    }
    return null;
  }
}

/** Set the chat's tool profile. Returns the updated conversation, or null when it failed. */
export async function setConversationStepProfile(
  conversationId: string,
  stepProfileId: string | null,
): Promise<Conversation | null> {
  try {
    const updated = await api.conversations.update(conversationId, { step_profile_id: stepProfileId });
    addToast('Tool profile applies from the next message.', 'success');
    return updated;
  } catch (caughtError) {
    addToast(asApiError(caughtError).message, 'error', 4_000, 'Unable to change the tool profile');
    return null;
  }
}
