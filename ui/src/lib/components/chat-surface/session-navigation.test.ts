import { describe, expect, it } from 'vitest';
import { conversationTimelineScope, type WorkstreamRef } from '$lib/chat-v2/types';
import { SessionNavigation } from './session-navigation.svelte';

function child(key: string, sessionId: string): WorkstreamRef {
  return {
    key, root_key: 'root', parent_key: 'root', kind: 'delegate', edge_kind: 'delegate', ordinal: 1,
    conversation_id: 'conversation-a', session_id: sessionId, event_store_session_id: sessionId,
    title: `Delegate ${key}`, agent_id: 'engineer', status: 'completed', current: true, superseded: false,
  };
}

describe('SessionNavigation', () => {
  it('goes back from a child of the root to the conversation, not to a sibling opened before it', async () => {
    const navigation = new SessionNavigation({
      controller: () => null,
      rootConversationId: () => 'conversation-a',
      rootScope: () => conversationTimelineScope('conversation-a'),
      activeSessionId: () => 'session-root',
    });
    expect(await navigation.view('session-a', child('a', 'session-a'))).toBe(true);
    expect(await navigation.view('session-b', child('b', 'session-b'))).toBe(true);
    expect(navigation.selected?.sessionId).toBe('session-b');

    await navigation.back();

    expect(navigation.selected).toBeNull();
    expect(navigation.scope.key).toBe('conversation:conversation-a');
  });
});
