import { ApiError, request } from '$lib/api/client';
import { apiUrl } from '$lib/config';
import { actionRunsParams, type ActionRun, type DocumentActionClient } from '$lib/components/rich/actions';
import type { DocumentChatClient } from '$lib/components/rich/document-chat';
import type { DocumentChange, DocumentDataClient } from '$lib/components/rich/live-data';
import type { DocumentAudioClient } from '$lib/document-audio';
import type {
  FeedbackAnchor, FeedbackEntryVersion, FeedbackTextRequest, FeedbackThread, FeedbackThreadPage, ResolvedFeedbackSource,
  ScopedCanonicalFeedbackText,
} from '$lib/feedback/types';
import type { AudioJob, DocumentAudioContext, IncomingItem } from '$lib/types/api';
import { wsClient } from '$lib/ws/client';

export interface SharedSource {
  content_ref: string;
  /** Its place in the history of the document. */
  revision: number;
  latest_revision: number;
  is_latest: boolean;
  format: 'rich' | 'markdown' | 'text' | 'html' | 'pdf' | 'image' | 'binary';
  mime_type: string;
  title: string;
  /** Null when it is not text, or too long to show. */
  content: string | null;
  rich_payload: Record<string, unknown> | null;
}
/** One entry in the history of a shared document. */
export interface SharedRevision {
  content_ref: string; revision: number; title: string | null; author: string | null; created_at: string | null; is_latest: boolean;
}
export type ExportFormat = 'original' | 'pdf' | 'html' | 'markdown';

/** Whether an error says that the reader has no access any more, not only at the moment. */
export function accessEnded(error: unknown): boolean {
  return error instanceof ApiError && error.status === 410;
}

/** Whether it is a file in the answer of a remote agent. It opens like a document and has nothing but its content. */
export function isAnswerFile(itemId: string): boolean {
  return itemId.startsWith('a2ar_');
}

/** Where a shared document opens, or one of its older revisions. */
export function sharedDocumentHref(itemId: string, revision?: string | null): string {
  return `/library/shared/${encodeURIComponent(itemId)}${revision ? `?${new URLSearchParams({ revision })}` : ''}`;
}

/** The same text for equal values, whatever the order of their properties, with uploads named by their file. */
function canonical(value: unknown, files: ReadonlyMap<string, string>): string {
  return JSON.stringify(value, (_name, item: unknown) => typeof item === 'string' ? files.get(item) ?? item
    : item && typeof item === 'object' && !Array.isArray(item)
      ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => (a < b ? -1 : 1))) : item);
}
type WantedRun = Parameters<DocumentActionClient['run']>[2];
/** The owner's instance looks for a run with the key before it refuses for one of these, so there is none. */
const NOTHING_RAN = new Set(['invalid_upload', 'file_not_allowed', 'action_changed']);

/**
 * A document of another instance, read through this one. The browser never contacts the owner's
 * instance: every address here is a route of this instance, which asks the owner for each request.
 */
export class SharedDocumentClient {
  private readonly item: string;
  /**
   * Runs that were asked for and may have started there, by what they asked for. `answer` is there while
   * the request is under way; afterwards an entry stays only if no answer told what became of it.
   */
  private readonly unsettled = new Map<string, { id: string; input: WantedRun; answer: Promise<ActionRun> | null }>();
  /** The file behind each upload: choosing it again in a new form uploads it again, under another ID. */
  private readonly files = new Map<string, string>();
  /**
   * `ended` hears about the first answer that says the access ended. With a `revision`, everything is about that
   * one of the document's revisions, and otherwise about the current one.
   */
  constructor(private readonly itemId: string, private readonly ended: () => void = () => {}, private readonly revision: string | null = null) {
    this.item = `/api/v1/federation/items/${encodeURIComponent(itemId)}`;
  }
  /** The same for one revision, whether it is the current one or not. */
  at(revision: string): SharedDocumentClient { return new SharedDocumentClient(this.itemId, this.ended, revision); }
  private url(part: string): string {
    const which = this.revision ? `${part.includes('?') ? '&' : '?'}${new URLSearchParams({ revision: this.revision })}` : '';
    return `${this.item}/document/${part}${which}`;
  }
  private async call<T>(part: string, body?: unknown, method = 'POST'): Promise<T> {
    try {
      return await request<T>(this.url(part), body === undefined ? {} : { method, body: JSON.stringify(body) });
    } catch (error) {
      if (accessEnded(error)) this.ended();
      throw error;
    }
  }

