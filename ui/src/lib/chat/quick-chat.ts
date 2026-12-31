import { writable } from 'svelte/store';

import { getDashboardLauncher } from '$lib/dashboard/launcher';
import type { Agent, AttachmentRef } from '$lib/types/api';

/** The profile a chat starts with: no pick is Auto (or the agent's default when Auto is off for it). */
export interface QuickChatProfile {
  profileId: string;
  mode: 'auto' | 'default' | null;
}

/** Where a handoff card in an existing conversation is linked to the chat it starts. */
export interface QuickChatHandoff {
  sourceConversationId: string;
  sourceSessionId: string;
  sourceEventSeq: number;
  /** Called once the link is made, before the new chat opens. */
  onLinked?: () => void;
}

export interface QuickChatOptions {
  /**
   * The project the chat starts in. Left out, the project of the dashboard or project window the person is
   * in applies; `null` starts outside any project.
   */
  projectId?: string | null;
  /** The first words, for example a Spotlight query. */
  text?: string;
  /** A chosen agent: it is used as is and the router stays out of it. */
  agentId?: string;
  /** Uploaded files the chat starts with (a recording). Without text they open as a draft instead of being sent. */
  attachments?: AttachmentRef[];
  /** Offer only these agents. */
  agentIds?: string[];
  /** The project cannot be left. */
  lockProject?: boolean;
  /** The profile preselected for `agentId`. */
  profile?: QuickChatProfile;
  /** The text opens as an unsent draft in the new chat, which is linked to the handoff card it came from. */
  handoff?: QuickChatHandoff;
  title?: string;
  description?: string;
}

export interface QuickChatRequest {
  id: number;
  projectId: string | null;
  text: string;
  agentId: string | null;
  attachments: AttachmentRef[];
  agentIds: string[] | null;
  lockProject: boolean;
  profile: QuickChatProfile | null;
  handoff: QuickChatHandoff | null;
  title: string;
  description: string;
}

export const quickChatRequest = writable<QuickChatRequest | null>(null);

let sequence = 0;

/** The project of the dashboard or project window that is open now. */
export function currentProjectContext(): string | null {
  return getDashboardLauncher()?.projectId ?? null;
}

/** The one way to start a new conversation: opens the quick composer. */
export function openQuickChat(options: QuickChatOptions = {}): void {
  quickChatRequest.set({
    id: ++sequence,
    projectId: options.projectId === undefined ? currentProjectContext() : options.projectId,
    text: options.text ?? '',
    agentId: options.agentId ?? null,
    attachments: options.attachments ?? [],
    agentIds: options.agentIds ?? null,
    lockProject: options.lockProject ?? false,
    profile: options.profile ?? null,
    handoff: options.handoff ?? null,
    title: options.title ?? 'New conversation',
    description: options.description ?? '',
  });
}

export function closeQuickChat(): void {
  quickChatRequest.set(null);
}

/** Primary agents a chat can start with; in a project, those that work there; `only` narrows them further. */
export function quickChatAgents(agents: Agent[], projectId: string | null, only: string[] | null = null): Agent[] {
  return agents.filter((agent) => agent.status === 'active' && agent.agent_type === 'primary'
    && !agent.is_contact_only
    // Its chats belong to the person alone, so never to a project.
    && !(agent.remote_agent && projectId)
    && (!only || only.includes(agent.agent_id))
    && (!projectId || !agent.shared_via_project_ids?.length || agent.shared_via_project_ids.includes(projectId)));
}

/** The profile picked for one agent. */
export interface QuickChatProfileChoice extends QuickChatProfile {
  agentId: string;
}

/** A pick belongs to its agent: another agent starts again from Auto/default. */
export function profileChoiceFor(choice: QuickChatProfileChoice, agentId: string): QuickChatProfileChoice {
  return choice.agentId === agentId ? choice : { agentId, profileId: '', mode: null };
}

/**
 * Agents for the picker: the chosen agent, then the router's close runners-up, then the rest.
 * The router only returns runners-up that scored close to its choice.
 */
export function quickChatAgentChoices(
  eligible: Agent[], alternatives: Array<{ agent_id: string }>, chosenId: string,
): { chosen: Agent | null; suggested: Agent[]; others: Agent[] } {
  const chosen = eligible.find((item) => item.agent_id === chosenId) ?? null;
  const suggested = alternatives
    .map((item) => eligible.find((candidate) => candidate.agent_id === item.agent_id))
    .filter((item): item is Agent => Boolean(item) && item!.agent_id !== chosenId);
  const others = eligible.filter((item) => item.agent_id !== chosenId
    && !suggested.some((candidate) => candidate.agent_id === item.agent_id));
  return { chosen, suggested, others };
}

let unsentText = '';
/** Text left in the quick composer when it was closed without sending, for the next opening. */
export const unsentQuickChatText = {
  get: (): string => unsentText,
  set: (text: string): void => { unsentText = text; },
};
