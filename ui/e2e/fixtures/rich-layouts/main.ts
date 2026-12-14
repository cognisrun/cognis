import { mount } from 'svelte';
import RichDeliverable from '../../../src/lib/components/rich/RichDeliverable.svelte';
import { DOCUMENT_DATA_CLIENT, type DocumentDataClient } from '../../../src/lib/components/rich/live-data';
import { DOCUMENT_ACTION_CLIENT, type ActionRun, type DocumentActionClient } from '../../../src/lib/components/rich/actions';
import { setViewerTheme } from '../../../src/lib/components/rich/viewer-theme';
import { projectAppearance } from '../../../src/lib/theme/appearance';
import type { ThemeFamily } from '../../../src/lib/theme/catalog';
import '../../../src/app.css';

// Synthetic garage: picture cards, list rows, empty state and focus callout with fake actions.
//   ?family=classic|porcelain|paper|gruvbox  ?theme=light|dark  ?layout=cards|table|list (the garage table)
//   ?pages=1 splits the garage into six pages; ?metrics=1 adds an icon metric strip
const query = new URLSearchParams(location.search);
const family = (query.get('family') ?? 'classic') as ThemeFamily;
const theme = query.get('theme') === 'light' ? 'light' : 'dark';
projectAppearance(family, theme);
setViewerTheme(theme);

