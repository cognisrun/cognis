import { describe, expect, it } from 'vitest';
import { selectedWorkSubtreeScope } from './inspectorTreeNavigation';

describe('inspector tree navigation', () => {
  it('uses the selected session as a subtree scope', () => {
    expect(selectedWorkSubtreeScope('conversation-a', null)).toEqual({
      key: 'conversation:conversation-a',
      kind: 'conversation',
      conversation_id: 'conversation-a',
    });
    expect(selectedWorkSubtreeScope('conversation-a', 'session-child')).toEqual({
      key: 'session:session-child',
      kind: 'session',
      session_id: 'session-child',
      conversation_id: 'conversation-a',
    });
  });
});
