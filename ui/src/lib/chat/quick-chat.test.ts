import { describe, expect, it } from 'vitest';

import type { Agent } from '$lib/types/api';
import { profileChoiceFor, quickChatAgentChoices } from './quick-chat';

const agent = (id: string) => ({ agent_id: id, name: id }) as Agent;

describe('profile choice of the quick composer', () => {
  it('keeps a pick while its agent stays chosen', () => {
    const picked = { agentId: 'alpha', profileId: 'deep', mode: null } as const;
    expect(profileChoiceFor(picked, 'alpha')).toBe(picked);
  });
  it('starts again from Auto/default when the agent changes', () => {
    expect(profileChoiceFor({ agentId: 'alpha', profileId: 'deep', mode: 'default' }, 'beta'))
      .toEqual({ agentId: 'beta', profileId: '', mode: null });
  });
});

describe('agents offered next to the chosen one', () => {
  it('lists the chosen agent first, then the router suggestions, then the rest', () => {
    const eligible = [agent('a'), agent('b'), agent('c'), agent('d')];
    const { chosen, suggested, others } = quickChatAgentChoices(eligible, [{ agent_id: 'c' }, { agent_id: 'a' }, { agent_id: 'gone' }], 'a');
    expect(chosen?.agent_id).toBe('a');
    expect(suggested.map((item) => item.agent_id)).toEqual(['c']);
    expect(others.map((item) => item.agent_id)).toEqual(['b', 'd']);
  });
});
