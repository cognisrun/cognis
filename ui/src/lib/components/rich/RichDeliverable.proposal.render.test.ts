import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { request } from '$lib/feedback/transport';
import RichDeliverable from './RichDeliverable.svelte';

vi.mock('$lib/feedback/transport', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/feedback/transport')>(),
  request: vi.fn(),
}));

const id = 'dlv_' + 'a'.repeat(32);
const actions = {
  apply: { label: 'Apply', workflow: 'apply', inputs: {
    proposal_id: { type: 'text', max_length: 64 },
    selected: { type: 'enum', multiple: true, options: [1, 2, 3, 4] },
  } },
  dismiss: { label: 'Dismiss', workflow: 'dismiss', inputs: { proposal_id: { type: 'text', max_length: 64 } } },
};
const rows = [
  { n: 1, group: 'Mail', title: 'Reply to the supplier', meta: 'Draft in the outbox', mode: 'ask', proposal_id: 'p1' },
  { n: 2, group: 'Mail', title: 'Archive the thread', mode: 'auto', proposal_id: 'p1' },
  { n: 3, group: 'Calendar', title: 'Hold Friday morning', selected: false, proposal_id: 'p1' },
  { n: 4, group: 'Calendar', title: 'Invite the reviewer', result: 'failed', reason: 'Calendar offline', proposal_id: 'p1' },
];
let runs: Record<string, unknown>[] = [];
let canAct = true;
let dataRows: unknown[] = rows;
let dataFails = false;

function run(action: string, status: string, error: string | null = null) {
  return {
    run_id: 'run_1', deliverable_id: id, action, triggered_by: 'user:owner@example.com', surface: 'owner',
    guest_label: null, status, outcome_summary: null, error, task_id: null, submission_id: null,
    created_at: '2026-12-24T10:00:00Z', completed_at: null, conversation_id: null, share_id: null,
    inputs: {}, params: {}, steps: [], owner_attention: null,
  };
}
const posts = () => vi.mocked(request).mock.calls.filter(([, init]) => init?.method === 'POST');

beforeAll(async () => { await import('./blocks/WorkBlocks.svelte'); });
beforeEach(() => {
  runs = []; canAct = true; dataRows = rows; dataFails = false;
  localStorage.clear();
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', vi.fn(async () => dataFails ? Response.json({ detail: 'Source read failed' }, { status: 500 }) : Response.json({
    deliverable_id: id, source_vector: {}, params: {}, options: {}, invalid_params: [],
    blocks: { '$.blocks[0]': { status: 'fresh', fields: { rows: dataRows }, error: null, source_time: null } },
    evaluated_at: '2026-12-24T10:00:00Z', evaluator_version: 'rich-data-1',
  })));
  vi.mocked(request).mockImplementation((async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      runs = [run(url.includes('/dismiss/') ? 'dismiss' : 'apply', 'running')];
      return runs[0];
    }
    return { items: runs, can_act: canAct, can_inspect: canAct };
  }) as never);
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.mocked(request).mockReset(); });

function show(blockRows: unknown[] = rows, exportMode = false) {
  render(RichDeliverable, { props: { instanceId: id, surface: 'standalone', exportMode, payload: {
    actions, blocks: [{ type: 'proposal', title: 'Proposed actions', rows: blockRows, apply: 'apply', dismiss: 'dismiss' }],
  } } });
}
// Rows from a query: what the apply workflow writes shows on the next data load.
function showQuery() {
  render(RichDeliverable, { props: { instanceId: id, surface: 'standalone', payload: {
    data_sources: { state: { artifact: 'art_' + 'b'.repeat(32) } }, actions,
    blocks: [{ type: 'proposal', title: 'Proposed actions', rows: { query: 'SELECT * FROM state' }, apply: 'apply', dismiss: 'dismiss' }],
  } } });
}

