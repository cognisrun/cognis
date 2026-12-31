import { goto } from '$app/navigation';

import { api } from '$lib/api/client';
import { executeComposerCommandWithRetry, normalizeChatComposerInput } from '$lib/chat-v2/composer-dispatch';
import { attachmentUploads } from '$lib/chat-v2/attachment-uploads';
import { preferredNewChatAgentId } from '$lib/chat/new-chat-agent';
import { acceptedAgents } from '$lib/chat/new-chat-agents';
import { isRemoteAgentId } from '$lib/chat/remote-agents';
import { currentProjectContext, openQuickChat, quickChatAgents, type QuickChatHandoff } from '$lib/chat/quick-chat';
import { createWebConversation, startSeededConversation, type StartAttempt } from '$lib/chat/start-conversation';
import { getDashboardLauncher } from '$lib/dashboard/launcher';
import { addToast } from '$lib/stores/toasts';
import type { AttachmentRef } from '$lib/types/api';

export interface QuickChatSend {
  text: string;
  attachments: AttachmentRef[];
  agentId: string;
  /** The agent works on another instance. */
  toRemoteAgent?: boolean;
  projectId: string | null;
  /** The profile picked for the agent; empty and no mode starts from the agent's Auto/default, as the New conversation dialog did. */
  profileId?: string;
  profileMode?: 'auto' | 'default' | null;
  /** Kept across retries, so a retry does not make a second chat or message. */
  attempt: StartAttempt;
  /** Send the attachments even without text; otherwise they open as a draft. */
  sendAttachments?: boolean;
  /** The text opens as an unsent draft, and the new chat is linked to the handoff card it came from. */
  handoff?: QuickChatHandoff;
}

/** Create the conversation and queue the first message; returns the conversation id. */
export async function sendQuickChat(input: QuickChatSend): Promise<string> {
  const start = {
    agentId: input.agentId, projectId: input.projectId,
    agentProfileId: input.profileId, agentProfileMode: input.profileMode,
  };
  if (input.handoff) {
    const { handoff } = input;
    const conversationId = await startSeededConversation(
      start, { message: input.text, attachments: [], draft: true }, input.attempt,
    );
    await api.conversations.linkHandoff(handoff.sourceConversationId, {
      source_session_id: handoff.sourceSessionId, source_event_seq: handoff.sourceEventSeq,
      recipient_conversation_id: conversationId,
    });
    handoff.onLinked?.();
    return conversationId;
  }
  const settled = await attachmentUploads.settleAll(input.attachments);
  const failed = settled.find((item) => item.error || !item.server);
  if (failed) {
    const reason = failed.error instanceof Error ? failed.error.message : 'unavailable';
    throw new Error(`"${failed.ref.filename}" cannot be sent: ${reason}. Remove it or try again.`);
  }
  const attachments = settled.map((item) => item.server!);
  // For an agent of another instance everything is a message, also what looks like a command here.
  const normalized = input.toRemoteAgent
    ? { kind: 'message' as const, content: input.text.trim(), chatMode: undefined }
    : normalizeChatComposerInput({ content: input.text });
  if (normalized.kind === 'command' && attachments.length === 0) {
    input.attempt.conversationId ??= (await createWebConversation(start)).conversation_id;
    await executeComposerCommandWithRetry(input.attempt.conversationId, input.attempt.clientTxnId, normalized.content);
    return input.attempt.conversationId;
  }
  return startSeededConversation(start, {
    message: normalized.content, attachments, chatMode: normalized.chatMode, sendAttachments: input.sendAttachments ?? true,
  }, input.attempt);
}

/**
 * Show the new conversation: in a window of the dashboard or project workspace the person is in, otherwise
 * on its page.
 */
export async function openStartedConversation(conversationId: string, projectId: string | null): Promise<void> {
  const launcher = getDashboardLauncher();
  if (launcher && (launcher.projectId === null || launcher.projectId === projectId)) {
    await launcher.open({
      kind: 'conversation', id: conversationId, title: 'New conversation', project_id: projectId,
      status: null, href: `/chat/${conversationId}`,
    });
    return;
  }
  await goto(`/chat/${conversationId}`);
}

/**
 * Send `text` as a new chat, in the project the person is working in, to `agentId` or else to the agent the
 * router picks. When that fails the text opens in the quick composer instead of getting lost.
 */
export async function sendTextAsNewChat(text: string, attempt: StartAttempt, chosenAgentId?: string): Promise<void> {
  const projectId = currentProjectContext();
  try {
    const remote = Boolean(chosenAgentId && isRemoteAgentId(chosenAgentId));
    const agents = quickChatAgents(remote ? await acceptedAgents() : await api.agents.listAll(), projectId);
    let agentId = agents.find((agent) => agent.agent_id === chosenAgentId)?.agent_id ?? '';
    // Nobody else gets what was meant for an agent of another instance.
    if (remote && !agentId) throw new Error('This agent cannot be used at the moment.');
    if (!agentId) {
      // A routing failure keeps the person's usual agent; the same rule as the composer's chip.
      const routed = await api.conversations.routeAgent({ text, project_id: projectId }).catch(() => null);
      agentId = routed && agents.some((agent) => agent.agent_id === routed.agent_id)
        ? routed.agent_id : preferredNewChatAgentId(agents, []);
    }
    if (!agentId) throw new Error('Create or activate a primary agent before starting a conversation.');
    const agent = agents.find((item) => item.agent_id === agentId);
    const project = projectId ?? agent?.shared_via_project_ids?.[0] ?? null;
    const conversationId = await sendQuickChat({
      text, attachments: [], agentId, toRemoteAgent: Boolean(agent?.remote_agent), projectId: project, attempt,
    });
    await openStartedConversation(conversationId, project);
  } catch (caught) {
    addToast(caught instanceof Error ? caught.message : 'Could not start the conversation.', 'error');
    openQuickChat({ text, projectId });
  }
}
