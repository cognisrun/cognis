import { afterEach, describe, expect, it } from 'vitest';

import { mergeConversationRowPatch, mergeSidebarConversationRows } from '$lib/chat-page';
import { forgetConversationReads, recordConversationRead } from '$lib/dashboard/conversation-read';
import { conversationFixture } from '$lib/testing/conversation-fixture';

const unread = conversationFixture({
  conversation_id: 'conversation-1',
  has_unread: true,
  last_message_at: '2026-08-24T12:01:00Z',
  last_read_at: '2026-08-24T11:00:00Z',
});

describe('sidebar rows after a read from this page', () => {
  afterEach(forgetConversationReads);

  it('keeps the chat read when a list from before the read replaces the rows', () => {
    recordConversationRead('conversation-1', '2026-08-24T12:01:05Z');
    const [row] = mergeSidebarConversationRows([], [unread], { reset: true });
    expect(row).toMatchObject({ has_unread: false, last_read_at: '2026-08-24T12:01:05Z' });
  });

  it('shows a message newer than the read as unread', () => {
    recordConversationRead('conversation-1', '2026-08-24T12:01:05Z');
    const [row] = mergeSidebarConversationRows([], [{ ...unread, last_message_at: '2026-08-24T12:02:00Z' }], { reset: true });
    expect(row.has_unread).toBe(true);
    expect(mergeConversationRowPatch({ ...unread, has_unread: false }, { last_message_at: '2026-08-24T12:03:00Z' }).has_unread).toBe(true);
  });
});
