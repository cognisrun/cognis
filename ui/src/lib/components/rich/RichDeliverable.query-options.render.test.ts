import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { request } from '$lib/feedback/transport';
import { resolveDataResponse } from '$lib/rich-deliverable';
import RichDeliverable from './RichDeliverable.svelte';

vi.mock('$lib/feedback/transport', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/feedback/transport')>(),
  request: vi.fn(async () => ({ items: [], can_act: false, can_inspect: false })),
}));

const id = 'dlv_' + 'e'.repeat(32);
const fresh = { status: 'fresh', fields: { value: 7 }, error: null, source_time: null };
const query = { query: 'SELECT id AS value, name AS label FROM garage.cars ORDER BY name' };
const payload = {
  title: 'Garage',
  data_sources: { garage: { artifact: 'art_' + 'f'.repeat(32) } },
  params: {
    car: { type: 'enum', options: query },
    owner: { type: 'enum', options: { query: 'SELECT owner FROM garage.trucks' } },
  },
  actions: {
    log_service: {
      label: 'Log service',
      inputs: { car: { type: 'enum', label: 'Car', options: query } },
      workflow: 'wf_service',
    },
  },
  blocks: [
    { type: 'select', title: 'Car', param: 'car' },
    { type: 'select', title: 'Owner', param: 'owner' },
    { type: 'metric', title: 'Services', value: { query: 'SELECT count(*) AS value FROM garage.services' } },
    { type: 'action', run: 'log_service' },
  ],
};
let failedInput = false;
let failedParam = true;
const posted: Record<string, unknown>[] = [];

function data(params: Record<string, unknown>) {
  return {
    deliverable_id: id, source_vector: {}, params, blocks: { '$.blocks[2]': fresh },
    invalid_params: failedParam ? ['owner'] : [],
    options: { car: ['c1', 'c2'], owner: failedParam ? [] : ['Ann'] },
    option_labels: { car: ['Fabia', 'Octavia'] },
    option_errors: failedParam ? { owner: 'options_failed' } : {},
    action_choices: { log_service: { car: 0 } },
    action_choice_sets: [['c1', 'c2']],
    action_choice_labels: [['Fabia', 'Octavia']],
    action_option_errors: failedInput ? { log_service: { car: 'options_failed' } } : {},
    action_defaults: {},
    evaluated_at: '2026-12-12T00:00:00Z', evaluator_version: 'rich-data-2',
  };
}

beforeEach(() => {
  failedInput = false;
  failedParam = true;
  posted.length = 0;
  vi.stubGlobal('EventSource', class { readyState = 1; addEventListener() {} close() {} });
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const params = JSON.parse(new URL(url, 'http://test.invalid').searchParams.get('params') ?? '{}');
    return Response.json(data({ car: 'c1', owner: failedParam ? null : 'Ann', ...params }));
  }));
  vi.mocked(request).mockImplementation(async (_url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      posted.push(JSON.parse(String(init.body)));
      return {
        run_id: 'run_1', deliverable_id: id, action: 'log_service', triggered_by: 'user:owner@test.invalid',
        surface: 'owner', guest_label: null, status: 'queued', outcome_summary: null, error: null,
        task_id: null, submission_id: null, created_at: '2026-12-12T00:00:00Z', completed_at: null,
        conversation_id: null, share_id: null, inputs: {}, params: {}, steps: [], owner_attention: null,
      } as never;
    }
    return { items: [], can_act: true, can_inspect: true } as never;
  });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.mocked(request).mockReset();
  vi.mocked(request).mockImplementation(async () => ({ items: [], can_act: false, can_inspect: false }) as never);
});

describe('enum options from a query', () => {
  beforeAll(async () => {
    await Promise.all([
      import('./ActionControl.svelte'), import('./blocks/FilterBlock.svelte'), import('./blocks/MetricBlock.svelte'),
    ]);
  });

  it('shows labels in a param select and sends the chosen value', async () => {
    render(RichDeliverable, { props: { instanceId: id, surface: 'standalone', payload } });
    const filters = await screen.findAllByRole('group', { name: 'Car' });
    const select = filters.find(group => group.tagName === 'FIELDSET')!;
    const octavia = await within(select).findByRole('button', { name: 'Octavia' });
    expect(within(select).getByRole('button', { name: 'Fabia' })).toHaveAttribute('aria-pressed', 'true');
    expect(within(select).queryByText('c2')).toBeNull();
    await fireEvent.click(octavia);
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) =>
      JSON.parse(new URL(String(url), 'http://test.invalid').searchParams.get('params') ?? '{}').car === 'c2')).toBe(true));
    await waitFor(() => expect(octavia).toHaveAttribute('aria-pressed', 'true'));
  });

  it('shows a failed options query as that control\'s error and keeps the page', async () => {
    render(RichDeliverable, { props: { instanceId: id, surface: 'standalone', payload } });
    const owner = (await screen.findAllByRole('group', { name: 'Owner' })).find(group => group.tagName === 'FIELDSET')!;
    expect(await within(owner).findByRole('alert')).toHaveTextContent('The choices could not be loaded.');
    const car = (await screen.findAllByRole('group', { name: 'Car' })).find(group => group.tagName === 'FIELDSET')!;
    expect(within(car).queryByRole('alert')).toBeNull();
    expect(await screen.findByText('Services')).toBeVisible();
  });

  it('labels action input choices and submits the value', async () => {
    failedParam = false;
    render(RichDeliverable, { props: { instanceId: id, surface: 'standalone', payload } });
    const choices = await screen.findByRole('radiogroup', { name: 'Car' });
    await fireEvent.click(within(choices).getByLabelText('Octavia'));
    const submit = screen.getByRole('button', { name: 'Log service' });
    await waitFor(() => expect(submit).toBeEnabled());
    await fireEvent.click(submit);
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0].inputs).toEqual({ car: 'c2' });
  });

  it('shows a failed input options query next to the input', async () => {
    failedInput = true;
    failedParam = false;
    render(RichDeliverable, { props: { instanceId: id, surface: 'standalone', payload } });
    const choices = await screen.findByRole('radiogroup', { name: 'Car' });
    expect(within(choices.parentElement!).getByRole('alert')).toHaveTextContent('The choices could not be loaded.');
  });
});

describe('resolveDataResponse', () => {
  it('gives each action input the labels of its shared choice list', () => {
    const resolved = resolveDataResponse({
      ...data({}),
      action_choices: { a: { car: 0, size: 1 }, b: { car: 0 } },
      action_choice_sets: [['c1', 'c2'], ['S', 'M']],
      action_choice_labels: [['Fabia', null], null],
    } as never);
    expect(resolved.action_options).toEqual({ a: { car: ['c1', 'c2'], size: ['S', 'M'] }, b: { car: ['c1', 'c2'] } });
    expect(resolved.action_option_labels).toEqual({ a: { car: ['Fabia', null] }, b: { car: ['Fabia', null] } });
  });
});
