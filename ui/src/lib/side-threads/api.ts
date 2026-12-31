import { request } from '$lib/chat-v2/api';
import type { AttachmentRef } from '$lib/types/api';
import type { CreateExplainRequest, SideThread } from './types';

/** Side-thread REST client. Loaded lazily with the store, never on the chat critical path. */
export const sideThreadApi = {
  createSideThread(conversationId: string, payload: CreateExplainRequest): Promise<SideThread> {
    return request<SideThread>(
      `/api/v1/conversations/${encodeURIComponent(conversationId)}/side-threads`,
      { method: 'POST', body: JSON.stringify(payload) },
    );
  },

  createDocumentSideThread(contentRef: string, payload: CreateExplainRequest): Promise<SideThread> {
    return request<SideThread>(
      `/api/v1/documents/${encodeURIComponent(contentRef)}/side-threads`,
      { method: 'POST', body: JSON.stringify(payload) },
    );
  },

  async listSideThreads(conversationId: string, signal?: AbortSignal): Promise<SideThread[]> {
    const response = await request<{ threads: SideThread[] }>(
      `/api/v1/conversations/${encodeURIComponent(conversationId)}/side-threads`,
      { signal },
    );
    return response.threads;
  },

  /** Rejects with a 409 ChatV2ApiError when follow-ups are not allowed. */
  sendSideThreadMessage(threadId: string, content: string, attachments: AttachmentRef[] = []): Promise<SideThread> {
    const refs = attachments.map(({ upload_progress, upload_state, upload_error, ...ref }) => ref);
    return request<SideThread>(
      `/api/v1/side-threads/${encodeURIComponent(threadId)}/messages`,
      { method: 'POST', body: JSON.stringify({ content, attachments: refs }) },
    );
  },
};

/** What a conversation's side-thread store needs; documents start theirs without one. */
export type SideThreadApi = Omit<typeof sideThreadApi, 'createDocumentSideThread'>;