  open(): Promise<IncomingItem> { return request(this.item); }
  accept(): Promise<IncomingItem> { return request(`${this.item}/accept`, { method: 'POST' }); }
  /** Whether the reader still has access. Asks nothing about the content. */
  async recheck(): Promise<void> {
    if ((await this.open()).status !== 'accepted') this.ended();
  }

  source(): Promise<SharedSource> { return this.call('source'); }
  /** All revisions that the reader can open, the newest first. */
  async revisions(): Promise<SharedRevision[]> { return (await this.call<{ items: SharedRevision[] }>('revisions')).items; }
  mediaUrl(mediaKey: string): string { return apiUrl(this.url(`media/${encodeURIComponent(mediaKey)}`)); }
  bytesUrl(): string { return apiUrl(this.url('source/bytes')); }
  downloadUrl(format: ExportFormat): string { return apiUrl(this.url(`source/download?format=${format}`)); }

  data(): DocumentDataClient {
    return {
      details: () => this.call('details'),
      definition: () => this.call('definition'),
      evaluate: (params, page) => this.call(`data?${new URLSearchParams({ params: JSON.stringify(params), ...(page ? { page } : {}) })}`),
      customSource: artifactId => this.call(`custom-sources/${encodeURIComponent(artifactId)}`),
      customAsset: async (artifactId, signal) => {
        const response = await fetch(apiUrl(this.url(`custom-assets/${encodeURIComponent(artifactId)}`)), { credentials: 'same-origin', signal });
        if (!response.ok) throw new Error('This asset is not available.');
        return response.blob();
      },
      watch: changed => this.watch(changed),
    };
  }
  /** What the owner's instance announces about the open document, passed on by this one: that it changed, not how. */
  watch(changed: (event: DocumentChange) => void): () => void {
    const viewId = crypto.randomUUID();
    const unsubscribe = wsClient.subscribe(event => {
      if (event.type !== 'document_changed' || event.view_id !== viewId) return;
      changed(event);
      // The next read says why, and the reader leaves the page when the access ended.
      if (event.unavailable) void this.source().catch(() => {});
    });
    const unwatch = wsClient.watchSharedDocument(viewId, this.itemId);
    return () => { unwatch(); unsubscribe(); };
  }

  /** Recordings are made on the owner's instance and played through this one. */
  audio(): DocumentAudioClient {
    const playable = (job: AudioJob): AudioJob => ({ ...job, parts: job.parts.map(part => ({ ...part, audio_url: apiUrl(part.audio_url) })) });
    return {
      context: async () => {
        const context = await this.call<DocumentAudioContext>('audio');
        return { ...context, jobs: context.jobs.map(playable) };
      },
      estimates: () => this.call('audio/estimates'),
      create: async payload => playable(await this.call('audio', payload)),
      get: async id => playable(await this.call(`audio/${encodeURIComponent(id)}`)),
      cancel: () => Promise.reject(new Error('Only the owner can cancel this.')),
    };
  }

  chat(): DocumentChatClient {
    return {
      state: () => this.call('chat'),
      send: (id, message) => this.call(`chat/messages?${new URLSearchParams({ deliverable_id: id })}`, message),
    };
  }

