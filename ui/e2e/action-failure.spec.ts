import { expect, test, type Page, type TestInfo } from '@playwright/test';

import { installLibraryRoutes, libraryCatalog } from './library-fixture';
import { TASK_ID, installTaskCockpitFixture } from './task-cockpit-fixture';

/**
 * A button of a Rich document that does not do its job, as the person sees it. The button itself shows a
 * quiet state; tapping it opens one detail (a sheet on a phone, a dialog on a wide screen). A refusal (the
 * document's own check said "not now") shows the author's words there and nothing else, in Needs you or
 * the bell. A failure lists once in Needs you; the row opens the same detail, whose Try again and
 * Technical details are the only way to a retry or the run's log. Run at 390 and 1440 wide.
 */

const OWNER = 'owner@cognis.test';
const DOC_ID = 'dlv_decisions_doc';
const REASON = 'The decision is already closed.';
const LABEL = 'Let it lapse';
const NOW = new Date().toISOString();

const payload = {
  version: 1, type: 'report', title: 'Weekly decisions',
  actions: { lapse: { label: LABEL, group: 'decision', workflow: 'wf_lapse' }, keep: { label: 'Keep it', group: 'decision', workflow: 'wf_keep' } },
  blocks: [{ type: 'markdown', content: 'What should happen with the subscription?' }, { type: 'action', run: 'lapse' }, { type: 'action', run: 'keep' }],
};
const catalogItem = { ...libraryCatalog[0], id: DOC_ID, title: 'Weekly decisions', format: 'rich', lineage_id: DOC_ID, revision: 1, owner_email: OWNER };

type Kind = 'refusal' | 'failure';
type Outcome = 'idle' | 'unsuccessful' | 'completed';

