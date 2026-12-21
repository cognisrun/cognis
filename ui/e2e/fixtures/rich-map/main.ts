import { mount } from 'svelte';
import RichDeliverable from '../../../src/lib/components/rich/RichDeliverable.svelte';
import { DOCUMENT_DATA_CLIENT, type DocumentChange, type DocumentDataClient } from '../../../src/lib/components/rich/live-data';
import { DOCUMENT_ACTION_CLIENT, type ActionRun, type DocumentActionClient } from '../../../src/lib/components/rich/actions';
import '../../../src/app.css';

// A map of synthetic places: 300 points in three kinds around Czechia, five events in one
// village, two places without coordinates. Runs complete after `delay` ms and change the rows.
const query = new URLSearchParams(location.search);
const delay = Number(query.get('delay') ?? 300);
const id = 'dlv_' + 'c'.repeat(32);
const kinds = ['birth', 'marriage', 'residence'] as const;
type Place = { id: string; lat: number | null; lon: number | null; label: string; kind: string; detail: string; person_id: string };
let seed = 7;
const random = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
const places: Place[] = [];
for (let index = 0; index < 300; index++) {
  places.push({
    id: `p${index}`, lat: 48.6 + random() * 2.4, lon: 12.2 + random() * 6.5, label: `Place ${index}`,
    kind: kinds[index % 3], detail: `Synthetic event ${index}\nsecond line`, person_id: `I${index}`,
  });
}
for (let index = 0; index < 5; index++) {
  places.push({ id: `v${index}`, lat: 49.5, lon: 15.5, label: `Lhota event ${index}`, kind: 'birth', detail: '', person_id: `V${index}` });
}
places.push({ id: 'trebic', lat: 49.215, lon: 15.882, label: 'Třebíč', kind: 'residence', detail: 'Lived here 1920–1950', person_id: 'T1' });
places.push({ id: 'n1', lat: null, lon: null, label: 'Unknown hamlet', kind: 'birth', detail: '', person_id: 'N1' });
places.push({ id: 'n2', lat: null, lon: null, label: 'Lost farm', kind: 'residence', detail: '', person_id: 'N2' });
// ?empty=1 starts with an empty ledger, the first point added through the map.
if (query.get('empty')) places.length = 0;

let runs: ActionRun[] = [];
let head = 1;
let watcher: ((event: DocumentChange) => void) | undefined;
const emit = () => watcher?.({ head_id: id, heads: { state: String(head) }, action_runs_changed: true });
const fixtureWindow = window as unknown as { __mapParams: Record<string, unknown>; __mapRuns: { action: string; inputs: Record<string, unknown> }[] };
fixtureWindow.__mapParams = {};
fixtureWindow.__mapRuns = [];

// ?app=1: a two-page app. The map selects a place through an enum param with history, its popup
// lists the people of the place (each opens the person page) and links out to a map site.
// Lhota A and B share coordinates, so they always cluster and the cluster shows 3 + 4 = 7.
const app = query.get('app') === '1';
const appPlaces = [
  { id: 'praha', lat: 50.087, lon: 14.421, label: 'Praha', region: 'Hlavní město', events: 12, weight: 12 },
  { id: 'brno', lat: 49.195, lon: 16.608, label: 'Brno', region: 'Jihomoravský kraj', events: 3, weight: 3 },
  { id: 'cheb', lat: 50.08, lon: 12.37, label: 'Cheb', region: 'Karlovarský kraj', events: 1, weight: 1 },
  { id: 'ostrava', lat: 49.82, lon: 18.26, label: 'Ostrava', region: 'Moravskoslezský kraj', events: 6, weight: 6 },
  { id: 'lhota-a', lat: 48.97, lon: 14.47, label: 'Lhota A', region: 'Jihočeský kraj', events: 3, weight: 3 },
  { id: 'lhota-b', lat: 48.97, lon: 14.47, label: 'Lhota B', region: 'Jihočeský kraj', events: 4, weight: 4 },
].map(place => ({ ...place, kind: 'town', nearby: place.id === 'praha' ? 'brno' : null,
  notes: place.id === 'praha' ? 'The family lived here until the great flood washed the mill away. '.repeat(8) : '', maps_url: `https://www.openstreetmap.org/?mlat=${place.lat}&mlon=${place.lon}` }));
const appPeople = [
  { point: 'praha', id: 'P1', title: 'Jan Novák', subtitle: '1900–1970' },
  { point: 'praha', id: 'P2', title: 'Marie Nováková', subtitle: '1905–1980' },
  { point: 'cheb', id: 'T1', title: 'Josef Dvořák', subtitle: '1920–1950' },
];
const appPayload = {
  title: 'Family app', language: 'en', data_sources: { state: { artifact: 'art_' + 'b'.repeat(32) } },
  params: {
    place: { type: 'enum', options: ['', ...appPlaces.map(place => place.id)], default: '', history: true },
    person: { type: 'text', default: '' },
  },
  pages: [
    { id: 'places', title: 'Places', blocks: [
      { type: 'select', param: 'place', title: 'Place' },
      {
        type: 'map', title: 'Family places', points: { query: 'SELECT * FROM place' }, height: 480, select_param: 'place',
        point_rows: { query: 'SELECT * FROM place_person' },
        popup: {
          subtitle: 'region', fields: [{ label: 'Events', value: 'events' }, { label: 'Notes', value: 'notes' }],
          list: { title: 'People', link: { page: 'person', param: 'person', value: 'id' }, empty: 'Nobody here yet' },
          actions: [{ label: 'Open in maps', url: 'maps_url' }, { label: 'Nearby place', link: { param: 'place', value: 'nearby' } }],
        },
      },
    ] },
    { id: 'person', title: 'Person', blocks: [{ type: 'markdown', content: 'Person page' }] },
  ],
};

