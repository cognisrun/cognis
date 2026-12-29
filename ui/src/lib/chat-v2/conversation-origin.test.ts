import { describe, expect, it } from 'vitest';

import type { Conversation } from '$lib/types/api';
import { conversationOrigin } from './conversation-origin';

const conversation = (overrides: Record<string, unknown>) => overrides as unknown as Conversation;

describe('conversationOrigin', () => {
  it('links a task chat and a task step chat to their task', () => {
    for (const kind of ['task', 'task_step']) {
      expect(conversationOrigin(conversation({
        conversation_state: { conversation_kind: kind, linked_task_id: 'task-7', task: { task_id: 'task-7', title: ' Release review ' } },
      }))).toEqual({ kind: 'task', taskId: 'task-7', title: 'Release review' });
    }
  });

  it('has no origin for a plain chat or a task link the server did not resolve', () => {
    expect(conversationOrigin(conversation({ conversation_state: { conversation_kind: 'normal', linked_task_id: null } }))).toBeNull();
    expect(conversationOrigin(conversation({}))).toBeNull();
  });

  it('names the controller of a managed conversation and links it only when the server validated it', () => {
    const managed = { channel: 'agent_work', controller_agent_id: 'agent-a', controller_conversation_id: 'conv-parent' };
    expect(conversationOrigin(conversation({ managed_agent: managed, root_controller_conversation_id: 'conv-root' })))
      .toEqual({ kind: 'managed', controllerAgentId: 'agent-a', parentConversationId: 'conv-parent' });
    expect(conversationOrigin(conversation({ managed_agent: managed, root_controller_conversation_id: null })))
      .toEqual({ kind: 'managed', controllerAgentId: 'agent-a', parentConversationId: null });
  });

  it('does not treat an external channel as controlled work', () => {
    expect(conversationOrigin(conversation({ managed_agent: { channel: 'agent_work', kind: 'channel' } }))).toBeNull();
  });
});
