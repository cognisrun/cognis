import { cleanup, render } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ChatMessage from './ChatMessage.svelte';
import { renderMarkdown } from '$lib/markdown';
import { provideCognisRefElement } from '$lib/cognis-ref';
import type { LinkPreviewItem } from '$lib/types/api';
import type { MessageTimelineItem } from '$lib/timeline-render-model';

const NOTES = `dlv_${'c'.repeat(32)}`;
const notes: LinkPreviewItem = {
  link: `/d/${NOTES}`, available: true, kind: 'document', open_href: `/d/${NOTES}`, app: null,
  document: { kind: 'deliverable', id: NOTES, lineage_id: NOTES, title: 'Release notes', format: 'markdown', icon: null },
};
const request = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/client', async (original) => ({
  ...(await original<typeof import('$lib/api/client')>()),
  request,
}));
provideCognisRefElement(() => import('$lib/cognis-ref-element'));
request.mockImplementation(async () => ({ items: [notes] }));

// A streaming reply as the timeline hands it over: finished blocks, then the unfinished tail.
const heading = renderMarkdown('## Plan');
const intro = renderMarkdown('First paragraph.');
const code = renderMarkdown('```ts\nconst a = 1;\n```');

function streaming(tail: string, finished: string[] = [heading, intro, code]): MessageTimelineItem {
  const blocks = [...finished, renderMarkdown(tail)];
  return {
    id: 'msg-streaming', kind: 'message', sessionId: 'sess_stream', role: 'assistant', content: tail,
    html: blocks.join(''), htmlBlocks: blocks, seq: null, timestamp: null, streaming: true,
  };
}

afterEach(() => cleanup());
beforeEach(() => {
  vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
});

describe('a streaming reply', () => {
  it('keeps the blocks it already showed while the tail grows, and fades only the new words', async () => {
    const view = render(ChatMessage, { props: { item: streaming('Second') } });
    const body = view.container.querySelector('.chat-markdown')!;
    const shownHeading = body.querySelector('h2');
    const shownCode = body.querySelector('pre');
    const copyButton = body.querySelector('button[aria-label="Copy code block"]');
    expect(copyButton).not.toBeNull();

    await view.rerender({ item: streaming('Second paragraph grows') });

    expect(body.querySelector('h2')).toBe(shownHeading);
    expect(body.querySelector('pre')).toBe(shownCode);
    expect(body.querySelector('button[aria-label="Copy code block"]')).toBe(copyButton);
    expect(body.querySelectorAll('pre')).toHaveLength(1);
    expect([...body.querySelectorAll('.stream-reveal')].map((span) => span.textContent)).toEqual(['paragraph ', 'grows']);
    expect(body.querySelector('p:last-of-type')?.textContent).toBe('Second paragraph grows');
  });

  it('replaces everything after a block that changed', async () => {
    const view = render(ChatMessage, { props: { item: streaming('Tail') } });
    const body = view.container.querySelector('.chat-markdown')!;
    const shownHeading = body.querySelector('h2');

    await view.rerender({ item: streaming('Tail', [heading, renderMarkdown('First paragraph, corrected.'), code]) });

    expect(body.querySelector('h2')).toBe(shownHeading);
    expect([...body.querySelectorAll('p')].map((p) => p.textContent)).toEqual(['First paragraph, corrected.', 'Tail']);
    expect(body.querySelectorAll('pre')).toHaveLength(1);
  });

  it('shows the final reply as a whole once it is complete', async () => {
    const view = render(ChatMessage, { props: { item: streaming('Second') } });
    const final = '## Plan\n\nFirst paragraph.\n\n```ts\nconst a = 1;\n```\n\nSecond and last.';

    await view.rerender({ item: { ...streaming('Second'), content: final, html: renderMarkdown(final), htmlBlocks: undefined, streaming: false } });

    const body = view.container.querySelector('.chat-markdown')!;
    expect(body.querySelectorAll('.stream-reveal')).toHaveLength(0);
    expect(body.querySelectorAll('pre')).toHaveLength(1);
    expect([...body.querySelectorAll('h2, p')].map((node) => node.textContent)).toEqual(['Plan', 'First paragraph.', 'Second and last.']);
  });

  it('keeps its code controls when it settles with the HTML it already shows', async () => {
    const view = render(ChatMessage, { props: { item: streaming('Second') } });
    const body = view.container.querySelector('.chat-markdown')!;
    const copyButton = body.querySelector('button[aria-label="Copy code block"]');

    await view.rerender({ item: { ...streaming('Second'), htmlBlocks: undefined, streaming: false } });

    expect(body.querySelector('button[aria-label="Copy code block"]')).toBe(copyButton);
    expect(body.querySelector('button[aria-label="Open code block in modal"]')).not.toBeNull();
  });

  it('shows a link again as a link when a paused reply goes on streaming', async () => {
    const link = renderMarkdown(`Read [the notes](/d/${NOTES}).`);
    const view = render(ChatMessage, { props: { item: streaming('More', [link]) } });
    const body = view.container.querySelector('.chat-markdown')!;

    // While the text pauses (a tool call is being prepared) the reply keeps its blocks and shows link chips.
    await view.rerender({ item: { ...streaming('More', [link]), streaming: false } });
    expect(await view.findByRole('link', { name: 'Release notes, the notes' })).toHaveAttribute('data-testid', 'cognis-link-chip');

    await view.rerender({ item: streaming('More text', [link]) });

    expect(body.querySelector('[data-cognis-link-chip]')).toBeNull();
    expect(body.querySelector(`a[href="/d/${NOTES}"]`)).toHaveTextContent('the notes');
    expect(body.textContent).toContain('Read the notes.');
  });
});