const payload = app ? appPayload : {
  title: 'Places', language: 'en', data_sources: { state: { artifact: 'art_' + 'b'.repeat(32) } },
  params: { person: { type: 'text', default: '' } },
  actions: {
    add_place: { label: 'Add place', inputs: { lat: { type: 'number', min: -90, max: 90 }, lon: { type: 'number', min: -180, max: 180 }, label: { type: 'text' } } },
    move_place: { label: 'Move place', inputs: { id: { type: 'text' }, lat: { type: 'number', min: -90, max: 90 }, lon: { type: 'number', min: -180, max: 180 } } },
    edit_place: { label: 'Edit place', inputs: { id: { type: 'text' }, label: { type: 'text' } } },
  },
  blocks: [{
    type: 'map', title: 'Family places', points: { query: 'SELECT * FROM place' }, height: 520,
    kinds: { birth: { label: 'Birth', color: 'teal', icon: 'baby' }, marriage: { label: 'Marriage', color: 'rose', icon: 'heart' }, residence: { label: 'Residence', color: 'amber', icon: 'house' } },
    link: { param: 'person', value: 'person_id', label: 'Open person' },
    add_action: { run: 'add_place', label: 'Add place', inputs: { lat: 'lat', lon: 'lon' } },
    move_action: { run: 'move_place', inputs: { id: 'id', lat: 'lat', lon: 'lon' }, when: { column: 'kind', equals: 'residence' } },
    point_actions: [{ run: 'edit_place', icon: 'pencil', label: 'Edit', inputs: { id: 'id', label: 'label' } }],
  }],
};
// ?slow=ms: every evaluation after the first answers late, like a slow source.
const slow = Number(query.get('slow') ?? 0);
let evaluations = 0;
const dataClient: DocumentDataClient = {
  async evaluate(requested, page) {
    const params = { person: '', ...(app ? { place: '' } : {}), ...(requested ?? {}) };
    fixtureWindow.__mapParams = params;
    if (slow && evaluations++ > 0) await new Promise(resolve => setTimeout(resolve, slow));
    if (app) {
      const blocks = page === 'person' ? {} : {
        '$.pages[0].blocks[1]': { status: 'fresh', error: null, source_time: null, fields: {
          points: appPlaces.map(place => ({ ...place })), point_rows: appPeople.map(row => ({ ...row })),
        } },
      };
      return {
        deliverable_id: id, source_vector: {}, params, invalid_params: [], default_params: { place: '', person: '' },
        options: { place: appPayload.params.place.options }, blocks,
        evaluated_at: '2026-12-02T10:00:00Z', evaluator_version: 'rich-data-1',
      } as never;
    }
    return {
      deliverable_id: id, source_vector: {}, params, options: {}, invalid_params: [], default_params: { person: '' },
      blocks: { '$.blocks[0]': { status: 'fresh', error: null, source_time: null, fields: { points: places.map(place => ({ ...place })) } } },
      evaluated_at: '2026-12-02T10:00:00Z', evaluator_version: 'rich-data-1',
    } as never;
  },
  async definition() { return { deliverable_id: id, rich_payload: payload as never }; },
  watch(changed) { watcher = changed; return () => { watcher = undefined; }; },
};
const actionClient: DocumentActionClient = {
  async list() { return { items: runs, can_act: true, can_inspect: true }; },
  async upload() { throw new Error('No uploads.'); },
  async file() { throw new Error('No files.'); },
  async run(_id, action, input) {
    fixtureWindow.__mapRuns.push({ action, inputs: input.inputs });
    const run: ActionRun = {
      run_id: `run_${runs.length + 1}`, deliverable_id: id, action, triggered_by: 'user:owner@test.invalid',
      surface: 'owner', guest_label: null, status: 'running', outcome_summary: null, error: null, task_id: null,
      submission_id: null, created_at: new Date().toISOString(), completed_at: null, conversation_id: null,
      share_id: null, inputs: input.inputs, params: {}, steps: [], owner_attention: null,
    };
    runs = [run, ...runs];
    setTimeout(() => {
      const inputs = input.inputs as Record<string, unknown>;
      if (action === 'move_place') {
        const place = places.find(item => item.id === inputs.id);
        if (place) { place.lat = Number(inputs.lat); place.lon = Number(inputs.lon); }
      } else if (action === 'add_place') {
        places.push({ id: `new${places.length}`, lat: Number(inputs.lat), lon: Number(inputs.lon), label: String(inputs.label || 'New place'), kind: 'residence', detail: '', person_id: '' });
      }
      run.status = 'completed'; head++;
      emit();
    }, delay);
    return { ...run };
  },
};
mount(RichDeliverable, {
  target: document.getElementById('app')!,
  props: {
    payload, instanceId: id, surface: 'standalone', title: 'Places', audioEnabled: false,
    mediaUrlFor: (key: string) => `/api/v1/deliverables/${id}/media/${key}`,
  },
  context: new Map<symbol, unknown>([[DOCUMENT_DATA_CLIENT, dataClient], [DOCUMENT_ACTION_CLIENT, actionClient]]),
});
