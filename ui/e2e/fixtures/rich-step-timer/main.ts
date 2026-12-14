import { mount } from 'svelte';
import RichDeliverable from '../../../src/lib/components/rich/RichDeliverable.svelte';
import { DOCUMENT_DATA_CLIENT, type DocumentDataClient } from '../../../src/lib/components/rich/live-data';
import '../../../src/app.css';

// A V60 recipe whose scale and summary follow the selected dose.
// The spec drives the clock with the page clock, so no real minutes pass.
const id = 'dlv_' + 'e'.repeat(32);
const steps = [
  { at: 0, label: 'Bloom', sub: '50 g, swirl gently', target: 50 },
  { at: 45, label: 'Second pour', sub: '+50 g in circles until 1:00', target: 100 },
  { at: 90, label: 'Final pour', sub: '+150 g, slowly and evenly, a very long line of instructions to check wrapping', target: 250 },
  { at: 180, label: 'Drawdown', sub: 'Done by 3:30', end: true },
];
const fixtureWindow = window as unknown as { __timerParams: Record<string, unknown> };
fixtureWindow.__timerParams = {};

const payload = {
  title: 'Brew', language: 'en', timezone: 'UTC', data_sources: { state: { artifact: 'art_' + 'c'.repeat(32) } },
  params: { dose: { type: 'enum', options: [15, 20, 25], default: 15 } },
  blocks: [
    { type: 'segmented', param: 'dose', title: 'Dose (g)' },
    {
      type: 'step_timer', title: 'Hoffmann V60', steps,
      scale: { bind: "{{ {'base': 15, 'value': params.dose} }}" },
      summary: { bind: "{{ [{'label': 'Dose (g)', 'value': params.dose}] }}" },
    },
  ],
};
const dataClient: DocumentDataClient = {
  async evaluate(requested) {
    const params = { dose: 15, ...(requested ?? {}) };
    fixtureWindow.__timerParams = params;
    const summary = [{ label: 'Dose (g)', value: params.dose }];
    return {
      deliverable_id: id, source_vector: {}, params, options: { dose: [15, 20, 25] }, invalid_params: [], default_params: { dose: 15 },
      blocks: { '$.blocks[1]': { status: 'fresh', error: null, source_time: null, fields: { steps, summary, scale: { base: 15, value: Number(params.dose) } } } },
      evaluated_at: '2026-03-10T10:00:00Z', evaluator_version: 'rich-data-1',
    } as never;
  },
  async definition() { return { deliverable_id: id, rich_payload: payload as never }; },
  watch() { return () => {}; },
};
mount(RichDeliverable, {
  target: document.getElementById('app')!,
  props: { payload, instanceId: id, surface: 'standalone', title: 'Brew', audioEnabled: false, mediaUrlFor: () => '' },
  context: new Map<symbol, unknown>([[DOCUMENT_DATA_CLIENT, dataClient]]),
});
