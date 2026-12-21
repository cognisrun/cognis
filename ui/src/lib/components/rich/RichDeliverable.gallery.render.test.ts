import { cleanup, fireEvent, render, screen, within } from '@testing-library/svelte';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import RichDeliverable from './RichDeliverable.svelte';
import { DOCUMENT_DATA_CLIENT, type DocumentDataClient } from './live-data';

vi.mock('$lib/feedback/transport', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/feedback/transport')>(),
  request: vi.fn(async () => ({ items: [], can_act: false, can_inspect: false })),
}));
afterEach(() => {
  cleanup();
  // The live viewer remembers params a card set; start each case from the defaults.
  localStorage.clear();
  history.replaceState(null, '', '/');
});
beforeAll(async () => {
  await Promise.all([import('./blocks/QueryGalleryBlock.svelte'), import('./blocks/FilterBlock.svelte')]);
});

const octavia = `art_${'a'.repeat(32)}`;
const rows = [
  { id: 'c1', image: octavia, title: 'Octavia', caption: '2019 · 84 000 km', badge: 'Oil due', tone: 'warning' },
  { id: 'c2', image: null, title: 'Fabia', caption: null, badge: null, tone: null },
  // Not one of the enum's options: shown, but not a link.
  { id: 'c9', image: null, title: 'Sold car', caption: null, badge: null, tone: null },
];

const id = `dlv_${'d'.repeat(32)}`;

// The authored query gallery in the live viewer, whose data client evaluates its query.
function renderGallery(
  extra: Record<string, unknown> = {}, options: string[] = ['c1', 'c2'], items = rows, document: Record<string, unknown> = {},
) {
  const payload = {
    ...document,
    data_sources: { garage: { artifact: `art_${'b'.repeat(32)}` } },
    params: { car: { type: 'enum', options, default: 'c2' } },
    blocks: [
      { type: 'select', param: 'car', label: 'Car' },
      { type: 'gallery', title: 'Cars', image_purpose: 'car_picture', items: { query: 'SELECT * FROM garage.cars' }, ...extra },
    ],
  };
  const client: DocumentDataClient = {
    async evaluate(params) {
      return {
        deliverable_id: id, source_vector: {}, params: { car: 'c2', ...params }, options: { car: options },
        option_labels: {}, invalid_params: [], default_params: { car: 'c2' },
        evaluated_at: '2026-01-01T00:00:00Z', evaluator_version: '1',
        media_manifest: { [`media_${'a'.repeat(32)}`]: { artifact_ref: octavia, mime_type: 'image/jpeg' } },
        blocks: { '$.blocks[1]': { status: 'fresh', error: null, source_time: null, fields: { items: structuredClone(items) } } },
      } as never;
    },
    async definition() { return { deliverable_id: id, rich_payload: payload as never }; },
    watch() { return () => {}; },
  };
  return render(RichDeliverable, {
    props: { payload, instanceId: id, surface: 'standalone', mediaUrlFor: (key: string) => `/media/${key}` },
    context: new Map<symbol, unknown>([[DOCUMENT_DATA_CLIENT, client]]),
  });
}

it('shows multiple independently toned statuses on a picture card', async () => {
  const items = [{ ...rows[1], badges: [{ label: 'Due', tone: 'critical' }, { label: 'Booked', tone: 'info' }] }];
  renderGallery({}, undefined, items);
  expect((await screen.findByText('Due')).getAttribute('data-tone')).toBe('critical');
  expect(screen.getByText('Booked').getAttribute('data-tone')).toBe('info');
});

it('renders picture cards, a placeholder for a missing picture and a tone pill', async () => {
  const { container } = renderGallery();
  const section = await screen.findByRole('region', { name: 'Cars' });
  await within(section).findByText('Octavia');
  const images = section.querySelectorAll('img');
  expect(images).toHaveLength(1);
  expect(images[0].getAttribute('src')).toContain(`/media/media_${'a'.repeat(32)}`);
  expect(images[0]).toHaveAttribute('loading', 'lazy');
  expect(section.querySelectorAll('[data-gallery-placeholder]')).toHaveLength(2);
  const badge = within(section).getByText('Oil due');
  expect(badge).toHaveAttribute('data-tone', 'warning');
  expect(within(section).getByText('2019 · 84 000 km')).toBeInTheDocument();
  expect(container.querySelector('[data-rich-block-type="gallery"]')).not.toBeNull();
});

