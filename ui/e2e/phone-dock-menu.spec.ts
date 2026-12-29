import { expect, test, type Locator, type Page } from '@playwright/test';

import { setup } from './ios-fixture';
import { newWorkspaceWindow, serializeWorkspaceWindows } from '../src/lib/dashboard/workspace';
import { DEFAULT_USER_PREFERENCES } from '../src/lib/user-preferences';

/**
 * The bar's home icon and tap-again, a tap that shows no label, the saved window sizes a phone leaves alone, a notification tap that opens in the page's own context without a reload, and the
 * long-press menu of a bar item offers the one action that applies: an open item is closed, a pinned chat is unpinned.
 * Nothing is deleted by either.
 */
test.use({ serviceWorkers: 'block' });

const bar = (page: Page) => page.getByTestId('phone-dock-bar');
const menu = (page: Page) => page.getByTestId('workspace-dock-menu');
const slotKeys = (page: Page) => bar(page).locator('[data-workspace-switcher-key]')
  .evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-workspace-switcher-key')));
const menuLabels = (page: Page) => menu(page).getByRole('menuitem').allInnerTexts();

/** A finger held on a slot, as iOS holds it for a menu. */
async function hold(page: Page, slot: Locator): Promise<void> {
  await slot.dispatchEvent('pointerdown', { pointerType: 'touch', pointerId: 5, isPrimary: true, button: 0 });
  await expect(menu(page)).toBeVisible();
  await slot.dispatchEvent('pointerup', { pointerType: 'touch', pointerId: 5, isPrimary: true, button: 0 });
}

async function openFromDashboard(page: Page): Promise<void> {
  await setup(page);
  const rect = { x: 0, y: 0, width: 600, height: 600 };
  const task = serializeWorkspaceWindows([
    { ...newWorkspaceWindow({ kind: 'task', entityId: 'task-stage39-cockpit', title: 'Cockpit task', canonicalHref: '/tasks/task-stage39-cockpit' }, rect, 1, 1), minimized: true },
  ]);
  const chat = { ...newWorkspaceWindow({ kind: 'conversation', entityId: 'conv-task-chat-b', title: 'Release notes', canonicalHref: '/chat/conv-task-chat-b' }, rect, 2, 2), minimized: true };
  await page.evaluate(([windows, retained]) => {
    localStorage.setItem('cognis.dashboard.workspace.v1:owner%40cognis.test', windows);
    localStorage.setItem('cognis.conversation-workspace.v2:owner%40cognis.test', retained);
  }, [task, JSON.stringify({ version: 2, entries: [{ window: chat, layouts: {}, projectId: null }], migrated: [] })]);
  await page.goto('/');
  await page.getByTestId('dashboard-conversation-row-conv-task-chat').click();
  await expect(page).toHaveURL(/\/chat\/conv-task-chat$/);
  await page.reload();
  await expect.poll(() => slotKeys(page)).toEqual(['conversation:conv-task-chat', 'conversation:conv-task-chat-b', 'task:task-stage39-cockpit']);
}

