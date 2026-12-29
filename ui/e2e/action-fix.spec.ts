import { expect, test, type Page, type TestInfo } from '@playwright/test';

import { installLibraryRoutes, libraryCatalog } from './library-fixture';
import { TASK_ID, installTaskCockpitFixture } from './task-cockpit-fixture';

/**
 * A failure goes to the agent that can fix it. In a document, the failed button's detail offers "Ask
 * ‹agent› to fix it" (one tap, no composer) and "Discuss with ‹agent›" (the agent's conversation as a mini
 * chat); the button then says how far the request got, and the next successful run clears it all. Someone
 * other than the owner only comments. A background failure's notification offers the same two actions.
 * Run at 390 and 1440 wide.
 */

const OWNER = 'owner@cognis.test';
const OTHER = 'colleague@cognis.test';
const DOC_ID = 'dlv_stock_doc';
const CONV = 'conv-task-chat';
const LABEL = 'Record stock';
const NOW = new Date().toISOString();

const payload = {
  version: 1, type: 'report', title: 'Stock', language: 'cs',
  actions: { record: { label: LABEL, workflow: 'wf_record' } },
  blocks: [{ type: 'markdown', content: 'Zásoby' }, { type: 'action', run: 'record' }],
};
const catalogItem = { ...libraryCatalog[0], id: DOC_ID, title: 'Stock', format: 'rich', lineage_id: DOC_ID, revision: 1, owner_email: OWNER };

type FixState = 'none' | 'working' | 'replied' | 'waiting' | 'awaiting_owner';

async function install(page: Page, user = OWNER) {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installTaskCockpitFixture(page, { dashboardWorkspaceWindows: false });
  await installLibraryRoutes(page, [...libraryCatalog, catalogItem]);
  const owner = user === OWNER;
  const live = { outcome: 'idle' as 'idle' | 'failed' | 'completed', runs: 0, fix: 'none' as FixState, sent: [] as string[], taskSent: [] as string[] };
  const run = () => ({
    run_id: `run_${live.runs}`, deliverable_id: DOC_ID, action: 'record', triggered_by: `user:${user}`, surface: owner ? 'owner' : 'person',
    guest_label: null, status: live.outcome === 'idle' ? 'running' : live.outcome, outcome_summary: null, error: null, error_source: null,
    task_id: TASK_ID, submission_id: null, created_at: NOW, completed_at: live.outcome === 'idle' ? null : NOW,
    conversation_id: null, share_id: null, inputs: {}, params: {}, steps: [], owner_attention: null,
  });
  const fix = () => ({ state: live.fix, can_send: owner, conversation_id: owner ? CONV : null, turn_id: null, thread_id: live.fix === 'none' ? null : 'fbt_1' });
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { email: user, name: 'Person', role: 'user' } }));
  await page.routeWebSocket('**/api/ws', (socket) => {
    socket.send(JSON.stringify({ type: 'authenticated' }));
    socket.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') socket.send(JSON.stringify({ type: 'pong' })); });
  });
  const prefs = structuredClone((await import('../src/lib/user-preferences')).DEFAULT_USER_PREFERENCES);
  prefs.display.theme = 'dark';
  prefs.display.dashboard_workspace_windows = false;
  await page.route('**/api/v1/user-preferences', (route) => route.fulfill({ json: prefs }));
  await page.route(`**/api/v1/library/deliverables/${DOC_ID}/content`, (route) => route.fulfill({ json: {
    deliverable_id: DOC_ID, title: 'Stock', format: 'rich', status: 'delivered', lineage_id: DOC_ID, revision: 1, version: 1,
    latest_deliverable_id: DOC_ID, latest_revision: 1, revision_count: 1, is_latest: true, content: 'Stock', rich_payload: payload,
  } }));
  await page.route(`**/api/v1/deliverables/${DOC_ID}/**`, (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/definition')) return route.fulfill({ json: { deliverable_id: DOC_ID, rich_payload: payload } });
    if (path.endsWith('/data')) return route.fulfill({ json: {
      deliverable_id: DOC_ID, source_vector: {}, params: {}, options: {}, invalid_params: [], blocks: {}, evaluated_at: NOW, evaluator_version: 'rich-data-1',
    } });
    if (path.endsWith('/action-runs')) {
      return route.fulfill({ json: { items: live.runs ? [run()] : [], can_act: true, can_inspect: owner, agent_name: 'Atlas',
        work_origin: { type: 'document', id: DOC_ID } } });
    }
    if (path.endsWith('/fix')) {
      if (request.method() === 'POST') {
        live.sent.push((request.postDataJSON() as { body: string }).body);
        live.fix = owner ? 'working' : 'awaiting_owner';
      }
      return route.fulfill({ json: fix() });
    }
    if (/\/actions\/record\/runs$/.test(path) && request.method() === 'POST') {
      live.runs += 1;
      // The first press fails on the server; the next one succeeds.
      live.outcome = live.runs === 1 ? 'failed' : 'completed';
      return route.fulfill({ json: { ...run(), status: 'running' } });
    }
    return route.fallback();
  });
  await page.route('**/api/v1/work-items**', (route) => route.fulfill({ json: { items: [], next_cursor: null, revision: 1 } }));
  await page.route('**/api/v1/inbox**', (route) => route.fulfill({ json: {
    items: [{ notification_id: 'n-bg', kind: 'task.failed', title: 'Nightly import failed', body: 'Atlas could not finish it.',
      href: `/tasks/${TASK_ID}`, created_at: NOW, read_at: null }],
    unread_count: 1, next_cursor: null,
  } }));
  await page.route(`**/api/v1/tasks/${TASK_ID}/fix`, (route) => {
    if (route.request().method() === 'POST') live.taskSent.push((route.request().postDataJSON() as { body: string }).body);
    return route.fulfill({ json: { agent_id: 'agent_atlas', agent_name: 'Atlas', conversation_id: CONV, state: live.taskSent.length ? 'working' : 'none' } });
  });
  return { errors, live };
}