async function install(page: Page, kind: Kind) {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installTaskCockpitFixture(page, { dashboardWorkspaceWindows: false });
  await installLibraryRoutes(page, [...libraryCatalog, catalogItem]);
  const live = { outcome: 'idle' as Outcome, posted: [] as string[], retried: 0 };
  const unsuccessful = () => live.outcome === 'unsuccessful';
  const run = () => ({
    run_id: 'run_lapse', deliverable_id: DOC_ID, action: 'lapse', triggered_by: `user:${OWNER}`, surface: 'owner', guest_label: null,
    status: live.outcome === 'completed' ? 'completed' : unsuccessful() ? 'failed' : 'running',
    outcome_summary: null, error: unsuccessful() && kind === 'refusal' ? REASON : null,
    error_source: unsuccessful() && kind === 'refusal' ? 'document' : null,
    task_id: TASK_ID, submission_id: null, created_at: NOW, completed_at: live.outcome === 'idle' ? null : NOW,
    conversation_id: null, share_id: null, inputs: {}, params: {}, steps: [], owner_attention: null,
  });
  const failedWork = {
    id: `task:${TASK_ID}`, kind: 'task', title: LABEL, agent_id: null, project_id: null,
    origin: { type: 'document', id: DOC_ID, label: 'Weekly decisions', anchor: 'action:lapse' }, external: null, state: 'failed',
    waiting: null, step: null, last_result: null, failure: { reason: 'Tool failed.', at: NOW }, open_url: `/tasks/${TASK_ID}`,
    started_at: NOW, updated_at: NOW, actions: ['open', 'retry'],
  };
  const preferences = (await import('../src/lib/user-preferences')).DEFAULT_USER_PREFERENCES;
  const prefs = structuredClone(preferences);
  prefs.display.theme = 'dark';
  prefs.display.dashboard_workspace_windows = false;
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { email: OWNER, name: 'Owner', role: 'user' } }));
  await page.routeWebSocket('**/api/ws', (socket) => {
    socket.send(JSON.stringify({ type: 'authenticated' }));
    socket.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') socket.send(JSON.stringify({ type: 'pong' })); });
  });
  await page.route('**/api/v1/user-preferences', (route) => route.fulfill({ json: prefs }));
  await page.route('**/api/v1/user-preferences/dismissed-notices', (route) => {
    const body = route.request().postDataJSON() as { action: string; key: string; level: string; until: string | null };
    if (body.action === 'restore') delete prefs.display.dismissed_notices[body.key];
    else prefs.display.dismissed_notices[body.key] = { level: body.level as 'info', until: body.until };
    return route.fulfill({ json: prefs });
  });
  await page.route(`**/api/v1/library/deliverables/${DOC_ID}/content`, (route) => route.fulfill({ json: {
    deliverable_id: DOC_ID, title: 'Weekly decisions', format: 'rich', status: 'delivered', lineage_id: DOC_ID, revision: 1, version: 1,
    latest_deliverable_id: DOC_ID, latest_revision: 1, revision_count: 1, is_latest: true, content: 'Weekly decisions', rich_payload: payload,
  } }));
  await page.route(`**/api/v1/deliverables/${DOC_ID}/**`, (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/definition')) return route.fulfill({ json: { deliverable_id: DOC_ID, rich_payload: payload } });
    if (path.endsWith('/data')) return route.fulfill({ json: {
      deliverable_id: DOC_ID, source_vector: {}, params: {}, options: {}, invalid_params: [], blocks: {},
      evaluated_at: NOW, evaluator_version: 'rich-data-1',
    } });
    if (path.endsWith('/action-runs')) {
      return route.fulfill({ json: { items: live.outcome === 'idle' && !live.posted.length ? [] : [run()], can_act: true, can_inspect: true,
        work_origin: { type: 'document', id: DOC_ID } } });
    }
    const started = /\/actions\/(\w+)\/runs$/.exec(path);
    if (started && request.method() === 'POST') {
      live.posted.push(started[1]);
      // The first press is refused or fails on the server; the next one succeeds.
      live.outcome = live.posted.length === 1 ? 'unsuccessful' : 'completed';
      return route.fulfill({ json: { ...run(), status: 'running', error: null, error_source: null } });
    }
    return route.fallback();
  });
  // A refusal creates no work item and no notification; a failure creates both.
  await page.route('**/api/v1/work-items**', (route) => {
    if (route.request().method() === 'POST') {
      live.retried += 1; live.outcome = 'completed';
      return route.fulfill({ json: { ...failedWork, state: 'queued', failure: null, actions: ['open', 'cancel'] } });
    }
    const listed = unsuccessful() && kind === 'failure';
    return route.fulfill({ json: { items: listed ? [failedWork] : [], next_cursor: null, revision: listed ? 2 : 3 } });
  });
  await page.route('**/api/v1/inbox**', (route) => {
    const listed = unsuccessful() && kind === 'failure';
    return route.fulfill({ json: {
      items: listed ? [{ notification_id: 'n-failed', kind: 'task.failed', title: `${LABEL} didn't go through`, body: 'Weekly decisions',
        href: `/d/${DOC_ID}?action=lapse`, created_at: NOW, read_at: null }] : [],
      unread_count: listed ? 1 : 0, next_cursor: null,
    } });
  });
  return { errors, live };
}

const shot = (page: Page, info: TestInfo, name: string) => page.screenshot({ path: info.outputPath(`${name}-${info.project.name}.png`) });

const lapse = (page: Page) => page.getByRole('button', { name: /^Let it lapse/ });

