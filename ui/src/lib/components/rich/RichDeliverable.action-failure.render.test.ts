import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { request } from '$lib/feedback/transport';
import { closeTaskDetails, taskDetailsTarget } from '$lib/stores/taskDetails';
import RichDeliverable from './RichDeliverable.svelte';

vi.mock('$lib/feedback/transport', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/feedback/transport')>(),
  request: vi.fn(),
}));

const id = 'dlv_' + 'd'.repeat(32);
const payload = {
  title: 'Decisions',
  actions: {
    lapse: { label: 'Let it lapse', group: 'decision', workflow: 'wf_lapse' },
    keep: { label: 'Keep it', group: 'decision', workflow: 'wf_keep' },
  },
  blocks: [{ type: 'action', run: 'lapse' }, { type: 'action', run: 'keep' }],
};
const REASON = 'The decision is already closed.';
const CONFLICT = 'Source revision conflict. Latest head: dlv_x. Refresh and run again.';

let runs: Record<string, unknown>[] = [];
let posted: string[] = [];
let listing: 'ok' | 'down' = 'ok';
function run(action: string, status: string, created: string, extra: Record<string, unknown> = {}) {
  return {
    run_id: `run_${action}_${created}`, deliverable_id: id, action, triggered_by: 'user:owner@example.org',
    surface: 'owner', guest_label: null, status, outcome_summary: null, error: null,
    error_source: null,
    task_id: `task_${action}`, submission_id: null, created_at: created,
    completed_at: status === 'running' ? null : created, conversation_id: null, share_id: null,
    inputs: {}, params: {}, steps: [], owner_attention: null, ...extra,
  };
}

class Events {
  addEventListener() {}
  close() {}
}

beforeAll(async () => {
  await Promise.all([import('./ActionControl.svelte'), import('./ActionRunsPanel.svelte')]);
});
beforeEach(() => {
  runs = []; posted = []; listing = 'ok'; closeTaskDetails();
  vi.stubGlobal('EventSource', Events);
  // The run list opens in a sheet that animates; jsdom has no Web Animations.
  Element.prototype.animate = (() => ({ finished: Promise.resolve(), cancel() {}, addEventListener() {} })) as never;
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => String(input).endsWith('/definition')
    ? Response.json({ deliverable_id: id, rich_payload: payload })
    : Response.json({
      deliverable_id: id, source_vector: {}, params: {}, options: {}, invalid_params: [], blocks: {},
      evaluated_at: '2026-12-19T08:00:00Z', evaluator_version: 'rich-data-1',
    })));
  vi.mocked(request).mockImplementation((async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      const action = /\/actions\/([^/]+)\/runs/.exec(url)![1];
      posted.push(action);
      const started = run(action, 'running', new Date().toISOString().replace(/\.\d+Z$/, 'Z'));
      runs = [started, ...runs];
      return started;
    }
    if (listing === 'down') throw Object.assign(new Error('Service unavailable'), { status: 503 });
    return { items: runs, can_act: true, can_inspect: true };
  }) as never);
});
afterEach(() => { delete (Element.prototype as { animate?: unknown }).animate; cleanup(); vi.unstubAllGlobals(); vi.mocked(request).mockReset(); closeTaskDetails(); });

const show = (shown: Record<string, unknown> = payload) => render(RichDeliverable, { props: { instanceId: id, surface: 'standalone', payload: shown } });

const refused = (action: string, created: string) => run(action, 'failed', created, { error: REASON, error_source: 'document' });
const failed = (action: string, created: string, error: string | null = null) => run(action, 'failed', created, { error });
const button = (label: string) => screen.findByRole('button', { name: new RegExp(`^${label}`) }, { timeout: 5000 });
const detail = () => screen.findByTestId('action-detail');