it('shows the authored fallback picture on cards whose row has none', async () => {
  // The write path authorized `fallback_image` into the document's media manifest.
  const fallback = `media_${'f'.repeat(24)}`;
  renderGallery({ fallback_image: { key: fallback } }, undefined, rows, {
    media_manifest: { [fallback]: { artifact_ref: `art_${'f'.repeat(32)}`, mime_type: 'image/webp' } },
  });
  const section = await screen.findByRole('region', { name: 'Cars' });
  await within(section).findByText('Octavia');
  const sources = [...section.querySelectorAll('img')].map(image => image.getAttribute('src') ?? '');
  expect(sources).toHaveLength(3);
  expect(sources[0]).toContain(`/media/media_${'a'.repeat(32)}`);
  expect(sources.slice(1).every(source => source.includes(`/media/${fallback}`))).toBe(true);
  expect(section.querySelectorAll('[data-gallery-placeholder]')).toHaveLength(0);
});

it('keeps the placeholder when the fallback picture is not in the media manifest', async () => {
  renderGallery({ fallback_image: { key: `media_${'e'.repeat(24)}` } });
  const section = await screen.findByRole('region', { name: 'Cars' });
  await within(section).findByText('Octavia');
  expect(section.querySelectorAll('img')).toHaveLength(1);
  expect(section.querySelectorAll('[data-gallery-placeholder]')).toHaveLength(2);
});

it('links a card to a single-select enum option and sets the param like the select', async () => {
  renderGallery({ link: { param: 'car', value: 'id' } });
  const section = await screen.findByRole('region', { name: 'Cars' });
  await within(section).findByText('Octavia');
  // The select shows the param: two options render as pressed choices.
  const [select] = (await screen.findAllByRole('group', { name: 'Car' })).filter(group => group.classList.contains('choices'));
  expect(within(select).getByRole('button', { name: 'c2' })).toHaveAttribute('aria-pressed', 'true');
  const octaviaCard = within(section).getByRole('button', { name: 'Octavia, Oil due, 2019 · 84 000 km' });
  expect(within(section).getByRole('button', { name: 'Fabia' })).toBeInTheDocument();
  expect(within(section).queryByRole('button', { name: 'Sold car' })).toBeNull();
  expect(within(section).getByText('Sold car')).toBeInTheDocument();
  await fireEvent.click(octaviaCard);
  expect(within(select).getByRole('button', { name: 'c1' })).toHaveAttribute('aria-pressed', 'true');
  expect(within(select).getByRole('button', { name: 'c2' })).toHaveAttribute('aria-pressed', 'false');
});

it('links a row to an empty enum option', async () => {
  const all = { id: '', image: null, title: 'All cars', caption: null, badge: null, tone: null };
  renderGallery({ link: { param: 'car', value: 'id' } }, ['', 'c1', 'c2'], [all, ...rows]);
  const section = await screen.findByRole('region', { name: 'Cars' });
  await within(section).findByText('All cars');
  const [select] = (await screen.findAllByRole('group', { name: 'Car' })).filter(group => group.classList.contains('choices'));
  const choices = within(select).getAllByRole('button');
  // Choices in option order: '', c1, c2; the default c2 is selected.
  expect(choices.map(choice => choice.getAttribute('aria-pressed'))).toEqual(['false', 'false', 'true']);
  await fireEvent.click(within(section).getByRole('button', { name: 'All cars' }));
  expect(choices.map(choice => choice.getAttribute('aria-pressed'))).toEqual(['true', 'false', 'false']);
});

const figure = { type: 'figure', alt: 'Lake', caption: 'The lake', src: 'https://example.org/lake.jpg' };

it.each([
  ['items', { items: [figure], image_purpose: 'car_picture' }],
  ['blocks', { blocks: [figure] }],
  ['children', { children: [figure] }],
  // An authored internal marker does not make it a data gallery.
  ['blocks with an authored marker', { blocks: [figure], __gallery_rows: true }],
])('keeps an authored gallery with its figures in %s', async (_where, figures) => {
  render(RichDeliverable, { props: {
    surface: 'standalone', payload: { blocks: [{ type: 'gallery', title: 'Trip', ...figures }] },
  } });
  expect(await screen.findByText('The lake')).toBeInTheDocument();
  expect(screen.queryByText('Nothing here yet')).toBeNull();
  expect(document.querySelector('[data-gallery-placeholder]')).toBeNull();
});

it('shows the empty text when there are no rows', async () => {
  renderGallery({ empty: 'No cars yet.' }, undefined, []);
  expect(await screen.findByText('No cars yet.')).toBeInTheDocument();
});
