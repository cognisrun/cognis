import { expect, it, vi } from 'vitest';
import { locateThread, readDiscussions, threadHighlights } from './discussions';
import type { FeedbackAnnotationAdapter, FeedbackThread, ResolvedFeedbackSource } from './types';

const digest = (digit: string) => digit.repeat(64);
const quote = (start: number) => ({ kind: 'text' as const, range: { representation: 'feedback-text-v1' as const, text_digest: digest('0'), start, end: start + 4, exact: 'kale', prefix: '', suffix: '' } });
const anchor = (ref: string, revision: string, start: number) => ({ schema_version: 1, anchor_id: `a_${start}`, source: { kind: 'document', content_ref: ref }, content_digest: digest(revision), locator: quote(start) });
const thread = (placement?: object) => ({ thread_id: 't', anchor: anchor('first', '1', 5), entries: [{ body: 'Kale?' }], placement }) as unknown as FeedbackThread;
/** The second revision, which the reader looks at. */
const source = { source: { kind: 'document', content_ref: 'second' }, content_digest: digest('2'), availability: 'available', capabilities: { read: true } } as unknown as ResolvedFeedbackSource;
const page = () => {
  const locate = vi.fn(async () => ({ status: 'exact' as const }));
  return { locate, adapters: [{ locate } as unknown as FeedbackAnnotationAdapter] };
};

it('reads as many discussions again as there were, and never without an end', async () => {
  const pages = (size: number) => vi.fn(async (_cursor?: string) => ({ items: Array.from({ length: size }, () => thread()), next_cursor: 'more' }));
  const honest = pages(50);
  expect((await readDiscussions(honest, 120)).threads).toHaveLength(150);
  expect(honest.mock.calls).toEqual([[undefined], ['more'], ['more']]);
  const empty = pages(0);
  expect(await readDiscussions(empty, 120)).toEqual({ threads: [], next: 'more' });
  expect(empty).toHaveBeenCalledOnce();
  const single = pages(1);
  await readDiscussions(single, 5000);
  expect(single).toHaveBeenCalledTimes(20);
});

it('marks a comment of another revision where its text is now', async () => {
  const moved = thread({ status: 'anchored', anchor: anchor('second', '2', 40) });
  expect(threadHighlights([moved], source)).toMatchObject([{ anchor_id: 'a_40', category: 'exact', locator: quote(40) }]);
  const { locate, adapters } = page();
  expect(await locateThread(adapters, moved, source, () => {})).toBe(true);
  expect(locate).toHaveBeenCalledWith(quote(40));
});

it('does not point at anything for a comment whose text is gone', async () => {
  const outdated = thread({ status: 'outdated' });
  expect(threadHighlights([outdated], source)).toMatchObject([{ category: 'not_located' }]);
  const { locate, adapters } = page();
  expect(await locateThread(adapters, outdated, source, () => {})).toBe(false);
  expect(locate).not.toHaveBeenCalled();
});
