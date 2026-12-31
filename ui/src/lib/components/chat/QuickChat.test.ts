import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { api } from '$lib/api/client';
import { openQuickChat, quickChatRequest } from '$lib/chat/quick-chat';
import type { Agent } from '$lib/types/api';
import QuickChat from './QuickChat.svelte';

const mocks = vi.hoisted(() => ({ send: vi.fn(), open: vi.fn() }));
vi.mock('$lib/chat/quick-chat-send', () => ({ sendQuickChat: mocks.send, openStartedConversation: mocks.open }));
vi.mock('$lib/chat/new-chat-agents', () => ({ acceptedAgents: async () => [] }));

const helper = { agent_id: 'helper', name: 'Helper', agent_type: 'primary', status: 'active' } as Agent;

describe('a quick chat', () => {
  afterEach(() => vi.restoreAllMocks());

  it('sends what somebody wrote before the agents were loaded', async () => {
    let loaded: (agents: Agent[]) => void = () => undefined;
    vi.spyOn(api.agents, 'listAll').mockReturnValue(new Promise((resolve) => { loaded = resolve; }));
    vi.spyOn(api.projects, 'list').mockResolvedValue([]);
    mocks.send.mockResolvedValue('conv_1');
    const onClose = vi.fn();
    openQuickChat({ agentId: 'helper', projectId: null });
    render(QuickChat, { request: get(quickChatRequest)!, onClose });

    await fireEvent.input(screen.getByRole('textbox', { name: /message/i }), { target: { value: 'Hello' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Start conversation' }));
    expect(mocks.send).not.toHaveBeenCalled();
    expect(screen.queryByRole('alert')).toBeNull();

    loaded([helper]);
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(mocks.send).toHaveBeenCalledWith(expect.objectContaining({ text: 'Hello', agentId: 'helper' }));
  });
});