  actions(): DocumentActionClient {
    return {
      list: (_id, query) => {
        const params = new URLSearchParams(actionRunsParams(query));
        return this.call(`action-runs${params.size ? `?${params}` : ''}`);
      },
      run: (id, action, input) => this.run(id, action, input),
      upload: async (id, action, input, key, slot, file, progress) => {
        const { uploadActionFile } = await import('$lib/components/rich/action-upload');
        const query = new URLSearchParams({ deliverable_id: id, idempotency_key: key, filename: file.name, slot: String(slot) });
        const uploaded = await uploadActionFile(apiUrl(this.url(`actions/${encodeURIComponent(action)}/uploads/${encodeURIComponent(input)}?${query}`)), file, progress);
        const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', await file.arrayBuffer()));
        this.files.set(uploaded.artifact_id, JSON.stringify([file.name, file.type, ...digest]));
        return uploaded;
      },
      file: async (_id, run, artifact) => ({
        url: apiUrl(this.url(`action-runs/${encodeURIComponent(run)}/files/${encodeURIComponent(artifact)}`)),
      }),
      fix: {
        load: run => this.call(`action-runs/${encodeURIComponent(run)}/fix`),
        send: (run, body) => this.call(`action-runs/${encodeURIComponent(run)}/fix`, { body }),
      },
    };
  }

  /**
   * Asking for the same again, from any control, joins the request that is under way, or repeats the
   * unanswered one as it was, so the action runs once. The viewer may have moved on to a newer revision:
   * that is the same request, and it still names the old one, so an action that changed is not run.
   */
  private run(id: string, action: string, input: WantedRun): Promise<ActionRun> {
    const { idempotency_key: _key, ...wanted } = input;
    const asked = canonical([action, wanted], this.files);
    const earlier = this.unsettled.get(asked);
    if (earlier?.answer) return earlier.answer;
    const entry = { id: earlier?.id ?? id, input: earlier?.input ?? input, answer: null as Promise<ActionRun> | null };
    entry.answer = this.call<ActionRun>(`actions/${encodeURIComponent(action)}/runs?${new URLSearchParams({ deliverable_id: entry.id })}`,
      entry.input).then(run => {
      this.unsettled.delete(asked);
      return run;
    }, (error: unknown) => {
      // Most refusals settle only a first attempt. Later they can come before the key was looked at.
      const refused = error instanceof ApiError && error.status >= 400 && error.status < 500;
      if (refused && (!earlier || NOTHING_RAN.has(error.code))) this.unsettled.delete(asked);
      else entry.answer = null;
      throw error;
    });
    this.unsettled.set(asked, entry);
    return entry.answer;
  }

  resolve(): Promise<ResolvedFeedbackSource> { return this.call('sources/resolve'); }
  text(wanted: FeedbackTextRequest): Promise<ScopedCanonicalFeedbackText> { return this.call('sources/text', wanted); }
  threads(cursor?: string): Promise<FeedbackThreadPage> {
    return this.call(`threads${cursor ? `?${new URLSearchParams({ cursor })}` : ''}`);
  }
  /** Repeat it with the same key after a lost answer: the comment is stored once. */
  comment(creation_key: string, anchor: FeedbackAnchor, body: string): Promise<FeedbackThread> {
    return this.call('threads', { creation_key, anchor, body });
  }
  reply(thread: FeedbackThread, creation_key: string, body: string): Promise<FeedbackEntryVersion> {
    return this.call(`threads/${encodeURIComponent(thread.thread_id)}/entries`, {
      creation_key, expected_thread_version: thread.version, reply_to_entry_id: thread.entries.at(-1)?.entry_id ?? null, body,
    });
  }
  edit(entry: FeedbackEntryVersion, body: string): Promise<FeedbackEntryVersion> {
    return this.call(`entries/${encodeURIComponent(entry.entry_id)}`, { expected_version: entry.version, body }, 'PUT');
  }
  /** Resolve or reopen a discussion that the reader started. */
  setState(thread: FeedbackThread, state: FeedbackThread['state']): Promise<FeedbackThread> {
    return this.call(`threads/${encodeURIComponent(thread.thread_id)}/resolution`, { expected_version: thread.version, state, reason: '' });
  }
  /** Remove a discussion that the reader started. */
  remove(thread: FeedbackThread, reason: string): Promise<FeedbackThread> {
    return this.call(`threads/${encodeURIComponent(thread.thread_id)}/moderation`, { expected_version: thread.version, action: 'hide', reason });
  }
}
