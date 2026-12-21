import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';

import type { AgentStripEntry } from '$lib/dashboard/home';
import type { Agent, Conversation } from '$lib/types/api';
import AgentsDock from './AgentsDock.svelte';

const agent = (id: string, name: string) => ({
  agent_id: id, name, display_name: name, avatar_url: null, status: 'active', agent_type: 'primary',
}) as Agent;
const chat = (id: string, overrides: Partial<Conversation> = {}) => ({
  conversation_id: `chat-${id}`, agent_id: id, status: 'active', pending_notification_types: [], has_unread: false,
  has_active_turn: false, last_message_at: '2026-12-16T09:00:00Z', last_read_at: null,
  context: { type: 'web', ref: null, platform_data: { kind: 'agent_direct' }, memory_labels: {} },
  ...overrides,
}) as Conversation;
const entry = (id: string, name: string, conversation: Conversation | null): AgentStripEntry => ({
  agent: agent(id, name), conversation, lastActivity: 0,
});

describe('Agents dock', () => {
  it('shows what each direct chat is doing the way the chat list does', () => {
    render(AgentsDock, {
      entries: [
        entry('atlas', 'Atlas', chat('atlas', { has_active_turn: true })),
        entry('forge', 'Forge', chat('forge', { pending_notification_types: ['gate'] })),
        entry('vela', 'Vela', chat('vela', { has_unread: true })),
        entry('iris', 'Iris', chat('iris')),
        entry('nova', 'Nova', null),
      ],
      onSelectAgent: () => undefined,
    });

    const button = (name: RegExp) => screen.getByRole('button', { name });
    expect(within(button(/Atlas, working/)).getByTestId('activity-avatar-orbit')).toBeInTheDocument();
    expect(within(button(/Forge, Waiting for approval/)).getByTestId('activity-avatar-attention')).toBeInTheDocument();
    expect(within(button(/Vela, unread/)).getByTestId('activity-avatar-unread')).toBeInTheDocument();
    for (const quiet of [/^Chat with Iris$/, /^Chat with Nova$/]) {
      const quietButton = button(quiet);
      expect(within(quietButton).queryByTestId('activity-avatar-orbit')).not.toBeInTheDocument();
      expect(within(quietButton).queryByTestId('activity-avatar-attention')).not.toBeInTheDocument();
      expect(within(quietButton).queryByTestId('activity-avatar-unread')).not.toBeInTheDocument();
    }
  });

  it('keeps the order it is given and a chat that is open counts as read', () => {
    render(AgentsDock, {
      entries: [entry('vela', 'Vela', chat('vela', { has_unread: true })), entry('atlas', 'Atlas', chat('atlas'))],
      openConversationIds: ['chat-vela'],
      onSelectAgent: () => undefined,
    });

    expect(screen.getAllByRole('button').map((item) => item.getAttribute('aria-label'))).toEqual(['Chat with Vela', 'Chat with Atlas']);
  });

  it('opens the agent that is pressed', async () => {
    const onSelectAgent = vi.fn();
    const atlas = entry('atlas', 'Atlas', chat('atlas'));
    render(AgentsDock, { entries: [atlas], onSelectAgent });

    await fireEvent.click(screen.getByRole('button', { name: /Atlas/ }));

    expect(onSelectAgent).toHaveBeenCalledWith(atlas.agent);
  });
});