describe('a document action that did not succeed', () => {
  it('shows a refusal as a quiet state of the button; its detail holds the author\'s words and a way to try again', async () => {
    runs = [refused('lapse', '2026-12-19T08:05:00Z')];
    show();

    const lapse = await button('Let it lapse');
    expect(lapse).toHaveAttribute('data-outcome', 'refusal');
    expect(screen.getByTestId('action-outcome')).toHaveTextContent('Not now');
    // Nothing else sits next to the button.
    expect(screen.queryByTestId('action-failure')).toBeNull();
    expect(screen.queryByRole('button', { name: /Try again|Technical details|View run/ })).toBeNull();
    expect(screen.queryByText(REASON)).toBeNull();

    // It decides nothing: the other alternative stays available.
    expect(screen.getByRole('button', { name: 'Keep it' })).toBeEnabled();
    await fireEvent.click(lapse);
    const sheet = await detail();
    expect(sheet).toHaveAttribute('data-kind', 'refusal');
    expect(screen.getByTestId('action-detail-message')).toHaveTextContent(REASON);
    expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled();
    expect(screen.queryByRole('button', { name: 'Technical details' })).toBeNull();
    expect(document.body.textContent).not.toMatch(/\btasks?\b|\bruns?\b/i);
    expect(posted).toEqual([]);
  });

  it('says the outcome under the button, never inside its fill, and names it as the button\'s description', async () => {
    runs = [refused('lapse', '2026-12-19T08:05:00Z')];
    show();

    const lapse = await button('Let it lapse');
    expect(lapse).toHaveAccessibleName('Let it lapse');
    expect(lapse).toHaveAccessibleDescription('Not now');
    expect(lapse.contains(screen.getByTestId('action-outcome'))).toBe(false);
  });

  it('shows the options of a decision as one set of buttons, without a card or a play icon each', async () => {
    show();

    await button('Let it lapse');
    const set = document.querySelector('.rich-action-set')!;
    expect([...set.querySelectorAll('button')].map((item) => item.textContent?.trim())).toEqual(['Let it lapse', 'Keep it']);
    expect(document.querySelector('.rich-card')).toBeNull();
    expect(set.querySelector('svg')).toBeNull();
  });

  it('shows a failure as a state of the button, and its detail offers Try again and, out of the way, Technical details', async () => {
    runs = [failed('lapse', '2026-12-19T08:05:00Z')];
    show();

    const lapse = await button('Let it lapse');
    expect(lapse).toHaveAttribute('data-outcome', 'failure');
    expect(screen.getByTestId('action-outcome')).toHaveTextContent("Didn't go through");
    expect(screen.queryByRole('button', { name: /Try again|Technical details|View run/ })).toBeNull();
    expect(screen.queryByRole('link', { name: /Result/ })).toBeNull();

    // Tapping opens the detail instead of running again.
    await fireEvent.click(lapse);
    const sheet = await detail();
    expect(sheet).toHaveAttribute('data-kind', 'failure');
    expect(sheet).toHaveTextContent('Something went wrong while running this.');
    expect(sheet.textContent).not.toMatch(/\btasks?\b|\bruns?\b/i);
    expect(posted).toEqual([]);

    await fireEvent.click(screen.getByRole('button', { name: 'Technical details' }));
    expect(get(taskDetailsTarget)).toMatchObject({ taskId: 'task_lapse' });
  });

  it('adds the reason when the run has one worth showing, and dates the failure instead of counting runs', async () => {
    runs = [failed('lapse', '2026-12-19T08:06:00Z', 'The decision is closed.'), failed('lapse', '2026-12-19T08:05:00Z')];
    show();
    await fireEvent.click(await button('Let it lapse'));
    const sheet = await detail();
    expect(sheet).toHaveTextContent('The decision is closed.');
    expect(screen.getByTestId('action-detail-date')).toHaveTextContent(/^Didn't go through \(\d{1,2} \w{3}\)$/);
    expect(document.body.textContent).not.toMatch(/\d\s*×|times/);
  });

  it('shows an outcome of an older revision of the document as history: the button looks normal', async () => {
    runs = [{ ...failed('lapse', '2026-12-19T08:05:00Z'), deliverable_id: 'dlv_' + 'e'.repeat(32) }];
    show();
    await screen.findByRole('button', { name: 'Let it lapse' });
    await new Promise((resolve) => setTimeout(resolve, 600));
    expect(screen.queryByTestId('action-outcome')).toBeNull();
    expect(screen.getByRole('button', { name: 'Let it lapse' })).not.toHaveAttribute('data-outcome');
    // Nor does the old failure show as a pill, or open its task.
    expect(screen.queryByText('Failed')).toBeNull();
    expect(screen.queryByRole('link', { name: /Result/ })).toBeNull();
  });

  it('shows a success of an older revision as one quiet line, without a pill or a link to its task', async () => {
    runs = [{ ...run('lapse', 'completed', '2026-12-10T08:05:00Z'), deliverable_id: 'dlv_' + 'e'.repeat(32) }];
    show();
    await screen.findByRole('button', { name: 'Let it lapse' });
    expect(await screen.findByTestId('action-last-done')).toHaveTextContent(/^Last done \d{1,2} Dec$/);
    expect(screen.queryByText(/^Done/)).toBeNull();
    expect(screen.queryByRole('link', { name: /Result/ })).toBeNull();
  });

  it('asks for a refresh, not a blind retry, when the document changed under the run', async () => {
    runs = [run('lapse', 'failed', '2026-12-19T08:05:00Z', { error: CONFLICT, error_source: 'revision' })];
    show();
    await fireEvent.click(await button('Let it lapse'));
    const sheet = await detail();
    expect(sheet).toHaveTextContent('The document changed.');
    expect(sheet).not.toHaveTextContent(/revision|dlv_/i);
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled();
    expect(screen.queryByRole('button', { name: 'Technical details' })).toBeNull();
  });

  it('opens its detail when a link names the action (a failed action\'s row or notification)', async () => {
    window.history.pushState({}, '', '/d/dlv_doc?action=lapse&via=row');
    runs = [failed('lapse', '2026-12-19T08:05:00Z')];
    show();
    expect(await detail()).toHaveAttribute('data-kind', 'failure');
    window.history.pushState({}, '', '/');
  });

  it('opens it again when the same link is followed a second time', async () => {
    runs = [failed('lapse', '2026-12-19T08:05:00Z')];
    for (let visit = 0; visit < 2; visit += 1) {
      window.history.pushState({}, '', '/d/dlv_doc?action=lapse');
      show();
      expect(await detail()).toHaveAttribute('data-kind', 'failure');
      cleanup();
    }
    window.history.pushState({}, '', '/');
  });

  describe('Try again with what the person entered', () => {
    const photo = { artifact_id: 'art_' + 'a'.repeat(32), filename: 'cup.png', mime_type: 'image/png', size_bytes: 5 };
    const coffee = { title: 'Coffee', actions: { log: { label: 'Log coffee', workflow: 'wf', inputs: {
      note: { type: 'text', max_length: 80 },
      photo: { type: 'file', accept: ['image/*'], max_bytes: 1000, max_files: 1 },
    } } }, blocks: [{ type: 'action', run: 'log' }] };
    let bodies: Record<string, unknown>[] = [];
    let answers: (Error | null)[] = [];
    const entered = () => ({ ...failed('log', '2026-12-19T08:05:00Z'), can_retry: true, inputs: { note: 'Flat white', photo: [photo] } });
    beforeEach(() => {
      bodies = []; answers = []; runs = [entered()];
      const before = vi.mocked(request).getMockImplementation()!;
      vi.mocked(request).mockImplementation((async (url: string, init?: RequestInit) => {
        if (init?.method === 'POST') {
          bodies.push(JSON.parse(init.body as string));
          const answer = answers.shift();
          if (answer) throw answer;
        } else if (/action-runs\/run_/.test(url) && !url.endsWith('/fix')) return runs.find((item) => url.endsWith(encodeURIComponent(String(item.run_id))));
        return before(url, init);
      }) as never);
    });
    const openDetail = async () => {
      show(coffee);
      await waitFor(() => expect(document.querySelector('[data-outcome=failure]')).not.toBeNull(), { timeout: 5000 });
      await fireEvent.click(await button('Log coffee'));
      await detail();
    };

    it('runs the recorded data in one tap, without a form or an upload', async () => {
      await openDetail();
      await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
      await waitFor(() => expect(bodies).toHaveLength(1));
      expect(bodies[0]).toMatchObject({ retry_of: runs.at(-1)!.run_id, confirm_repeat: false, inputs: {} });
    });

    it('asks in the detail before repeating what may already be done', async () => {
      answers = [Object.assign(new Error('Part of this may already have been done. Run it again?'), { code: 'repeat_unconfirmed' })];
      await openDetail();
      await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
      const yes = await screen.findByRole('button', { name: 'Run it again' });
      expect(await detail()).toHaveTextContent('Part of this may already have been done.');
      await fireEvent.click(yes);
      await waitFor(() => expect(bodies.map((body) => body.confirm_repeat)).toEqual([false, true]));
    });

    it('opens the form filled in, photo included, when the document no longer takes the same data', async () => {
      answers = [Object.assign(new Error('note is too long'), { code: 'invalid_inputs', status: 422 })];
      await openDetail();
      await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
      expect(await screen.findByText('note is too long')).toBeVisible();
      expect(screen.getByTestId('action-kept-files')).toHaveTextContent('cup.png');
      const note = screen.getByRole('textbox') as HTMLInputElement;
      expect(note.value).toBe('Flat white');
      await fireEvent.input(note, { target: { value: 'Milk' } });
      await fireEvent.click(await button('Log coffee'));
      await waitFor(() => expect(bodies).toHaveLength(2));
      expect(bodies[1]).toMatchObject({ retry_of: entered().run_id, inputs: { note: 'Milk', photo: [photo.artifact_id] } });
    });

    it('asks in the form too before repeating what may already be done', async () => {
      const asks = () => Object.assign(new Error('Part of this may already have been done. Run it again?'), { code: 'repeat_unconfirmed' });
      answers = [asks()];
      await openDetail();
      await fireEvent.click(screen.getByRole('button', { name: 'Change what I entered' }));
      await fireEvent.click(await button('Log coffee'));
      expect(await screen.findByText('Part of this may already have been done. Run it again?')).toBeVisible();
      await waitFor(async () => expect(await button('Log coffee')).toBeEnabled());
      await fireEvent.click(await button('Log coffee'));
      await waitFor(() => expect(bodies.map((body) => body.confirm_repeat)).toEqual([false, true]));
    });

    it('fills the form of the row the failed run was for', async () => {
      const own = { ...entered(), inputs: { id: 'b', note: 'Flat white', photo: [photo] } };
      runs = [own];
      answers = [Object.assign(new Error('note is too long'), { code: 'invalid_inputs', status: 422 })];
      window.history.pushState({}, '', `/d/dlv_doc?action=log&run=${encodeURIComponent(String(own.run_id))}`);
      const inputs = { id: { type: 'text', max_length: 9 }, ...coffee.actions.log.inputs };
      show({ title: 'Coffee', actions: { log: { ...coffee.actions.log, inputs } }, blocks: [{
        type: 'data_table', row_key: 'id', columns: [{ key: 'id', label: 'Cup' }], rows: [{ id: 'a' }, { id: 'b' }],
        row_actions: [{ run: 'log', inputs: { id: 'id' } }],
      }] });
      await fireEvent.click(await screen.findByRole('button', { name: 'Try again' }, { timeout: 20000 }));
      expect(await screen.findByText('note is too long')).toBeVisible();
      expect(await screen.findAllByTestId('action-kept-files', {}, { timeout: 10000 })).toHaveLength(1);
      const form = document.querySelector<HTMLElement>('form[data-action-name=log]')!;
      expect(form).toHaveAccessibleName(/\bb$/);
      const [id, note] = within(form).getAllByRole('textbox') as HTMLInputElement[];
      expect(id.value).toBe('b');
      expect(note.value).toBe('Flat white');
      await fireEvent.input(note, { target: { value: 'Milk' } });
      await fireEvent.submit(form);
      await waitFor(() => expect(bodies.at(-1)).toMatchObject({ inputs: { id: 'b', note: 'Milk', photo: [photo.artifact_id] } }));
      window.history.pushState({}, '', '/');
    });

    it('opens the detail of the run a link names, also when the document changed since and a row holds the button', async () => {
      runs = [{ ...entered(), deliverable_id: 'dlv_' + 'e'.repeat(32), error: 'The ledger was locked.' }];
      window.history.pushState({}, '', `/d/dlv_doc?action=log&run=${encodeURIComponent(String(runs[0].run_id))}`);
      show({ ...coffee, blocks: [{ type: 'markdown', content: 'Rows' }] });
      const sheet = await screen.findByTestId('action-detail', {}, { timeout: 5000 });
      await waitFor(() => expect(sheet).toHaveTextContent('The ledger was locked.'));
      await fireEvent.click(await screen.findByRole('button', { name: 'Try again' }));
      await waitFor(() => expect(bodies[0]).toMatchObject({ retry_of: runs.at(-1)!.run_id }));
      expect(screen.getAllByTestId('action-detail')).toHaveLength(1);
      window.history.pushState({}, '', '/');
    });
  });

  it('opens the page the button is on', async () => {
    window.history.pushState({}, '', '/d/dlv_doc?action=lapse');
    runs = [failed('lapse', '2026-12-19T08:05:00Z')];
    show({ title: 'Decisions', actions: payload.actions, pages: [
      { id: 'overview', title: 'Overview', blocks: [{ type: 'markdown', content: 'Nothing here.' }] },
      { id: 'open', title: 'Open', blocks: [{ type: 'columns', children: [{ type: 'action', run: 'lapse' }] }] },
    ] });
    expect(await detail()).toHaveAttribute('data-kind', 'failure');
    expect(window.location.hash).toBe('#open');
    window.history.pushState({}, '', '/');
  });

  it('does not lock its choice group, so the next press runs', async () => {
    show();
    await fireEvent.click(await screen.findByRole('button', { name: 'Let it lapse' }));
    await waitFor(() => expect(posted).toEqual(['lapse']));

    // The run fails on the server and the view reads that on its next poll.
    runs = runs.map((item) => ({ ...item, ...failed('lapse', String(item.created_at)) }));
    await waitFor(() => expect(screen.getByTestId('action-outcome')).toBeInTheDocument(), { timeout: 5000 });
    expect(screen.queryByText(/^Chosen:/)).toBeNull();

    await fireEvent.click(await screen.findByRole('button', { name: 'Keep it' }));
    await waitFor(() => expect(posted).toEqual(['lapse', 'keep']));
  }, 15000);

  it('tries again from the detail and drops the state once the action is under way', async () => {
    runs = [failed('lapse', '2026-12-19T08:05:00Z')];
    show();
    await fireEvent.click(await button('Let it lapse'));
    await fireEvent.click(await screen.findByRole('button', { name: 'Try again' }));

    await waitFor(() => expect(posted).toEqual(['lapse']));
    await waitFor(() => expect(screen.queryByTestId('action-outcome')).toBeNull());
  });
});
