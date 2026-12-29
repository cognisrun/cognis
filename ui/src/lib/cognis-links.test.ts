import { describe, expect, it, vi } from 'vitest';
import { classifyCognisLink, createLinkPreviewResolver, linkSubtitle } from './cognis-links';
import type { LinkPreviewItem } from '$lib/types/api';

const ORIGIN = 'https://cognis.example.org';
const DLV = `dlv_${'a'.repeat(32)}`;
const ART = `art_${'b'.repeat(32)}`;

function item(overrides: Partial<LinkPreviewItem> = {}): LinkPreviewItem {
  return {
    link: `/d/${DLV}`, available: true, kind: 'app', open_href: `/d/${DLV}`,
    app: { configuration_id: 'pcfg_1', package_id: 'cognis.my-day', title: 'Můj den', app: null, icon_url: null, entry: null },
    document: { kind: 'deliverable', id: DLV, lineage_id: DLV, title: 'Ranní vydání · 16. 12.', format: 'rich', icon: null },
    ...overrides,
  };
}

describe('classifyCognisLink', () => {
  it.each([
    [`/d/${DLV}`, { kind: 'document', id: DLV }],
    [`/d/${DLV}?from=apps`, { kind: 'document', id: DLV }],
    [`${ORIGIN}/d/${DLV}#top`, { kind: 'document', id: DLV }],
    [`/library/artifact/${ART}`, { kind: 'document', id: ART }],
    ['/apps/pcfg_abc-1', { kind: 'app', id: 'pcfg_abc-1' }],
  ])('recognizes %s', (href, expected) => {
    expect(classifyCognisLink(href, ORIGIN)).toEqual(expected);
  });

  it.each([
    `https://example.com/d/${DLV}`,
    `/d/${DLV}/edit`,
    '/d/dlv_short',
    '/apps',
    '/library',
    'mailto:alice@example.com',
  ])('leaves %s alone', (href) => {
    expect(classifyCognisLink(href, ORIGIN)).toBeNull();
  });
});

describe('linkSubtitle', () => {
  it('prefers the words of the link, then the document title, never the name or a URL', () => {
    expect(linkSubtitle(item(), 'Dnešní vydání')).toBe('Dnešní vydání');
    expect(linkSubtitle(item(), `${ORIGIN}/d/${DLV}`)).toBe('Ranní vydání · 16. 12.');
    expect(linkSubtitle(item(), 'můj den')).toBe('Ranní vydání · 16. 12.');
    expect(linkSubtitle(item({ document: null }), '/apps/pcfg_1')).toBeNull();
    // A plain document's title is its name, so only the link's own words add anything.
    expect(linkSubtitle(item({ kind: 'document', app: null }), 'Ranní vydání · 16. 12.')).toBeNull();
  });
});

describe('createLinkPreviewResolver', () => {
  it('asks once for every link of a render and caches the answers', async () => {
    const fetcher = vi.fn(async (links: string[]) => links.map((link) => item({ link })));
    let now = 0;
    const resolver = createLinkPreviewResolver(fetcher, () => now);

    const links = Array.from({ length: 5 }, (_, index) => `/d/dlv_${String(index).repeat(32)}`);
    const first = await Promise.all([...links, links[0]].map((href) => resolver.resolve(href)));
    expect(first.map((entry) => entry.link)).toEqual([...links, links[0]]);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(fetcher.mock.calls[0][0]).toEqual(links);
    expect(resolver.peek(links[1])?.link).toBe(links[1]);

    await resolver.resolve(links[2]);
    expect(fetcher).toHaveBeenCalledTimes(1);
    now += 10 * 60_000;
    expect(resolver.peek(links[2])).toBeUndefined();
    await resolver.resolve(links[2]);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('forgets every answer, even one still on its way, when the account changes', async () => {
    let answer!: (items: LinkPreviewItem[]) => void;
    const fetcher = vi.fn()
      .mockResolvedValueOnce([item({ link: ART })])
      .mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }))
      .mockResolvedValue([item({ link: ART, available: false })]);
    const resolver = createLinkPreviewResolver(fetcher);
    await resolver.resolve(ART);
    expect(resolver.peek(ART)?.available).toBe(true);

    resolver.clear();
    expect(resolver.peek(ART)).toBeUndefined();
    const pending = resolver.refresh(ART);
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
    resolver.clear();
    answer([item({ link: ART })]);
    await expect(pending).rejects.toThrow();
    expect(resolver.peek(ART)).toBeUndefined();
    await expect(resolver.resolve(ART)).resolves.toMatchObject({ available: false });
    expect(fetcher).toHaveBeenCalledTimes(3);
  });

  it('remembers the last answer past its freshness, takes kept answers from an earlier visit and drops them for another account', async () => {
    let now = 0;
    const fetcher = vi.fn(async (links: string[]) => links.map((link) => item({ link, kind: 'document', app: null })));
    const resolver = createLinkPreviewResolver(fetcher, () => now);
    const kept = item({ link: ART });
    resolver.restore([kept], resolver.generation);
    expect(resolver.remembered(ART)).toEqual(kept);
    // Restoring for an account that is no longer signed in changes nothing.
    const stale = resolver.generation;
    resolver.clear();
    resolver.restore([kept], stale);
    expect(resolver.remembered(ART)).toBeUndefined();

    await resolver.resolve(`/d/${DLV}`);
    now += 10 * 60_000;
    expect(resolver.peek(`/d/${DLV}`)).toBeUndefined();
    expect(resolver.remembered(`/d/${DLV}`)?.kind).toBe('document');
    // A kept answer never replaces one already seen in this visit.
    resolver.restore([item({ link: `/d/${DLV}` })], resolver.generation);
    expect(resolver.remembered(`/d/${DLV}`)?.kind).toBe('document');
  });

  it('keeps a newer answer when an older question fails late', async () => {
    let fail!: (error: Error) => void;
    const fetcher = vi.fn()
      .mockImplementationOnce(() => new Promise((_, reject) => { fail = reject; }))
      .mockResolvedValue([item({ link: ART })]);
    const resolver = createLinkPreviewResolver(fetcher);
    const older = resolver.resolve(ART);
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
    await resolver.refresh(ART);
    fail(new Error('offline'));
    await expect(older).rejects.toThrow('offline');
    expect(resolver.peek(ART)?.available).toBe(true);
    await resolver.resolve(ART);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('does not keep a failed answer', async () => {
    const fetcher = vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValue([item()]);
    const resolver = createLinkPreviewResolver(fetcher);
    await expect(resolver.resolve(`/d/${DLV}`)).rejects.toThrow('offline');
    await expect(resolver.resolve(`/d/${DLV}`)).resolves.toMatchObject({ available: true });
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
});
