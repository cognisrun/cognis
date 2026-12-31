import { openMiniChat } from '$lib/chat/mini-chat';
import type { DocumentExplainer } from '$lib/feedback/document-explainer';
import { explainRequest } from './anchor';
import { sideThreadApi } from './api';

/** Start an explanation of a document selection and show it in a mini chat next to the selection. */
export const explainDocument: DocumentExplainer = async (candidate, source, anchor) => {
  const request = source.kind === 'document' ? explainRequest(candidate, source) : null;
  if (!request || source.kind !== 'document') throw new Error('Select text to explain.');
  const thread = await sideThreadApi.createDocumentSideThread(source.content_ref, { kind: 'explain', ...request });
  openMiniChat({
    href: `/chat/${encodeURIComponent(thread.conversation_id)}`, sideThreadId: thread.thread_id,
    title: 'Explanation', context: request.quote, anchor,
  });
};
