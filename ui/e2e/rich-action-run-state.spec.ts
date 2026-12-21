import { expect, test } from '@playwright/test';
import { deliverable, deliverableId, libraryItem } from './fixtures/resource-revisions/data';

// A decision posted inline in chat: the reader taps one option, the run finishes, and after a
// reload the document still shows the choice from the action-run records alone.
const CAPTURES = process.env.RICH_ACTION_CAPTURES;
type Run = Record<string, unknown>;

const payload = {
  type: 'report', language: 'cs', title: 'Článek o deníku',
  actions: {
    write_now: { label: 'Napsat koncept teď', group: 'article', chat: 'Napiš koncept.' },
    postpone: { label: 'Odložit o týden', group: 'article', chat: 'Připomeň se za týden.' },
    skip: { label: 'Nepsat', group: 'article', chat: 'Položku zavři.' },
  },
  blocks: [
    { type: 'markdown', content: 'Mám napsat článek o deníku?' },
    { type: 'action', run: 'write_now' },
    { type: 'actions', items: [{ run: 'postpone' }, { run: 'skip' }] },
  ],
};

test('a decision taken inline in chat keeps its choice after the run ends and a reload', async ({ page }, info) => {
  const errors: string[] = [];
  let runs: Run[] = [];
  page.on('pageerror', err => errors.push(err.message));
  await page.route(url => url.pathname.startsWith('/api/'), route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const json = (value: unknown) => route.fulfill({ json: value });
    if (path === '/api/auth/me') return json({ email: 'reader@example.com', role: 'user', is_active: true });
    if (path === '/api/readyz') return json({ status: 'ok' });
    if (path.endsWith(`/library/items/deliverable/${deliverableId}`)) return json(libraryItem('deliverable'));
    if (path.endsWith(`/deliverables/${deliverableId}`)) return json({ ...deliverable(), format: 'rich', rich_payload: payload });
    if (path.endsWith('/revisions')) return json({ revisions: [deliverable()], latest_revision: 2 });
    if (path.endsWith('/definition')) return json({ deliverable_id: deliverableId, rich_payload: payload });
    if (path.endsWith('/data')) return json({
      deliverable_id: deliverableId, source_vector: {}, params: {}, options: {}, invalid_params: [], blocks: {},
      evaluated_at: new Date().toISOString(), evaluator_version: 'rich-data-1',
    });
    if (path.endsWith('/action-runs')) return json({ items: runs, can_act: true, can_inspect: true });
    const started = /\/actions\/(\w+)\/runs$/.exec(path);
    if (started && request.method() === 'POST') {
      const run = {
        run_id: 'run_postpone', deliverable_id: deliverableId, action: started[1], triggered_by: 'user:reader@example.com',
        surface: 'owner', guest_label: null, status: 'running', outcome_summary: null, error: null, task_id: null,
        submission_id: null, created_at: new Date().toISOString(), completed_at: null, conversation_id: 'conv_postpone',
        share_id: null, inputs: {}, params: {}, steps: [], owner_attention: null,
      };
      runs = [run];
      return json(run);
    }
    if (path.startsWith('/api/v1/work-items')) return json({ items: [], next_cursor: null, revision: 1 });
    return route.fulfill({ status: 404, json: { detail: 'not mocked' } });
  });

  await page.goto('/e2e/fixtures/resource-revisions/index.html?surface=chat-inline&theme=dark');
  await page.getByRole('button', { name: 'Odložit o týden' }).click();
  const dialog = page.getByRole('dialog', { name: 'Odložit o týden' });
  await dialog.getByRole('button', { name: 'Odložit o týden' }).click();

  await expect(page.getByRole('button', { name: /^Spuštěno · \d\d:\d\d · View run$/ })).toBeVisible();
  await expect(page.getByText('Vybráno: Odložit o týden')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Napsat koncept teď' })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Nepsat' })).toBeDisabled();

  runs = runs.map(run => ({ ...run, status: 'completed', completed_at: new Date().toISOString() }));
  // The server announces a settled run to every view watching the document over the realtime socket.
  await page.evaluate(lineage => {
    const target = window as unknown as { __documentViews: string[]; __wsClient: { dispatch(event: unknown): void } };
    for (const view_id of target.__documentViews) target.__wsClient.dispatch({
      type: 'document_changed', view_id, lineage_id: lineage, head_id: lineage, heads: {}, action_runs_changed: true,
    });
  }, deliverableId);
  await expect(page.getByRole('button', { name: /^Hotovo · \d\d:\d\d · View run$/ })).toBeVisible({ timeout: 15_000 });

  await page.reload();
  await expect(page.getByText('Vybráno: Odložit o týden')).toBeVisible();
  await expect(page.getByRole('button', { name: /^Hotovo · \d\d:\d\d · View run$/ })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Napsat koncept teď' })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Nepsat' })).toBeDisabled();
  if (CAPTURES) {
    await page.getByText('Vybráno: Odložit o týden').scrollIntoViewIfNeeded();
    await page.screenshot({ path: `${CAPTURES}/decision-chosen-${info.project.name}.png` });
  }
  expect(errors).toEqual([]);
});