const id = 'dlv_' + 'd'.repeat(32);
const art = (name: string, body: string) => `data:image/svg+xml;utf8,${encodeURIComponent(
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 170"><rect width="320" height="170" fill="${name}"/>${body}</svg>`)}`;
const car = (fill: string) => `<rect x="40" y="80" width="240" height="46" rx="14" fill="${fill}"/><rect x="90" y="52" width="130" height="40" rx="14" fill="${fill}"/><circle cx="96" cy="130" r="20" fill="#223"/><circle cx="224" cy="130" r="20" fill="#223"/>`;
const media: Record<string, string> = {
  ['media_' + 'a'.repeat(24)]: art('#cfe0f5', car('#2563c9')),
  ['media_' + 'b'.repeat(24)]: art('#f1e0cf', car('#c9792a')),
};
const refs = ['art_' + '1'.repeat(32), 'art_' + '2'.repeat(32)];

const actions = {
  add_service: { label: 'Add service', inputs: { car: { type: 'text', max_length: 40 }, what: { type: 'text', max_length: 80 } } },
  rate: { label: 'Rate car', inputs: { car: { type: 'text', max_length: 40 } } },
  add_car: { label: 'Add a car', inputs: { name: { type: 'text', max_length: 40 } } },
};
const cars = [
  { id: 'wagon', photo: refs[0], name: 'Family Wagon', details: '2019 estate · diesel', status: 'Due soon', tone: 'warning', km: 52000, oil: 'Jun 2027', inspection: '31 Jan' },
  { id: 'hatch', photo: refs[1], name: 'City Hatch', details: '2021 hatchback · petrol', status: 'All good', tone: 'positive', km: 31000, oil: 'May 2027', inspection: 'Oct 2027' },
];
const layout = query.get('layout');
const garage = {
  type: 'data_table', title: 'Your cars', row_key: 'id', ...(layout ? { layout } : {}),
  row_action: { run: 'rate', input: 'car' },
  row_actions: [{ run: 'add_service', label: 'Add service', icon: 'plus', inputs: { car: 'id' } }],
  columns: [
    { key: 'photo', label: 'Photo', format: 'image', priority: 2, images: [{ key: 'media_' + 'a'.repeat(24), alt: 'Family Wagon' }, { key: 'media_' + 'b'.repeat(24), alt: 'City Hatch' }] },
    { key: 'name', label: 'Car', priority: 1 },
    { key: 'status', label: 'Status', priority: 1 },
    { key: 'km', label: 'Odometer', priority: 1, unit: 'suffix: km' },
    { key: 'oil', label: 'Oil change', priority: 2 },
    { key: 'inspection', label: 'Inspection', priority: 2 },
    { key: 'details', label: 'Details', priority: 3 },
  ],
  rows: cars,
};
const attention = {
  type: 'data_table', title: 'Needs attention', row_key: 'id', layout: 'list', trailing_column: 'when',
  columns: [{ key: 'name', label: 'What', priority: 1 }, { key: 'detail', label: 'Detail', priority: 1 }, { key: 'when', label: 'When', priority: 2 }],
  rows: [
    { id: 'a', name: 'Inspection', detail: 'Family Wagon', when: '31 Jan 2027', tone: 'warning' },
    { id: 'b', name: 'Ask the garage about the brake noise', detail: 'Family Wagon · a squeal in the rain', when: 'Noted 2 Dec', tone: 'info' },
  ],
};
const empty = {
  type: 'data_table', title: 'Sold cars', row_key: 'id', columns: [{ key: 'name', label: 'Car' }], rows: [],
  empty: { title: 'No sold cars', body: 'Cars you archive appear here.', run: 'add_car' },
};
const focus = {
  type: 'callout', variant: 'focus', tone: 'warning', title: 'Family Wagon: inspection in 7 weeks',
  content: 'Due 31 January 2027. Your agent will remind you two weeks before.', run: 'add_service',
};
const strip = {
  type: 'columns', blocks: [
    { type: 'metric', title: 'Open items', value: 27, icon: 'alert', tone: 'warning' },
    { type: 'metric', title: 'Next service', value: '31 Jan', icon: 'calendar' },
    { type: 'metric', title: 'Checked today', value: 3, icon: 'check', tone: 'positive' },
  ],
};
const blocks = [...(query.get('metrics') ? [strip] : []), focus, garage, attention, empty];
const pageTitles = ['For you', 'Agents', 'History', 'Activity', 'Checks', 'Garden'];
const pageIcons = ['alert', 'activity', 'clock', 'activity', 'check', 'calendar'];
const pages = pageTitles.map((title, index) => ({
  id: title.toLowerCase().replace(/ /g, '-'), title, icon: pageIcons[index],
  blocks: index === 0 ? blocks : [{ type: 'markdown', content: `${title} page.` }],
}));
const builtIn = {
  title: 'Garage', data_sources: { state: { artifact: 'art_' + 'b'.repeat(32) } }, actions,
  media_manifest: { ['media_' + 'a'.repeat(24)]: { artifact_ref: refs[0], mime_type: 'image/svg+xml' }, ['media_' + 'b'.repeat(24)]: { artifact_ref: refs[1], mime_type: 'image/svg+xml' } },
  ...(query.get('pages') ? { type: 'dashboard', pages } : { blocks }),
};

const runs: ActionRun[] = [];
(window as unknown as { __runs: ActionRun[] }).__runs = runs;
const dataClient: DocumentDataClient = {
  async evaluate() {
    return { deliverable_id: id, source_vector: {}, params: {}, options: {}, invalid_params: [], default_params: {}, blocks: {},
      evaluated_at: '2026-11-17T10:00:00Z', evaluator_version: 'rich-data-1' } as never;
  },
  async definition() { return { deliverable_id: id, rich_payload: builtIn as never }; },
  watch() { return () => {}; },
};
const actionClient: DocumentActionClient = {
  async list() { return { items: runs, can_act: true, can_inspect: true }; },
  async upload() { throw new Error('No uploads.'); },
  async file() { throw new Error('No files.'); },
  async run(_id, action, input) {
    const run: ActionRun = {
      run_id: `run_${runs.length + 1}`, deliverable_id: id, action, triggered_by: 'user:owner@test.invalid',
      surface: 'owner', guest_label: null, status: 'running', outcome_summary: null, error: null, task_id: null,
      submission_id: null, created_at: new Date().toISOString(), completed_at: null, conversation_id: null,
      share_id: null, inputs: input.inputs, params: {}, steps: [], owner_attention: null,
    };
    runs.push(run);
    return { ...run };
  },
};

const loaded = (window as unknown as { __capture?: { payload: typeof builtIn; media: Record<string, string> } }).__capture;
const payload = loaded?.payload ?? builtIn;
const urls = loaded?.media ?? media;
mount(RichDeliverable, {
  target: document.getElementById('app')!,
  // `?surface=embedded` is the in-app viewer, which takes the account's theme family; standalone keeps its own palette.
  props: { payload, instanceId: id, surface: query.get('surface') === 'embedded' ? 'embedded' : 'standalone', hosted: query.get('surface') === 'embedded',
    title: payload.title, audioEnabled: false, mediaUrlFor: (key: string) => urls[key] ?? '' },
  context: new Map<symbol, unknown>([[DOCUMENT_DATA_CLIENT, dataClient], [DOCUMENT_ACTION_CLIENT, actionClient]]),
});
