import type { Agent, RemoteAgentIdentity } from '$lib/types/api';

/**
 * Agents of other instances and external agents in the chat (docs/specs/08-federation.md, sections 11.4 and
 * 11.5). They take the shape of a local agent, so that every place that shows one needs no second case;
 * `remote_agent` says what they are.
 */

/** The type of a chat with an agent of another instance. It is one of the person's own chats. */
export const REMOTE_AGENT_CONTEXT = 'a2a_remote';

/** A chat that the person writes here, whoever answers: not a channel, a task or an agent's own work. */
export function isWebContextType(type: string | null | undefined): boolean {
  const normalized = (type ?? '').trim().toLowerCase();
  return normalized === 'web' || normalized === REMOTE_AGENT_CONTEXT;
}

/** Whether an ID stands for an agent of another instance or an external one. */
export function isRemoteAgentId(agentId: string): boolean {
  return agentId.startsWith('fed_');
}

/** Whether it stands for one that the person added themselves. */
export function isExternalAgentId(agentId: string): boolean {
  return agentId.startsWith('fed_fxa_');
}

/** An agent of which only the ID and a name are known. */
export function agentPlaceholder(agentId: string, name = agentId, ownerEmail = ''): Agent {
  return {
    agent_id: agentId, owner_email: ownerEmail, name, display_name: name, description: null, system_prompt: null,
    personality: null, skills: null, tools: null, permissions: null, llm_config: null, execution: null,
    personality_synced: false, personality_sync_error: null, personality_sync_checked_at: null,
    avatar_url: null, avatar_image_id: null, agent_type: 'primary', is_system: false, hidden: false,
    editable_fields: [], has_overrides: false, disabled: false, disableable: false, sync_metadata: null,
    is_shared_with_me: false, shared_by_email: null, granted_permission: null, executor_scope: null,
    is_readonly_for_caller: false, status: 'active', created_at: null, updated_at: null,
  };
}

export function remoteAgent(identity: RemoteAgentIdentity): Agent {
  return {
    ...agentPlaceholder(identity.agent_id, identity.name),
    description: identity.is_external
      ? `An external agent on ${identity.instance}. Everything you send to it leaves this Cognis.`
      : `Shared by ${identity.owner_name} (${identity.owner_handle}). It works on ${identity.instance}.`,
    remote_agent: identity,
  };
}
