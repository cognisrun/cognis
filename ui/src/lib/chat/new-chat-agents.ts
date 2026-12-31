import { get } from 'svelte/store';

import { api } from '$lib/api/client';
import { remoteAgent } from '$lib/chat/remote-agents';
import { federationAvailable } from '$lib/federation';
import { workspaceHealth } from '$lib/system';
import type { Agent, ExternalAgent, IncomingItem } from '$lib/types/api';

function fromItem(item: IncomingItem): Agent[] {
  return item.agent_id && item.available ? [remoteAgent({
    agent_id: item.agent_id, item_id: item.item_id, name: item.title || 'Agent', owner_name: item.owner.display_name,
    owner_handle: item.owner.handle, instance: item.owner.instance,
  })] : [];
}

function fromExternal(agent: ExternalAgent): Agent[] {
  return agent.status === 'ready' ? [remoteAgent({
    agent_id: agent.agent_id, item_id: agent.external_agent_id, name: agent.name, owner_name: '', owner_handle: '',
    instance: agent.card.host, is_external: true,
  })] : [];
}

/**
 * The agents elsewhere that a new chat can be with now: those that somebody shared and the person's own external
 * ones. It never fails, and callers show the agents here without waiting for it: chats with those must not depend
 * on federation.
 */
export async function acceptedAgents(): Promise<Agent[]> {
  try {
    if (!get(workspaceHealth).health) await workspaceHealth.refresh();
    if (!get(federationAvailable)) return [];
  } catch {
    return [];
  }
  const [shared, external] = await Promise.allSettled([
    api.federation.items({ status: ['accepted'], kind: 'agent', limit: 100 }),
    api.externalAgents.list(),
  ]);
  return [
    ...(shared.status === 'fulfilled' ? shared.value.items.flatMap(fromItem) : []),
    ...(external.status === 'fulfilled' ? external.value.flatMap(fromExternal) : []),
  ];
}
