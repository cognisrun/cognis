/** What each flow that starts a conversation with something in hand asks the quick composer for. */
import type { HandoffTimelineItem } from '$lib/chat-v2/types';
import type { QuickChatOptions } from '$lib/chat/quick-chat';

/** Discuss a recording: the agent gets the recording; with no text it opens as a draft. */
export function recordingChat(
  recording: { recording_id: string; title: string | null }, sizeBytes: number,
): QuickChatOptions {
  return {
    projectId: null,
    title: 'Discuss this recording',
    description: 'The agent gets the transcript. Add a message to send it now, or leave it empty to write it in the chat.',
    attachments: [{
      artifact_id: recording.recording_id, kind: 'recording', mime_type: 'application/vnd.cognis.recording+json',
      filename: recording.title || 'Recording', size_bytes: sizeBytes,
    }],
  };
}

/**
 * Continue a package setup with an agent. In a project, the chat starts there, cannot leave it, and offers only
 * the person's agents assigned to it.
 */
export function setupChat(
  text: string,
  project: { project_id: string; agents?: Array<{ agent_id: string; is_owned_by_caller: boolean }> | null } | null,
): QuickChatOptions {
  const base = {
    title: 'Continue with an agent',
    description: 'Your agent gets what you have filled in so far, finishes the setup and prepares it for you to review.',
    text,
  };
  if (!project) return { ...base, projectId: null };
  return {
    ...base,
    projectId: project.project_id,
    lockProject: true,
    agentIds: (project.agents ?? []).filter((agent) => agent.is_owned_by_caller).map((agent) => agent.agent_id),
  };
}

/**
 * Continue from a handoff card: the chat starts in the source conversation's project with its agent and profile
 * preselected, another agent working there can be chosen, and the handoff text opens as an unsent draft. Null when
 * the card has no Intaris source to link.
 */
export function handoffChat(
  item: HandoffTimelineItem,
  source: { conversation_id: string; agent_id: string; project_id?: string | null; agent_profile_id?: string | null },
  activeProfile: string | null,
  onLinked?: () => void,
): QuickChatOptions | null {
  const ref = item.source_refs.filter((candidate) => candidate.store === 'intaris').sort((a, b) => b.seq - a.seq)[0];
  if (!ref) return null;
  return {
    projectId: source.project_id || null,
    lockProject: true,
    agentId: source.agent_id,
    profile: { profileId: source.agent_profile_id || activeProfile || '', mode: null },
    text: item.text,
    title: 'Continue from handoff',
    description: 'Choose an agent and profile. The handoff opens as an unsent draft.',
    handoff: { sourceConversationId: source.conversation_id, sourceSessionId: ref.session_id, sourceEventSeq: ref.seq, onLinked },
  };
}
