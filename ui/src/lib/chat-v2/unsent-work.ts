import { DocumentDrafts } from '$lib/offline/document-drafts';
import { hydrateComposer } from './composer-hydration';
import { createIndexedDbChatV2Outbox } from './outbox';
import { pendingOutboxEntries } from './outbox-send';

/**
 * Whether a conversation has input the user has not sent yet: a composer draft (text, files or
 * feedback) or messages queued in the durable outbox. Storage that cannot be read counts as
 * holding work, so a caller never leaves a message unsent because of a failed check.
 */
export async function conversationHoldsUnsentWork(conversationId: string): Promise<boolean> {
  try {
    const { input, legacy } = hydrateComposer(new DocumentDrafts(), conversationId);
    if (input.text.trim() || input.attachments.length || input.feedback || legacy.length) return true;
    if (typeof indexedDB === 'undefined') return false;
    return (await pendingOutboxEntries(createIndexedDbChatV2Outbox(), conversationId)).length > 0;
  } catch {
    return true;
  }
}
