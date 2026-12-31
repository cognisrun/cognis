import { beforeEach, describe, expect, it, vi } from 'vitest';
import { writable } from 'svelte/store';

import type { Agent, ExternalAgent, IncomingItem } from '$lib/types/api';

const mocks = vi.hoisted(() => ({ items: vi.fn(), external: vi.fn(), active: true }));
vi.mock('$lib/api/client', () => ({ api: { federation: { items: mocks.items }, externalAgents: { list: mocks.external } } }));
vi.mock('$lib/system', () => ({
  workspaceHealth: { ...writable({ health: { status: 'ok' } }), refresh: vi.fn() },
}));
vi.mock('$lib/federation', () => ({
  federationAvailable: { subscribe: (run: (value: boolean) => void) => { run(mocks.active); return () => undefined; } },
}));

import { preferredNewChatAgentId } from './new-chat-agent';
import { acceptedAgents } from './new-chat-agents';
import { quickChatAgents } from './quick-chat';

const helper = { agent_id: 'helper', name: 'Helper', agent_type: 'primary', status: 'active' } as Agent;
function item(over: Partial<IncomingItem>): IncomingItem {
  return {
    item_id: 'fit_1', kind: 'agent', title: 'Travel', status: 'accepted', available: true, capabilities: [],
    local_conversation_id: null, agent_id: 'fed_fit_1', starred: false, custom_views_allowed: false, created_at: '', updated_at: '',
    owner: { target_ref: 'fpr_1', handle: '@alice@cognis.example.org', display_name: 'Alice Example',
      instance: 'cognis.example.org', bio: null, avatar_url: null, short_handle: null },
    ...over,
  };
}

describe('agents of a new chat', () => {
  beforeEach(() => {
    mocks.active = true;
    mocks.external.mockReset().mockResolvedValue([]);
    mocks.items.mockReset().mockResolvedValue({ items: [
      item({}), item({ item_id: 'fit_2', agent_id: 'fed_fit_2', available: false }), item({ item_id: 'fit_3', agent_id: null }),
    ] });
  });

  it('adds the usable agents of other instances, each with its owner and instance', async () => {
    const agents = [helper, ...await acceptedAgents()];
    expect(agents.map((agent) => agent.agent_id)).toEqual(['helper', 'fed_fit_1']);
    expect(agents[1].remote_agent).toMatchObject({ name: 'Travel', owner_name: 'Alice Example', instance: 'cognis.example.org' });
    // Choosing it is up to the person, and never in a project.
    expect(preferredNewChatAgentId([agents[1], helper], ['fed_fit_1'])).toBe('helper');
    expect(quickChatAgents(agents, null).map((agent) => agent.agent_id)).toContain('fed_fit_1');
    expect(quickChatAgents(agents, 'proj_1').map((agent) => agent.agent_id)).not.toContain('fed_fit_1');
  });

  it('asks nothing while federation is off, and never fails', async () => {
    mocks.active = false;
    expect(await acceptedAgents()).toEqual([]);
    expect(mocks.items).not.toHaveBeenCalled();
    expect(mocks.external).not.toHaveBeenCalled();
    mocks.active = true;
    mocks.items.mockRejectedValue(new Error('offline'));
    mocks.external.mockRejectedValue(new Error('offline'));
    expect(await acceptedAgents()).toEqual([]);
  });

  it('adds the external agents that are ready, with their host, also when the shared ones cannot be read', async () => {
    const external = (over: Partial<ExternalAgent>) => ({
      external_agent_id: 'fxa_1', agent_id: 'fed_fxa_1', name: 'Timetable', status: 'ready', card: { host: 'agent.example.net' }, ...over,
    }) as ExternalAgent;
    mocks.external.mockResolvedValue([external({}), external({ agent_id: 'fed_fxa_2', status: 'review' }), external({ agent_id: 'fed_fxa_3', status: 'unavailable' })]);
    mocks.items.mockRejectedValue(new Error('offline'));
    const [agent, ...others] = await acceptedAgents();
    expect(others).toEqual([]);
    expect(agent.remote_agent).toMatchObject({ name: 'Timetable', instance: 'agent.example.net', is_external: true });
    expect(agent.description).toContain('agent.example.net');
    expect(preferredNewChatAgentId([agent, helper], ['fed_fxa_1'])).toBe('helper');
  });
});