test('Close takes an open item off the bar and it stays off after a reload; the current one also goes back to the dashboard', async ({ page }) => {
  await openFromDashboard(page);

  await hold(page, bar(page).getByTestId('workspace-dock-restore-task:task-stage39-cockpit'));
  expect(await menuLabels(page)).toEqual(['Open', 'Close']);
  await menu(page).getByRole('menuitem', { name: 'Close' }).click();
  await expect.poll(() => slotKeys(page)).toEqual(['conversation:conv-task-chat', 'conversation:conv-task-chat-b']);
  await expect(page).toHaveURL(/\/chat\/conv-task-chat$/);
  await page.reload();
  await expect(bar(page)).toBeVisible();
  await expect.poll(() => slotKeys(page)).toEqual(['conversation:conv-task-chat', 'conversation:conv-task-chat-b']);

  // The page on screen: closing it leaves it, or it would join the bar again at once.
  await hold(page, bar(page).getByTestId('workspace-dock-restore-conversation:conv-task-chat'));
  await menu(page).getByRole('menuitem', { name: 'Close' }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(bar(page)).toBeVisible();
  await page.getByTestId('dashboard-conversation-row-conv-task-chat').click();
  await expect(page).toHaveURL(/\/chat\/conv-task-chat$/);
  await expect(bar(page).getByTestId('workspace-dock-restore-conversation:conv-task-chat-b')).toBeVisible();
});

test('Unpin takes a pinned chat out of the pinned group and removes the pin on the server', async ({ page }) => {
  const pins: unknown[] = [];
  let stored = ['conversation:conv-task-chat'];
  const answer = () => ({ ...structuredClone(DEFAULT_USER_PREFERENCES), display: { ...DEFAULT_USER_PREFERENCES.display, dashboard_workspace_windows: false, dock_pins: stored } });
  await setup(page);
  await page.route('**/api/v1/user-preferences', (route) => route.fulfill({ json: answer() }));
  await page.waitForLoadState('networkidle');
  await page.route('**/api/v1/user-preferences/dock-pins', async (route) => {
    const body = route.request().postDataJSON() as { action: string; item: string };
    pins.push(body);
    if (body.action === 'unpin') stored = stored.filter((item) => item !== body.item);
    await route.fulfill({ json: answer() });
  });
  await page.goto('/');
  const pinned = bar(page).getByTestId('workspace-dock-chat-conv-task-chat');
  await expect(pinned).toBeVisible();

  await hold(page, pinned);
  expect(await menuLabels(page)).toEqual(['Open', 'Unpin']);
  await menu(page).getByRole('menuitem', { name: 'Unpin' }).click();
  await expect(pinned).toHaveCount(0);
  await expect.poll(() => pins).toEqual([{ action: 'unpin', item: 'conversation:conv-task-chat' }]);
});

const current = (page: Page) => bar(page).locator('[data-current="true"]');
const notify = (page: Page, url: string) => page.evaluate((target) => {
  navigator.serviceWorker.dispatchEvent(new MessageEvent('message', { data: { type: 'OPEN_NOTIFICATION_TARGET', url: target } }));
}, url);

test('away from the dashboard a home icon beside the chevrons goes back, and is gone there; the item on screen, tapped again, goes back too', async ({ page }) => {
  await openFromDashboard(page);
  const home = bar(page).getByTestId('phone-dock-dashboard');
  await expect(home).toHaveAccessibleName('Dashboard');
  await expect(home.locator('svg')).toHaveCount(1);
  await expect(home).toHaveText('');
  // In the fixed controls at the right edge, left of the chevrons, with a 44 px target; the open items start at the left edge.
  const box = (await home.boundingBox())!;
  const all = (await bar(page).getByTestId('phone-dock-all').boundingBox())!;
  expect(box.x + box.width).toBeLessThanOrEqual(all.x + 1);
  expect(all.x - (box.x + box.width)).toBeLessThan(12);
  expect(box.width).toBeGreaterThanOrEqual(44);
  expect(box.height).toBeGreaterThanOrEqual(44);
  expect((await bar(page).locator('[data-workspace-switcher-key]').first().boundingBox())!.x).toBeLessThan(16);
  await home.click();
  await expect(page).toHaveURL(/\/$/);
  await expect(bar(page)).toBeVisible();
  await expect(home).toHaveCount(0);

  // From a task page opened by the bar, the item on screen goes back as well.
  await page.getByTestId('dashboard-conversation-row-conv-task-chat').click();
  await expect(page).toHaveURL(/\/chat\/conv-task-chat$/);
  await bar(page).getByTestId('workspace-dock-restore-task:task-stage39-cockpit').click();
  await expect(page).toHaveURL(/\/tasks\/task-stage39-cockpit/);
  await expect(current(page)).toHaveCount(1);
  await bar(page).getByTestId('workspace-dock-restore-task:task-stage39-cockpit').click();
  await expect(page).toHaveURL(/\/$/);
  await expect(bar(page)).toBeVisible();
});

test('a tap on a bar tile opens it without a label or tooltip', async ({ page }) => {
  await openFromDashboard(page);
  await page.evaluate(() => {
    const seen = window as unknown as { labelSeen: boolean };
    seen.labelSeen = false;
    new MutationObserver(() => {
      if (document.querySelector('[data-testid="workspace-dock-label"], [data-testid="workspace-dock-preview"], [role="tooltip"]')) seen.labelSeen = true;
    }).observe(document.body, { childList: true, subtree: true });
  });
  await bar(page).getByTestId('workspace-dock-restore-task:task-stage39-cockpit').tap();
  await expect(page).toHaveURL(/\/tasks\/task-stage39-cockpit$/);
  await bar(page).getByTestId('workspace-dock-restore-conversation:conv-task-chat-b').tap();
  await expect(page).toHaveURL(/\/chat\/conv-task-chat-b$/);
  await page.waitForTimeout(1_200);
  expect(await page.evaluate(() => (window as unknown as { labelSeen: boolean }).labelSeen)).toBe(false);
});

test('using the phone keeps the window sizes saved for a larger screen', async ({ page }) => {
  await setup(page);
  const KEY = 'cognis.dashboard.workspace.v1:owner%40cognis.test';
  const big = { x: 280, y: 40, width: 1200, height: 800 };
  const saved = serializeWorkspaceWindows([
    { ...newWorkspaceWindow({ kind: 'task', entityId: 'task-stage39-cockpit', title: 'Cockpit task', canonicalHref: '/tasks/task-stage39-cockpit' }, big, 1, 1), sizing: 'user', minimized: false },
  ]);
  await page.evaluate(([key, value]) => localStorage.setItem(key, value), [KEY, saved] as const);
  await page.goto('/');
  await page.getByTestId('dashboard-conversation-row-conv-task-chat').click();
  await expect(page).toHaveURL(/\/chat\/conv-task-chat$/);
  await bar(page).getByTestId('workspace-dock-restore-task:task-stage39-cockpit').click();
  await expect(page).toHaveURL(/\/tasks\/task-stage39-cockpit$/);
  await page.reload();
  await expect(bar(page)).toBeVisible();
  await bar(page).getByTestId('phone-dock-dashboard').click();
  await expect(page).toHaveURL(/\/$/);
  // The phone saved the open set as it went and left the task's size as the larger screen saved it.
  const windows = await page.evaluate((key) => JSON.parse(localStorage.getItem(key)!).windows as Array<{ key: string }>, KEY);
  expect(windows.find((window) => window.key === 'task:task-stage39-cockpit')).toMatchObject({ rect: big, sizing: 'user', maximized: false, snap: null });
});

test('a notification tap opens in the dashboard context when the person is there, in the Chat app otherwise, never with a reload', async ({ page }) => {
  await openFromDashboard(page);
  await page.evaluate(() => { (window as unknown as { alive: boolean }).alive = true; });
  await notify(page, '/chat/conv-task-chat-b');
  await expect(page).toHaveURL(/\/chat\/conv-task-chat-b$/);
  await expect(bar(page)).toBeVisible();
  await expect(current(page)).toHaveCount(1);

  // The Chat app's list, reached the way a link in the app is followed (the router, no reload).
  await page.evaluate(() => {
    const link = Object.assign(document.createElement('a'), { href: '/chat', id: 'to-chat-app', textContent: 'chat' });
    link.style.cssText = 'position:fixed;top:60px;left:10px;z-index:99';
    document.body.append(link);
  });
  await page.locator('#to-chat-app').click();
  await expect(page).toHaveURL(/\/chat$/);
  await notify(page, '/chat/conv-task-chat');
  await expect(page).toHaveURL(/\/chat\/conv-task-chat$/);
  await expect(page.getByTestId('chat-v2-composer').first()).toBeVisible();
  await expect(bar(page)).toHaveCount(0);
  expect(await page.evaluate(() => (window as unknown as { alive?: boolean }).alive), 'the document was not reloaded').toBe(true);
});

test('the bar stays empty until the agents and apps it draws are loaded, then shows avatars and icons', async ({ page }) => {
  await openFromDashboard(page);
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  await page.route('**/api/v1/agents?**', async (route) => { await gate; await route.fallback(); });
  await page.reload();
  await expect(bar(page)).toBeVisible();
  await expect(bar(page).getByTestId('phone-dock-dashboard')).toBeVisible();
  await expect(bar(page).locator('[data-workspace-switcher-key]')).toHaveCount(0);
  await expect(bar(page).getByText('Nothing open')).toHaveCount(0);
  release();
  await expect.poll(() => slotKeys(page)).toEqual(['conversation:conv-task-chat', 'conversation:conv-task-chat-b', 'task:task-stage39-cockpit']);
});

test('a request in Needs you opens as the page of the task it belongs to, with the dock bar, not as a modal', async ({ page }) => {
  const task = {
    task_id: 'task-attention', title: 'Attention task', status: 'paused', priority: 1, agent_id: 'agent-alpha', workflow_id: null,
    project_id: null, source_type: 'manual', source_ref: null, created_at: '2026-08-24T08:00:00Z', started_at: '2026-08-24T08:00:00Z',
    completed_at: null, updated_at: '2026-08-24T08:00:00Z', result_summary: null, attention_type: 'escalation', progress_summary: null,
    attention_actions: [{
      action_id: 'approval-action', kind: 'escalation', title: 'Tool approval required', status: 'pending', availability: 'actionable',
      source: { notification_id: 'approval-action', conversation_id: 'conversation-attention', managed_origin_conversation_id: null,
        task_id: 'task-attention', step_name: 'review', step_run_id: 'run-attention', session_id: 'session-attention' },
      can_resolve: true, has_action_form: true, expires_at: null, revision: 1, convergence_id: 'approval-action:1',
    }],
  };
  const routes = async () => {
  await page.route('**/api/v1/work-items**', (route) => route.fulfill({ json: { items: [{
    id: 'task:task-attention', kind: 'task', title: task.title, agent_id: 'agent-alpha', project_id: null,
    origin: { type: 'chat', id: 'conversation-origin', anchor: null }, external: null, state: 'waiting_for_you',
    waiting: { kind: 'credential', prompt: null, options: [], since: task.updated_at }, step: null, last_result: null, failure: null,
    open_url: '/tasks/task-attention', started_at: task.started_at, updated_at: task.updated_at, actions: ['open'],
  }], next_cursor: null, revision: 1 } }));
  await page.route('**/api/v1/tasks/board**', (route) => route.fulfill({ json: { columns: {
    running: { items: [], groups: [], cursor: null, has_more: false, total_count: 0 },
    paused: { items: [task], groups: [], cursor: null, has_more: false, total_count: 1 },
    ready: { items: [], groups: [], cursor: null, has_more: false, total_count: 0 },
    done: { items: [], groups: [], cursor: null, has_more: false, total_count: 0 },
  } } }));
  };
  await setup(page, routes);
  await page.getByTestId('dashboard-attention-approval-action').click();
  await expect(page).toHaveURL(/\/tasks\/task-attention$/);
  await expect(page.getByTestId('attention-dialog-close')).toHaveCount(0);
  await expect(bar(page)).toBeVisible();
  await bar(page).getByTestId('phone-dock-dashboard').click();
  await expect(page).toHaveURL(/\/$/);
});
