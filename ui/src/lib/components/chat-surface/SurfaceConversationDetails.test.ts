import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import SurfaceConversationDetails from './SurfaceConversationDetails.svelte';
import type { ConversationController } from '$lib/chat-v2/conversation-controller.svelte';

const requests = vi.hoisted(() => ({ detail: vi.fn(), update: vi.fn(), projects: vi.fn() }));
vi.mock('$lib/stores/confirm', () => ({ confirmAction: vi.fn(async () => true) }));
vi.mock('$lib/api/client', () => ({
  api: {
    conversations: { detail: requests.detail, update: requests.update },
    projects: { list: requests.projects },
  },
  asApiError: (error: unknown) => error,
}));

const conversation = {
  conversation_id: 'conversation-one', agent_id: 'agent', active_session_id: 'session-root',
  project_id: null, visibility: 'private', is_readonly_for_caller: false, context: { type: 'web' },
};

function controller(): ConversationController {
  return {
    conversationId: 'conversation-one',
    current: true,
    summary: { conversation_id: 'conversation-one', agent_id: 'agent', project_id: null, active_session_id: 'session-root' },
    agent: { agent_id: 'agent', name: 'agent', display_name: 'Ada' },
    runtime: null,
    watchRuntime: () => () => undefined,
  } as unknown as ConversationController;
}

describe('SurfaceConversationDetails', () => {
  beforeEach(() => {
    requests.detail.mockReset().mockResolvedValue(conversation);
    requests.projects.mockReset().mockResolvedValue([
      { project_id: 'project-alpha', name: 'Alpha', status: 'active', caller_role: 'owner', grants: [] },
    ]);
    requests.update.mockReset().mockImplementation(async (id: string, patch: Record<string, unknown>) => ({ ...conversation, conversation_id: id, ...patch }));
  });

  it('moves the chat to another project from the window inspector, as the conversation page does', async () => {
    render(SurfaceConversationDetails, { controller: controller() });

    await fireEvent.click(await screen.findByTestId('conversation-project-chip'));
    await fireEvent.click(await screen.findByRole('option', { name: 'Alpha' }));

    await waitFor(() => expect(requests.update).toHaveBeenCalledWith('conversation-one', { project_id: 'project-alpha' }));
    await waitFor(() => expect(screen.getByTestId('conversation-project-chip')).toHaveTextContent('Alpha'));
    expect(screen.getByTestId('conversation-visibility-private')).toBeInTheDocument();
  });
});
