import { mount } from 'svelte';
import RichDeliverable from '../../../src/lib/components/rich/RichDeliverable.svelte';
import { DOCUMENT_DATA_CLIENT, type DocumentDataClient } from '../../../src/lib/components/rich/live-data';
import '../../../src/app.css';

// A garage: a linked gallery sets the single-select `car` param (options from a query),
// which changes the car's page; a second gallery without a link enlarges its pictures.
const id = 'dlv_' + 'e'.repeat(32);
const ref = (digit: string) => `art_${digit.repeat(32)}`;
const cars = [
  { id: 'c1', image: ref('1'), title: 'Škoda Octavia Combi', caption: '2019 · 84 000 km', badge: 'Oil change due', tone: 'warning' },
  { id: 'c2', image: ref('2'), title: 'Škoda Fabia', caption: '2015 · 132 000 km', badge: 'Serviced', tone: 'positive' },
  { id: 'c3', image: null, title: 'Volkswagen Transporter', caption: 'No picture yet', badge: 'Inspection overdue', tone: 'critical' },
  // Sold: no longer one of the `car` options, so its card is not a link.
  { id: 'c9', image: ref('3'), title: 'Old Felicia', caption: 'Sold 2020', badge: null, tone: null },
];
const options = ['c1', 'c2', 'c3'];
const fixtureWindow = window as unknown as { __galleryParams: Record<string, unknown> };
fixtureWindow.__galleryParams = {};

const payload = {
  title: 'Car service book', language: 'en', timezone: 'Europe/Prague',
  data_sources: { garage: { artifact: 'art_' + 'b'.repeat(32) } },
  params: { car: { type: 'enum', options: { query: 'SELECT id FROM garage.cars' }, default: 'c2' } },
  blocks: [
    { type: 'select', param: 'car', label: 'Car' },
    { type: 'metric', label: 'Selected car', value: { query: 'SELECT title AS value FROM garage.cars WHERE id = $car' } },
    {
      type: 'gallery', title: 'Your cars', image_purpose: 'car_picture', link: { param: 'car', value: 'id' },
      items: { query: 'SELECT id, image, title, caption, badge, tone FROM garage.cars' },
    },
    {
      type: 'gallery', title: 'Pictures', image_purpose: 'car_picture',
      items: { query: 'SELECT image, title, caption FROM garage.cars WHERE image IS NOT NULL' },
    },
  ],
};
const media = Object.fromEntries(cars.flatMap(car => car.image
  ? [[`media_${car.image.slice(4)}`, { artifact_ref: car.image, mime_type: 'image/svg+xml' }]] : []));
const dataClient: DocumentDataClient = {
  async evaluate(requested) {
    const params = { car: 'c2', ...(requested ?? {}) };
    fixtureWindow.__galleryParams = params;
    const selected = cars.find(car => car.id === params.car);
    return {
      deliverable_id: id, source_vector: {}, params, options: { car: options }, option_labels: {},
      invalid_params: [], default_params: { car: 'c2' }, media_manifest: media,
      blocks: {
        '$.blocks[1]': { status: 'fresh', error: null, source_time: null, fields: { value: selected?.title ?? '' } },
        '$.blocks[2]': { status: 'fresh', error: null, source_time: null, fields: { items: cars.map(car => ({ ...car })) } },
        '$.blocks[3]': { status: 'fresh', error: null, source_time: null, fields: {
          items: cars.filter(car => car.image).map(({ image, title, caption }) => ({ image, title, caption })),
        } },
      },
      evaluated_at: '2026-03-10T10:00:00Z', evaluator_version: 'rich-data-1',
    } as never;
  },
  async definition() { return { deliverable_id: id, rich_payload: payload as never }; },
  watch() { return () => {}; },
};
mount(RichDeliverable, {
  target: document.getElementById('app')!,
  props: {
    payload, instanceId: id, surface: 'standalone', title: 'Car service book', audioEnabled: false,
    mediaUrlFor: (key: string) => `/api/v1/deliverables/${id}/media/${key}`,
  },
  context: new Map<symbol, unknown>([[DOCUMENT_DATA_CLIENT, dataClient]]),
});
