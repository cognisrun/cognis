import { feedbackSourceState, viewedAnchor } from './target-summary';
import type { FeedbackAnnotationAdapter, FeedbackSurfaceBinding, FeedbackThread, FeedbackThreadPage, ResolvedFeedbackSource } from './types';

/** How many pages one refresh reads. The reader can load more, as at the first time. */
const MAX_PAGES = 20;

/** Read the discussions from the start, and as many of them as the reader had on the page. */
export async function readDiscussions(
  read: (cursor?: string) => Promise<FeedbackThreadPage>, shown: number,
): Promise<{ threads: FeedbackThread[]; next: string | null }> {
  const threads: FeedbackThread[] = [];
  let next: string | null = null;
  for (let pages = 0; pages < MAX_PAGES; pages++) {
    const page = await read(next ?? undefined);
    threads.push(...page.items);
    next = page.next_cursor;
    // The instance of the owner answers, and may promise more and more of nothing.
    if (!next || !page.items.length || threads.length >= shown) break;
  }
  return { threads, next };
}

/**
 * Whether two answers describe the same source for the same reader. Every answer seals a new proof
 * (`source_token`), which says nothing about that. A list or mark on an unchanged source stays open.
 */
export function sameSource(a: ResolvedFeedbackSource | null, b: ResolvedFeedbackSource): a is ResolvedFeedbackSource {
  return !!a && JSON.stringify({ ...a, source_token: '' }) === JSON.stringify({ ...b, source_token: '' });
}

/** Where the discussions sit in the revision on the page. One of another revision can have moved, or have no place. */
export function threadHighlights(threads: readonly FeedbackThread[], source: ResolvedFeedbackSource | null): FeedbackSurfaceBinding['highlights'] {
  return threads.map(thread => {
    const anchor = viewedAnchor(thread);
    return { thread_id: thread.thread_id, anchor_id: anchor.anchor_id, locator: anchor.locator,
      category: anchor.content_digest === source?.content_digest ? 'exact' : 'not_located', label: thread.entries[0]?.body ?? 'Comment' };
  });
}

export const NOT_LOCATED = 'This anchor is not located in this view. Open the original revision to inspect it.';
/** Show the place of a discussion on the page. False when it has none in this revision. */
export async function locateThread(
  adapters: Iterable<FeedbackAnnotationAdapter>, thread: FeedbackThread, source: ResolvedFeedbackSource | null, assertCurrent: () => void,
): Promise<boolean> {
  const anchor = viewedAnchor(thread);
  if (!source?.capabilities.read || source.availability === 'unavailable' || feedbackSourceState(anchor, source) !== 'current') return false;
  for (const adapter of adapters) {
    const result = await adapter.locate(anchor.locator);
    assertCurrent();
    if (result.status === 'exact' || result.status === 'remapped') return true;
  }
  return false;
}
