import { describe, expect, it } from 'vitest';
import type { Agent, BackgroundWorkItem, Conversation } from '$lib/types/api';
import { dockAgentEntry } from './dock-entries';

const agent = { agent_id: 'ada', name: 'ada', display_name: 'Ada' } as unknown as Agent;

function chat(id: string, patch: Partial<Conversation> = {}): Conversation {
  return {
    conversation_id: id, agent_id: 'ada', has_active_turn: false, has_unread: false, last_message_at: null,
    pending_notification_types: [], context: { type: 'web' }, ...patch,
  } as unknown as Conversation;
}

function entry(chats: Conversation[], topics: Conversation[], work: BackgroundWorkItem[] = []) {
  return dockAgentEntry({ agent, directActivity: 0, chats, topics, work, openConversationIds: [] }, 1_000).state;
}

describe('dockAgentEntry', () => {
  const idleMain = chat('main');

  it('stays quiet while only a topic chat or its worker runs', () => {
    const running = { item_id: 'w', agent_id: 'ada', controller_conversation_id: 'topic', status: 'running' } as unknown as BackgroundWorkItem;
    const state = entry([idleMain], [chat('topic', { has_active_turn: true })], [running]);
    expect(state.active).toBe(false);
    expect(state.background).toBe(false);
  });

  it('shows the ring while the main chat runs', () => {
    expect(entry([chat('main', { has_active_turn: true })], []).active).toBe(true);
  });

  it('shows no unread dot while the main chat is open and one while it is minimised', () => {
    const unread = chat('main', { has_unread: true, last_message_at: '2026-12-23T10:23:00Z' });
    const state = (openConversationIds: string[]) => dockAgentEntry(
      { agent, directActivity: 0, chats: [unread], topics: [], work: [], openConversationIds }, 1_000,
    ).state;

    expect(state(['main']).unread).toBe(false);
    expect(state([]).unread).toBe(true);
  });

  it.each<[string, Partial<Conversation>]>([
    ['is unread', { has_unread: true, last_message_at: '2026-12-23T10:23:00Z' }],
    ['waits for approval', { has_active_turn: true, pending_notification_types: ['escalation'] }],
    ['waits for an answer', { pending_notification_types: ['step_question'] }],
  ])('shows nothing of a topic chat that %s', (_, patch) => {
    expect(entry([idleMain], [chat('topic', patch)])).toMatchObject({
      active: false, background: false, attention: false, unread: false, error: false, label: 'No new activity',
    });
  });

  it('shows an approval the main chat waits for', () => {
    const state = entry([chat('main', { pending_notification_types: ['escalation'] })], []);
    expect(state.error || state.attention).toBe(true);
  });
});