test('a refusal is a quiet state of the button and nothing in Needs you or the bell', async ({ page }, info) => {
  const { errors } = await install(page, 'refusal');
  await page.goto(`/d/${DOC_ID}`);

  await lapse(page).click();
  await expect(lapse(page)).toHaveAttribute('data-outcome', 'refusal', { timeout: 15_000 });
  await expect(page.getByTestId('action-outcome')).toHaveText('Not now');
  // Nothing else sits next to the button.
  await expect(page.getByTestId('action-failure')).toHaveCount(0);
  await expect(page.getByText(REASON)).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Keep it', exact: true })).toBeEnabled();
  await shot(page, info, 'refusal-button');

  await lapse(page).click();
  const detail = page.getByTestId('action-detail');
  await expect(detail).toHaveAttribute('data-kind', 'refusal');
  await expect(detail.getByTestId('action-detail-message')).toHaveText(REASON);
  await expect(detail.getByRole('button', { name: 'Technical details' })).toHaveCount(0);
  await shot(page, info, 'refusal-detail');

  await page.goto('/');
  await expect(page.getByTestId('dashboard-needs-you')).toHaveCount(0);
  await expect(page.getByTestId('dashboard-issues-list')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('a failure is a state of the button with one detail, lists once in Needs you, opens the same detail and clears on a successful retry', async ({ page }, info) => {
  const { errors, live } = await install(page, 'failure');
  await page.goto(`/d/${DOC_ID}`);
  const documentUrl = page.url();

  await lapse(page).click();
  await expect(lapse(page)).toHaveAttribute('data-outcome', 'failure', { timeout: 15_000 });
  await expect(page.getByTestId('action-outcome')).toContainText("Didn't go through");
  await expect(page.getByTestId('action-failure')).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Try again|Technical details/ })).toHaveCount(0);
  await shot(page, info, 'failure-button');

  // The detail: a sentence, Try again, and the log only as Technical details, in place.
  await lapse(page).click();
  const detail = page.getByTestId('action-detail');
  await expect(detail).toContainText('Something went wrong while running this.');
  await expect(detail).not.toContainText(/\btask\b/i);
  await expect(detail.getByRole('button', { name: 'Try again' })).toBeVisible();
  await shot(page, info, 'failure-detail');
  await detail.getByRole('button', { name: 'Technical details' }).click();
  const panel = page.getByTestId('session-logs-panel');
  await expect(panel).toBeVisible();
  expect(page.url()).toBe(documentUrl);
  await panel.getByRole('button', { name: 'Close' }).click();
  await expect(panel).toBeHidden();

  // Needs you: one row, in document terms; the notification about the same failure is not a second row.
  await page.goto('/');
  const entry = page.getByTestId(`dashboard-needs-you-work:task:${TASK_ID}`);
  await expect(entry).toContainText(`${LABEL} didn't go through`, { timeout: 15_000 });
  await expect(entry).toContainText('Weekly decisions');
  await expect(entry).not.toContainText(/\btask\b|Goal|snooze|remind/i);
  await expect(page.getByTestId('dashboard-issues-list').getByRole('listitem')).toHaveCount(1);
  await shot(page, info, 'needs-you');

  // The row opens the document at the button, where the detail is open already.
  await entry.getByRole('button', { name: `${LABEL} didn't go through`, exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/d/${DOC_ID}\\?action=lapse`));
  const rowDetail = page.getByTestId('action-detail');
  await expect(rowDetail).toContainText('Something went wrong while running this.', { timeout: 15_000 });
  await expect(page.locator('[data-action-name="lapse"]')).toBeInViewport();
  await expect(rowDetail.getByRole('button', { name: 'Try again' })).toBeVisible();
  await shot(page, info, 'opened-from-needs-you');
  await page.goBack();
  await expect(entry).toBeVisible();

  // Dismiss lives in the row's menu (also its left swipe): Undo brings the row back, and dismissed again
  // it stays gone after a reload and after Back from the document.
  const dismiss = async () => {
    await entry.getByTestId('swipe-row').click({ button: 'right', position: { x: 12, y: 12 } });
    await page.getByTestId('row-menu-dismiss').click();
  };
  await dismiss();
  await expect(entry).toBeHidden();
  await page.getByRole('button', { name: 'Undo' }).click();
  await expect(entry).toBeVisible();
  await dismiss();
  await expect(entry).toBeHidden();
  await page.reload();
  await expect(page.getByTestId('dashboard-needs-you')).toHaveCount(0);
  await page.goto(`/d/${DOC_ID}`);
  await page.goBack();
  await expect(page.getByTestId('dashboard-needs-you')).toHaveCount(0);

  // The link the row and the notification use lands on the button with its detail open.
  await page.goto(`/d/${DOC_ID}?action=lapse`);
  await expect(page.getByTestId('action-detail')).toBeVisible({ timeout: 15_000 });
  await expect(page.locator('[data-action-name="lapse"]')).toBeInViewport();

  // A successful retry from the detail clears the state at the button.
  await page.getByTestId('action-detail').getByRole('button', { name: 'Try again' }).click();
  await expect.poll(() => live.outcome).toBe('completed');
  await expect(page.getByTestId('action-outcome')).toHaveCount(0, { timeout: 15_000 });
  expect(errors).toEqual([]);
});