describe('Rich proposal', () => {
  it('groups rows, shows when each runs and applies the chosen ones once', async () => {
    showQuery();
    const apply = await screen.findByRole('button', { name: 'Apply 2' }, { timeout: 20000 });
    expect(screen.getByRole('group', { name: 'Mail' })).toBeVisible();
    expect(screen.getByRole('group', { name: 'Calendar' })).toBeVisible();
    expect(screen.getByText('Draft in the outbox')).toBeVisible();
    expect(screen.getAllByText('After your OK')[0]).toBeVisible();
    expect(screen.getByText('Runs now')).toBeVisible();
    // An applied row shows its result and why, and has no switch.
    expect(screen.getByText('Failed')).toBeVisible();
    expect(screen.getByText('Calendar offline')).toBeVisible();
    expect(screen.queryByRole('switch', { name: /Invite the reviewer/ })).toBeNull();

    expect(screen.getByRole('switch', { name: /Hold Friday morning/ })).not.toBeChecked();
    await fireEvent.click(screen.getByRole('switch', { name: /Hold Friday morning/ }));
    await fireEvent.click(screen.getByRole('switch', { name: /Archive the thread/ }));
    await fireEvent.click(screen.getByRole('button', { name: 'Apply 2' }));
    await fireEvent.click(screen.getByRole('button', { name: /Apply|Applying/ }));

    await waitFor(() => expect(posts()).toHaveLength(1));
    const [url, init] = posts()[0];
    expect(url).toContain('/actions/apply/runs');
    const body = JSON.parse(String(init?.body));
    expect(body.inputs).toEqual({ proposal_id: 'p1', selected: [1, 3] });
    expect(body.idempotency_key).toEqual(expect.any(String));
    expect(await screen.findByText('Applying…')).toBeVisible();
    expect(screen.getByRole('switch', { name: /Reply to the supplier/ })).toBeDisabled();

    dataRows = rows.map((row) => row.n === 4 || row.n === 2 ? row : { ...row, result: 'done' });
    runs = [run('apply', 'completed')];
    expect(await screen.findByText('Applied', {}, { timeout: 20000 })).toBeVisible();
    expect(screen.getAllByText('Done')).toHaveLength(2);
    // The row left out keeps the reader's choice across the reload and can still be applied.
    const archive = screen.getByRole('switch', { name: /Archive the thread/ });
    expect(archive).not.toBeChecked();
    await fireEvent.click(archive);
    expect(screen.getByRole('button', { name: 'Apply 1' })).toBeEnabled();
  }, 40000);

  it('never offers Apply again for a run that completed but whose rows did not reload', async () => {
    showQuery();
    await fireEvent.click(await screen.findByRole('button', { name: 'Apply 2' }, { timeout: 20000 }));
    await waitFor(() => expect(posts()).toHaveLength(1));
    dataFails = true;
    runs = [run('apply', 'completed')];
    expect(await screen.findByText(/data could not be reloaded/, {}, { timeout: 20000 })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Apply 2' })).toBeDisabled();
    expect(posts()).toHaveLength(1);
  }, 40000);

  it('shows a failed apply and lets the reader try again', async () => {
    show();
    await fireEvent.click(await screen.findByRole('button', { name: 'Apply 2' }, { timeout: 20000 }));
    runs = [run('apply', 'failed', 'Mailbox unavailable')];
    expect(await screen.findByText(/Mailbox unavailable/, {}, { timeout: 20000 })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Apply 2' })).toBeEnabled();
  }, 40000);

  it('dismisses with only the proposal id', async () => {
    show();
    await fireEvent.click(await screen.findByRole('button', { name: 'Dismiss' }, { timeout: 20000 }));
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect(posts()[0][0]).toContain('/actions/dismiss/runs');
    expect(JSON.parse(String(posts()[0][1]?.body)).inputs).toEqual({ proposal_id: 'p1' });
  });

  it('cannot apply with nothing selected', async () => {
    show(rows.map((row) => ({ ...row, selected: false })));
    expect(await screen.findByRole('button', { name: 'Nothing selected' }, { timeout: 20000 })).toBeDisabled();
  });

  it.each(['reader', 'export'])('shows a %s the rows without switches or buttons', async (mode) => {
    canAct = false;
    show(rows, mode === 'export');
    expect(await screen.findByText('Reply to the supplier', {}, { timeout: 20000 })).toBeVisible();
    expect(screen.getAllByText('After your OK')[0]).toBeVisible();
    expect(screen.queryByRole('switch')).toBeNull();
    expect(screen.queryByRole('button', { name: /Apply|Dismiss/ })).toBeNull();
  });

  it('shows the empty state for no rows', async () => {
    show([]);
    expect(await screen.findByText('No proposed actions', {}, { timeout: 20000 })).toBeVisible();
  });
});
