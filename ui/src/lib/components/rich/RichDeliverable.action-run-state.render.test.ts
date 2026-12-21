import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { request } from '$lib/feedback/transport';
import RichDeliverable from './RichDeliverable.svelte';

vi.mock('$lib/feedback/transport', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/feedback/transport')>(),
  request: vi.fn(),
}));

const id = 'dlv_' + 'c'.repeat(32);
const decision = {
  title: 'Article',
  actions: {
    write_now: { label: 'Write the draft now', group: 'article', workflow: 'wf_write' },
    postpone: { label: 'Postpone a week', group: 'article', workflow: 'wf_postpone' },
    skip: { label: "Don't write it", group: 'article', workflow: 'wf_skip' },
  },
  blocks: [
    { type: 'action', run: 'write_now' },
    { type: 'actions', items: [{ run: 'postpone' }, { run: 'skip' }] },
  ],
};

let runs: Record<string, unknown>[] = [];
let posted = 0;
function run(action: string, status: string, created: string, extra: Record<string, unknown> = {}) {
  return {
    run_id: `run_${action}_${created}`, deliverable_id: id, action, triggered_by: 'user:owner@example.org',
    surface: 'owner', guest_label: null, status, outcome_summary: null, error: status === 'failed' ? 'Failed.' : null,
    task_id: `task_${action}`, submission_id: null, created_at: created,
    completed_at: status === 'completed' ? created.replace(/:00Z$/, ':40Z') : null,
    conversation_id: null, share_id: null, inputs: {}, params: {}, steps: [], owner_attention: null, ...extra,
  };
}

class Events {
  addEventListener() {}
  close() {}
}

beforeAll(async () => {
  await Promise.all([import('./ActionControl.svelte'), import('./ActionRunsPanel.svelte'), import('./blocks/ActionsBlock.svelte'), import('./blocks/CardBlock.svelte')]);
});
beforeEach(() => {
  runs = []; posted = 0;
  vi.stubGlobal('EventSource', Events);
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => String(input).endsWith('/definition')
    ? Response.json({ deliverable_id: id, rich_payload: shown })
    : Response.json({
      deliverable_id: id, source_vector: {}, params: {}, options: {}, invalid_params: [], blocks: {},
      evaluated_at: '2026-12-19T08:00:00Z', evaluator_version: 'rich-data-1',
    })));
  vi.mocked(request).mockImplementation((async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      posted++;
      const action = /\/actions\/([^/]+)\/runs/.exec(url)![1];
      const started = run(action, 'running', new Date().toISOString().replace(/\.\d+Z$/, 'Z'));
      runs = [started, ...runs];
      return started;
    }
    return { items: runs, can_act: true, can_inspect: true };
  }) as never);
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.mocked(request).mockReset(); });

let shown: Record<string, unknown> = decision;
const show = (payload: Record<string, unknown> = decision) => {
  shown = payload;
  return render(RichDeliverable, { props: { instanceId: id, surface: 'standalone', payload } });
};

describe('Rich action buttons from their run records', () => {
  it('marks the recorded choice of a group and disables the other options on a fresh view', async () => {
    runs = [run('skip', 'completed', '2026-12-19T08:05:00Z')];
    show();

    expect(await screen.findByText("Chosen: Don't write it", {}, { timeout: 5000 })).toBeVisible();
    expect(screen.getByRole('button', { name: /^Done · .+ · View run$/ })).toBeVisible();
    expect(screen.getByRole('link', { name: /Result/ })).toHaveAttribute('href', '/tasks/task_skip');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Write the draft now' })).toBeDisabled());
    expect(screen.getByRole('button', { name: 'Postpone a week' })).toBeDisabled();
    expect(screen.getByRole('button', { name: "Don't write it" })).toBeEnabled();
    expect(screen.getAllByText(/^Chosen:/)).toHaveLength(1);
  });

  it('leaves a group open when its only run failed and shows the failure on that button', async () => {
    runs = [run('postpone', 'failed', '2026-12-19T08:05:00Z')];
    show();

    // The button itself shows it did not go through; there is no status badge or run link next to it.
    expect(await screen.findByTestId('action-outcome', {}, { timeout: 5000 })).toHaveTextContent("Didn't go through");
    expect(screen.queryByRole('button', { name: /View run/ })).toBeNull();
    expect(screen.queryByText(/^Chosen:/)).toBeNull();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Write the draft now' })).toBeEnabled());
    expect(screen.getByRole('button', { name: "Don't write it" })).toBeEnabled();
  }, 15000);

  it('shows the newest state of repeated runs with their count, without a group', async () => {
    runs = [
      run('refresh', 'running', '2026-12-19T09:00:00Z'),
      run('refresh', 'completed', '2026-12-19T08:00:00Z'),
    ];
    show({ actions: { refresh: { label: 'Refresh stock', workflow: 'wf_refresh' } }, blocks: [{ type: 'action', run: 'refresh' }] });

    expect(await screen.findByRole('button', { name: /^Started · .+ · View run$/ }, { timeout: 5000 })).toBeVisible();
    expect(screen.queryByText(/^Chosen:/)).toBeNull();
  });

  it('keeps the chosen option after the run finishes and the document is opened again', async () => {
    show();
    const launcher = await screen.findByRole('button', { name: 'Postpone a week' }, { timeout: 5000 });
    await waitFor(() => expect(launcher).toBeEnabled());
    await fireEvent.click(launcher);
    const dialog = await screen.findByRole('dialog', { name: 'Postpone a week' });
    await fireEvent.click(within(dialog).getByRole('button', { name: 'Postpone a week' }));

    await waitFor(() => expect(posted).toBe(1));
    expect(await screen.findByRole('button', { name: /^Started · .+ · View run$/ })).toBeVisible();
    expect(screen.getByText('Chosen: Postpone a week')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Write the draft now' })).toBeDisabled();

    // The run finishes on the server; the view polls its record until it is done.
    runs = runs.map(item => ({ ...item, status: 'completed', completed_at: item.created_at }));
    expect(await screen.findByRole('button', { name: /^Done · .+ · View run$/ }, { timeout: 5000 })).toBeVisible();

    cleanup();
    show();
    expect(await screen.findByText('Chosen: Postpone a week', {}, { timeout: 5000 })).toBeVisible();
    expect(screen.getByRole('button', { name: /^Done · .+ · View run$/ })).toBeVisible();
    await waitFor(() => expect(screen.getByRole('button', { name: "Don't write it" })).toBeDisabled());
  }, 15000);
});