const shot = (page: Page, info: TestInfo, name: string) => page.screenshot({ path: info.outputPath(`${name}-${info.project.name}.png`) });
const button = (page: Page) => page.getByRole('button', { name: new RegExp(`^${LABEL}`) });

test('the owner hands a failure to the agent in one tap, follows it on the button, and a successful run clears it', async ({ page }, info) => {
  const { errors, live } = await install(page);
  await page.goto(`/d/${DOC_ID}`);

  await button(page).click();
  await expect(button(page)).toHaveAttribute('data-outcome', 'failure', { timeout: 15_000 });
  await button(page).click();
  const detail = page.getByTestId('action-detail');
  await expect(detail.getByTestId('agent-fix-send')).toHaveText('Nechat Atlas opravit');
  await expect(detail.getByTestId('agent-fix-discuss')).toHaveText('Probrat s Atlas');
  await shot(page, info, 'fix-detail');

  // One tap sends the prefilled request; no composer opens.
  await detail.getByTestId('agent-fix-send').click();
  await expect(detail.getByTestId('agent-fix-status')).toHaveText('Atlas to řeší');
  expect(live.sent).toEqual(['Tohle nefunguje, oprav to prosím.']);
  await expect(page.getByRole('textbox')).toHaveCount(0);
  await expect(detail.getByTestId('agent-fix-send')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('action-outcome')).toHaveText('Atlas to řeší');
  await shot(page, info, 'fix-working');

  // The agent answers: the button says so the next time it reads where the request stands.
  live.fix = 'replied';
  await button(page).click();
  await expect(page.getByTestId('action-detail').getByTestId('agent-fix-status')).toHaveText('Atlas odpověděl');
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('action-outcome')).toHaveText('Atlas odpověděl');

  // "Discuss" opens the same conversation as a mini chat, with the composer, without leaving the document.
  const documentUrl = page.url();
  await button(page).click();
  const opened = page.waitForRequest((request) => request.url().includes(CONV));
  await page.getByTestId('action-detail').getByTestId('agent-fix-discuss').click();
  await opened;
  const mini = page.locator('[data-variant="mini"]');
  await expect(mini).toBeVisible();
  await expect(page.getByTestId('mini-chat-context')).toContainText('Tohle nefunguje, oprav to prosím.');
  await expect(mini.getByRole('textbox')).toBeVisible();
  expect(page.url()).toBe(documentUrl);
  await shot(page, info, 'fix-discuss');
  await page.getByRole('dialog', { name: 'Oprava akce' }).getByRole('button', { name: 'Close conversation' }).click();
  await expect(mini).toHaveCount(0);

  // The next successful run clears the failure and its request line.
  await button(page).click();
  await page.getByTestId('action-detail').getByRole('button', { name: 'Zkusit znovu' }).click();
  await expect.poll(() => live.outcome).toBe('completed');
  await expect(page.getByTestId('action-outcome')).toHaveCount(0, { timeout: 15_000 });
  expect(errors).toEqual([]);
});

test('someone other than the owner only comments and sees it waits for the owner', async ({ page }, info) => {
  const { errors, live } = await install(page, OTHER);
  await page.goto(`/d/${DOC_ID}`);
  await button(page).click();
  await expect(button(page)).toHaveAttribute('data-outcome', 'failure', { timeout: 15_000 });
  await button(page).click();
  const detail = page.getByTestId('action-detail');
  await expect(detail.getByTestId('agent-fix-send')).toHaveCount(0);
  await expect(detail.getByTestId('agent-fix-discuss')).toHaveCount(0);
  await detail.getByTestId('agent-fix-comment').click();
  await expect(detail.getByTestId('agent-fix-status')).toHaveText('Čeká na posouzení vlastníkem');
  expect(live.sent).toHaveLength(1);
  await shot(page, info, 'fix-non-owner');
  expect(errors).toEqual([]);
});

test('a background failure notification offers the same two actions', async ({ page }, info) => {
  const { errors, live } = await install(page);
  await page.goto('/');
  const row = page.getByTestId('dashboard-notification-n-bg');
  const actions = row.getByTestId(`task-fix-${TASK_ID}`);
  await expect(actions.getByTestId('agent-fix-send')).toHaveText('Ask Atlas to fix it', { timeout: 15_000 });
  await expect(actions.getByTestId('agent-fix-discuss')).toHaveText('Discuss with Atlas');
  await shot(page, info, 'background-actions');

  await actions.getByTestId('agent-fix-send').click();
  await expect(actions.getByTestId('agent-fix-status')).toHaveText('Atlas is on it');
  expect(live.taskSent).toEqual(["This doesn't work, please fix it."]);

  const opened = page.waitForRequest((request) => request.url().includes(CONV));
  await actions.getByTestId('agent-fix-discuss').click();
  await opened;
  await expect(page.locator('[data-variant="mini"]')).toBeVisible();
  await shot(page, info, 'background-discuss');
  expect(errors).toEqual([]);
});
