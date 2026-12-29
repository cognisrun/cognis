import { request } from '$lib/api/client';
import { offlineCache } from '$lib/offline/cache';
import type { LinkPreviewItem } from '$lib/types/api';

/**
 * Links to Cognis documents and apps in messages, and what they show.
 *
 * The server (`cognis/core/link_previews.py`) owns which links count and what the
 * reader may see; this module recognizes the same shapes so only real candidates
 * reach it, and batches and caches the answers so a chat window costs one request.
 */

export interface CognisLink {
  kind: 'document' | 'app';
  id: string;
}

const DOCUMENT_ID = '(?:dlv|art)_[0-9a-f]{32}';
const DOCUMENT_PATH = new RegExp(`^/(?:d|library/(?:deliverable|artifact))/(${DOCUMENT_ID})/?$`);
const APP_PATH = /^\/apps\/(pcfg_[A-Za-z0-9_-]{1,64})\/?$/;

/** The Cognis document or app a link opens; null for anything else, links to other sites included. */
export function classifyCognisLink(href: string, origin: string): CognisLink | null {
  let url: URL;
  try {
    url = new URL(href, origin);
  } catch {
    return null;
  }
  if (url.origin !== new URL(origin).origin) return null;
  const document = DOCUMENT_PATH.exec(url.pathname);
  if (document) return { kind: 'document', id: document[1] };
  const app = APP_PATH.exec(url.pathname);
  return app ? { kind: 'app', id: app[1] } : null;
}

/** The second line of a chip: the link's own text, else the document title, never a repeat of the name or a URL. */
export function linkSubtitle(item: LinkPreviewItem, linkText: string): string | null {
  const name = (item.app?.title ?? item.document?.title ?? '').trim().toLocaleLowerCase();
  const candidates = [linkText, item.app ? item.document?.title : null];
  for (const candidate of candidates) {
    const text = (candidate ?? '').replace(/\s+/g, ' ').trim();
    if (!text || text.toLocaleLowerCase() === name) continue;
    if (/^(?:https?:\/\/|\/)/.test(text) || new RegExp(`^${DOCUMENT_ID}$`).test(text)) continue;
    return text;
  }
  return null;
}

type Fetcher = (links: string[]) => Promise<LinkPreviewItem[]>;

const fetchPreviews: Fetcher = async (links) => {
  const response = await request<{ items: LinkPreviewItem[] }>('/api/v1/link-previews', {
    method: 'POST',
    // A lookup sent as POST for its body size; it changes nothing the metadata reads cache.
    readOnly: true,
    body: JSON.stringify({ links }),
  });
  return response.items;
};

const MAX_BATCH = 100;
// Access and titles change rarely; a chat re-render or a scroll back should not ask again.
const CACHE_MS = 5 * 60_000;
// A long-lived tab forgets the oldest answers rather than every link it ever showed.
const MAX_CACHED = 1000;
const MAX_KNOWN = 300;

/**
 * Resolves links in batches: every request made in the same task goes out as one call,
 * and answers stay cached for a few minutes. A failed batch is not cached.
 */
