import {
  conversationTimelineScope,
  sessionTimelineScope,
  type TimelineScope,
} from '$lib/chat-v2/types';

/**
 * Session selection is a subtree scope. Work resolves the selected session
 * and every authorized descendant, not an exact-session-only filter.
 */
export function selectedWorkSubtreeScope(
  conversationId: string,
  sessionId: string | null,
): TimelineScope {
  return sessionId
    ? sessionTimelineScope(sessionId, conversationId)
    : conversationTimelineScope(conversationId);
}
