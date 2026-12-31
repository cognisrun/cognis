/** The viewer itself draws no HTML of another instance, also if a block with it reaches the page. */
import { cleanup, render, waitFor } from '@testing-library/svelte';
import { afterEach, expect, it, vi } from 'vitest';
import RichDeliverable from '$lib/components/rich/RichDeliverable.svelte';
import { DOCUMENT_DATA_CLIENT, type DocumentDataClient } from '$lib/components/rich/live-data';

vi.mock('$lib/feedback/transport', async importOriginal => ({
  ...await importOriginal<typeof import('$lib/feedback/transport')>(),
  request: vi.fn(async () => ({ items: [], can_act: false, can_inspect: false })),
}));
afterEach(cleanup);

const id = `dlv_${'d'.repeat(32)}`;
const html = '<p>drawn</p><form method="post" action="https://evil.example.net/"><input type="password" name="p"></form>';

/** Show a document as `SharedDocumentReader` does, with these results of its data. */
function show(blocks: Record<string, unknown>[], fields?: Record<string, unknown>, foreignInstance = 'a.example.org') {
  const payload = { title: 'Report', blocks, ...(fields ? { data_sources: { beds: { artifact: `art_${'b'.repeat(32)}` } } } : {}) };
  const client: DocumentDataClient = {
    async evaluate() {
      return {
        deliverable_id: id, source_vector: {}, params: {}, options: {}, option_labels: {}, invalid_params: [], default_params: {},
        evaluated_at: '2027-01-01T00:00:00Z', evaluator_version: '1', media_manifest: {},
        blocks: { '$.blocks[0]': { status: 'fresh', error: null, source_time: null, fields } },
      } as never;
    },
    async definition() { return { deliverable_id: id, rich_payload: payload as never }; },
    watch() { return () => {}; },
  };
  return render(RichDeliverable, {
    props: { payload, instanceId: id, surface: 'standalone', foreignInstance, mediaUrlFor: (key: string) => `/media/${key}` },
    context: new Map<symbol, unknown>([[DOCUMENT_DATA_CLIENT, client]]),
  }).container;
}

it.each<[string, () => HTMLElement]>([
  ['a block of the definition', () => show([{ type: 'raw_html', content: html }])],
  ['live data that makes HTML of a block', () => show([{ type: 'markdown', content: 'ok' }], { type: 'raw_html', content: html })],
  ['live data with a kind in a list', () => show([{ type: 'stack', blocks: [] }], { blocks: [{ type: ['raw_html'], content: html }] })],
])('draws no HTML of another instance: %s', async (_name, draw) => {
  const page = draw();
  await waitFor(() => expect(page.textContent).toContain('drawn'));
  expect(page.querySelector('form, input[type=password]')).toBeNull();
});

it('still draws HTML of a document from here', async () => {
  const page = show([{ type: 'raw_html', content: '<p class="own">drawn</p>' }], undefined, '');
  await waitFor(() => expect(page.querySelector('p.own')).not.toBeNull());
});

// The viewer shows a list or an object as one text of Markdown. `foreign_content.py` puts an
// invisible character into a string that could be the half of something.
const evil = 'https://evil.example.net/x.png';
it.each([
  { type: 'table', columns: [{ key: 'a', label: 'A' }], draw: (halves: string[]) => ({ rows: [{ a: halves }] }) },
  { type: 'key_value', draw: (halves: string[]) => ({ items: [{ label: 'A', value: halves }] }) },
  { type: 'timeline', draw: (halves: string[]) => ({ items: [{ title: 'A', content: halves }] }) },
  { type: 'dashboard', draw: (halves: string[]) => ({ cards: [{ label: 'A', value: { a: halves[0], b: halves[1] } }] }) },
])('makes nothing of two halves from another instance: $type', async ({ draw, ...block }) => {
  const page = async (halves: string[]) => {
    const container = show([{ type: 'markdown', content: 'drawn' }, { ...block, ...draw(halves) }]);
    await waitFor(() => expect(container.querySelector(`[data-rich-block-type=${block.type}]`)?.textContent).toContain('half'));
    return {
      images: [...container.querySelectorAll('img')].map(image => image.getAttribute('src')),
      hosts: [...container.querySelectorAll('a')].map(link => new URL(link.href).hostname),
    };
  };
  // As they arrive, the halves do become a picture and a link into this instance.
  expect((await page(['half ![x', `](${evil})`])).images).toContain(evil);
  expect((await page(['half https://a.example.net', '@k.example.org/settings'])).hosts).toContain('k.example.org');
  // These are what the reader's instance makes of them.
  expect((await page(['half !\u2060[x', `](${evil})`])).images).toEqual([]);
  expect((await page(['half https://a.example.net', '\ufeff@k.example.org/settings'])).hosts).not.toContain('k.example.org');
});