export function createLinkPreviewResolver(fetcher: Fetcher = fetchPreviews, now: () => number = Date.now) {
  const cache = new Map<string, { at: number; value: Promise<LinkPreviewItem> }>();
  // Answers already in, so a re-render can draw the chip at once instead of flashing the link.
  const settled = new Map<string, LinkPreviewItem>();
  // The last answer seen for a link, kept on the device: a chat drawn again shows it while the current one loads.
  const known = new Map<string, LinkPreviewItem>();
  const knownListeners = new Set<() => void>();
  let generation = 0;
  function learn(item: LinkPreviewItem): void {
    known.delete(item.link);
    known.set(item.link, item);
    while (known.size > MAX_KNOWN) known.delete(known.keys().next().value as string);
  }
  let queue: Array<{
    href: string;
    generation: number;
    resolve: (item: LinkPreviewItem) => void;
    reject: (error: unknown) => void;
  }> = [];

  function flush(): void {
    const pending = queue;
    queue = [];
    for (let start = 0; start < pending.length; start += MAX_BATCH) {
      const batch = pending.slice(start, start + MAX_BATCH);
      fetcher(batch.map((entry) => entry.href)).then(
        (items) => {
          const byLink = new Map(items.map((item) => [item.link, item]));
          for (const entry of batch) {
            const item = byLink.get(entry.href);
            // Asked for the previous account: its answer must not reach this one.
            if (entry.generation !== generation) entry.reject(new Error('Link previews were cleared'));
            else if (item) entry.resolve(item);
            else entry.reject(new Error('Not a Cognis link'));
          }
        },
        (error) => {
          for (const entry of batch) entry.reject(error);
        },
      );
    }
  }

  return {
    /** The cached answer for a link, if it is already known. */
    peek(href: string): LinkPreviewItem | undefined {
      const hit = cache.get(href);
      return hit && now() - hit.at < CACHE_MS ? settled.get(href) : undefined;
    },
    /** The answer for a link: cached, or asked together with every other link asked in this task. */
    resolve(href: string): Promise<LinkPreviewItem> {
      const hit = cache.get(href);
      if (hit && now() - hit.at < CACHE_MS) return hit.value;
      const value = new Promise<LinkPreviewItem>((resolve, reject) => {
        if (!queue.length) queueMicrotask(flush);
        queue.push({ href, generation, resolve, reject });
      });
      cache.delete(href);
      cache.set(href, { at: now(), value });
      if (cache.size > MAX_CACHED) {
        const oldest = cache.keys().next().value as string;
        cache.delete(oldest);
        settled.delete(oldest);
      }
      // Only the newest question for a link may record or drop its answer.
      value.then(
        (item) => {
          if (cache.get(href)?.value !== value) return;
          settled.set(href, item);
          learn(item);
          for (const listener of knownListeners) listener();
        },
        () => {
          if (cache.get(href)?.value !== value) return;
          cache.delete(href);
          settled.delete(href);
        },
      );
      return value;
    },
    /** Ask again now, e.g. for the state of a conversation that is still running. */
    refresh(href: string): Promise<LinkPreviewItem> {
      cache.delete(href);
      return this.resolve(href);
    },
    /** The last answer seen for a link, however old: a stand-in of the right size until the current one is in. */
    remembered(href: string): LinkPreviewItem | undefined {
      return known.get(href);
    },
    /** Answers kept from an earlier visit; newer answers already seen win. */
    restore(items: LinkPreviewItem[], forGeneration: number): void {
      if (forGeneration !== generation) return;
      for (const item of items) if (!known.has(item.link)) learn(item);
    },
    /** The answers to keep, newest last, and a way to hear about new ones. */
    knownItems(): LinkPreviewItem[] {
      return [...known.values()];
    },
    onKnownChange(listener: () => void): () => void {
      knownListeners.add(listener);
      return () => { knownListeners.delete(listener); };
    },
    get generation(): number {
      return generation;
    },
    /** Forget every answer: they were what the previous account may read. */
    clear(): void {
      generation += 1;
      cache.clear();
      settled.clear();
      known.clear();
    },
  };
}

export const linkPreviews = createLinkPreviewResolver();

// Kept in the signed-in account's offline cache, which is dropped with the account.
const KNOWN_ID = 'link-previews';
let saveTimer: ReturnType<typeof setTimeout> | undefined;
linkPreviews.onKnownChange(() => {
  clearTimeout(saveTimer);
  const owner = offlineCache.currentOwner;
  if (!owner) return;
  saveTimer = setTimeout(() => { void offlineCache.put('meta', KNOWN_ID, linkPreviews.knownItems(), owner); }, 1000);
});
offlineCache.onOwnerChange(() => {
  clearTimeout(saveTimer);
  // Nothing the previous account saw may be shown, answered late or saved for the next one.
  linkPreviews.clear();
  const generation = linkPreviews.generation;
  void offlineCache.get<LinkPreviewItem[]>('meta', KNOWN_ID).then((items) => {
    if (Array.isArray(items)) linkPreviews.restore(items, generation);
  });
});
