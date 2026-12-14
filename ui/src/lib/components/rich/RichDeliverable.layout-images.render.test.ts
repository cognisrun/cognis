import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import RichDeliverable from './RichDeliverable.svelte';

// The image viewer's input is what these tests read: the images a click offers to page through.
const opened = vi.hoisted(() => vi.fn(async (_images: { alt: string; src: string }[], _index: number) => {}));
vi.mock('./lightbox', async (importOriginal) => ({
  ...await importOriginal<typeof import('./lightbox')>(),
  lightboxOwner: () => opened,
}));

const keys = { wagon: `media_${'a'.repeat(24)}`, hatch: `media_${'b'.repeat(24)}`, plan: `media_${'c'.repeat(24)}` };
const refs = { wagon: `art_${'1'.repeat(32)}`, hatch: `art_${'2'.repeat(32)}`, plan: `art_${'3'.repeat(32)}` };
const manifest = Object.fromEntries(Object.keys(keys).map(name => [keys[name as keyof typeof keys], {
  artifact_ref: refs[name as keyof typeof refs], mime_type: 'image/png',
}]));
// Two granted image columns: the photo is shown, the floor plan (priority 3) is not.
const block = (changes: Record<string, unknown> = {}) => ({
  type: 'data_table', row_key: 'id',
  columns: [
    { key: 'photo', label: 'Photo', format: 'image', priority: 1, images: [{ key: keys.wagon, alt: 'Wagon' }, { key: keys.hatch, alt: 'Hatch' }] },
    { key: 'name', label: 'Car', priority: 1 },
    { key: 'plan', label: 'Floor plan', format: 'image', priority: 3, images: [{ key: keys.plan, alt: 'Floor plan' }] },
  ],
  rows: [
    { id: 'a', photo: refs.wagon, name: 'Wagon', plan: refs.plan },
    { id: 'b', photo: refs.hatch, name: 'Hatch', plan: refs.plan },
  ],
  ...changes,
});

class Events {
  readyState = 1;
  addEventListener() {}
  close() { this.readyState = 2; }
}
beforeEach(() => {
  vi.stubGlobal('EventSource', Events);
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    deliverable_id: 'dlv_' + 'd'.repeat(32), source_vector: {}, params: {}, options: {}, invalid_params: [], blocks: {},
    evaluated_at: '2026-11-17T00:00:00Z', evaluator_version: 'rich-data-1',
  })));
  opened.mockClear();
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function show(table: Record<string, unknown>) {
  return render(RichDeliverable, { props: {
    instanceId: 'dlv_' + 'd'.repeat(32), surface: 'standalone', mediaUrlFor: (mediaKey: string) => `/media/${mediaKey}`,
    payload: { title: 'Images', media_manifest: manifest, blocks: [table] },
  } });
}
const offered = () => opened.mock.calls[0][0].map(image => image.alt);

describe('the image viewer of a data_table', () => {
  it('pages through the images the table shows, not a granted column it hides', async () => {
    show(block());
    // The table block loads lazily; allow for a loaded machine.
    await fireEvent.click((await screen.findAllByRole('button', { name: 'Enlarge Wagon' }, { timeout: 15_000 }))[0]);
    await waitFor(() => expect(opened).toHaveBeenCalled());
    expect(offered()).toEqual(['Wagon', 'Hatch']);
  });

  it('offers a card only its cover image', async () => {
    const { container } = show(block({ layout: 'cards' }));
    await waitFor(() => expect(container.querySelectorAll('li.card')).toHaveLength(2));
    await fireEvent.click(within(container.querySelector('li.card') as HTMLElement).getByRole('button', { name: 'Enlarge Wagon' }));
    await waitFor(() => expect(opened).toHaveBeenCalled());
    expect(offered()).toEqual(['Wagon', 'Hatch']);
  });
});
