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
  it('puts the router suggestions first and leaves the chosen agent out', () => {
    const eligible = [agent('a'), agent('b'), agent('c'), agent('d')];
    const { suggested, others } = quickChatAgentChoices(eligible, [{ agent_id: 'c' }, { agent_id: 'a' }, { agent_id: 'gone' }], 'a');
    expect(suggested.map((item) => item.agent_id)).toEqual(['c']);
    expect(others.map((item) => item.agent_id)).toEqual(['b', 'd']);
  });
});
