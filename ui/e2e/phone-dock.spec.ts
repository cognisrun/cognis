import { expect, test, type Page } from '@playwright/test';

import { centre, drag, setup } from './ios-fixture';
import { newWorkspaceWindow, serializeWorkspaceWindows } from '../src/lib/dashboard/workspace';

/**
 * The phone's dock bar replaces the tab bar on every page: a full-width bar of the open items (labelled slots, never
 * stacks), hidden while the keyboard is open, with the five old destinations one tap away in the menu. Its drawer follows
 * the finger. The fingers are synthesised TouchEvents, the sequence iOS delivers.
 */
test.use({ serviceWorkers: 'block' });

const bar = (page: import('@playwright/test').Page) => page.getByTestId('phone-dock-bar');

test('the dock bar is the dashboard\'s, not the Chat app\'s or the other areas\', and the menu reaches the five areas', async ({ page }) => {
  await setup(page);
  await expect(bar(page)).toBeVisible();
  await expect(page.getByRole('navigation', { name: 'Primary' })).toHaveCount(0);
  const slots = bar(page).locator('.dock-it');
  expect(await slots.count()).toBeLessThanOrEqual(6);
  // Every slot carries a label under its icon, and the bar holds open items only: no stack, no launcher tile.
  for (const slot of await slots.all()) await expect(slot.locator('.dock-cap')).not.toBeEmpty();
  await expect(bar(page).locator('[data-dock-kind="more"], [data-dock-kind="app"]')).toHaveCount(0);
  // With nothing open it says where to find agents and apps instead of staying blank.
  await expect(bar(page).getByText('Nothing open. Swipe up for agents and apps.')).toBeVisible();
  // The chevrons are not a slot: a small 44 px control pinned to the right edge.
  const all = bar(page).getByTestId('phone-dock-all');
  await expect(all).toHaveAccessibleName('Show all');
  const [allBox, barBox] = [(await all.boundingBox())!, (await bar(page).boundingBox())!];
  expect(allBox.width).toBeGreaterThanOrEqual(44);
  expect(allBox.x + allBox.width).toBeGreaterThan(barBox.x + barBox.width - 16);

  await page.getByRole('button', { name: 'Open navigation' }).click();
  const menu = page.getByRole('dialog', { name: 'Navigation menu' });
  for (const href of ['/chat', '/apps', '/tasks', '/projects', '/']) {
    await expect(menu.locator(`a[href="${href}"]`)).toBeVisible();
  }
  await menu.locator('a[href="/apps"]').click();
  await expect(page).toHaveURL(/\/apps/);
  // The areas reached from the menu have no dock and no tab bar either.
  await expect(bar(page)).toHaveCount(0);
  await expect(page.getByRole('navigation', { name: 'Primary' })).toHaveCount(0);

  // The Chat app: a conversation opened from its list has no dock.
  await page.getByRole('button', { name: 'Open navigation' }).click();
  await page.getByRole('dialog', { name: 'Navigation menu' }).locator('a[href="/chat"]').click();
  await expect(page).toHaveURL(/\/chat$/);
  // The list's rows are links the router follows; following one is how a conversation opens from the Chat app.
  await page.evaluate(() => {
    const link = Object.assign(document.createElement('a'), { href: '/chat/conv-task-chat', id: 'to-chat', textContent: 'chat' });
    link.style.cssText = 'position:fixed;top:60px;left:10px;z-index:1';
    document.body.append(link);
  });
  await page.locator('#to-chat').click();
  await expect(page).toHaveURL(/\/chat\/conv-task-chat$/);
  await expect(page.getByTestId('chat-v2-composer').first()).toBeVisible();
  await expect(bar(page)).toHaveCount(0);
});

test('a chat loaded directly, outside the dashboard\'s context, has no dock', async ({ page }) => {
  await setup(page);
  await page.goto('/chat/conv-task-chat');
  // The chat's page is up (its composer, or the timeline in an engine that lays it out later); there is no bar at any point.
  await expect(page.locator('[data-testid="chat-v2-composer"], pre').first()).toBeVisible();
  await expect(bar(page)).toHaveCount(0);
  await page.waitForTimeout(1_000);
  await expect(bar(page)).toHaveCount(0);
});

test('the bar sits under the composer on a chat opened from the dashboard and hides with the keyboard', async ({ page }) => {
  await setup(page);
  await page.getByTestId('dashboard-conversation-row-conv-task-chat').click();
  await expect(page).toHaveURL(/\/chat\/conv-task-chat/);
  await expect(bar(page)).toBeVisible();
  const composer = page.getByTestId('chat-v2-composer').first();
  await expect(composer).toBeVisible();
  const above = (await composer.boundingBox())!;
  const dock = (await bar(page).boundingBox())!;
  expect(above.y + above.height).toBeLessThanOrEqual(dock.y + 1);
  expect(dock.y + dock.height).toBeGreaterThanOrEqual(page.viewportSize()!.height - 1);

  if (process.env.DOCK_SHOTS) await page.screenshot({ path: `${process.env.DOCK_SHOTS}/phone-dock-chat-390-${test.info().project.name}.png` });

  // The keyboard takes the bottom of the screen: the bar steps aside.
  await composer.locator('textarea').first().focus();
  await page.evaluate(() => {
    Object.defineProperty(window.visualViewport!, 'height', { configurable: true, value: 430 });
    window.visualViewport!.dispatchEvent(new Event('resize'));
  });
  await expect(bar(page)).toHaveCount(0);
  await centre(composer);
});

const PANEL = { selector: '[data-testid="phone-dock-drawer-panel"]', axis: 'y' } as const;
const panel = (page: Page) => page.getByTestId('phone-dock-drawer-panel');
const panelY = (page: Page) => panel(page).evaluate((node) => new DOMMatrix(getComputedStyle(node).transform).m42);
const monotone = (values: number[], direction: 1 | -1) => values.every((value, index) => index === 0 || (value - values[index - 1]) * direction >= -0.5);

test('the drawer follows the finger up from the bar and snaps open or closed', async ({ page }) => {
  await setup(page);
  const from = await centre(bar(page));
  const height = Math.min(page.viewportSize()!.height * 0.6, 420);

  // A short, slow pull: the drawer comes up with the finger and drops back.
  const short = await drag(page, { from, dx: 0, dy: -90, steps: 6, stepMs: 40, holdMs: 120, follow: PANEL });
  expect(short.prevented, 'the page does not scroll along').toBe(true);
  expect(monotone(short.trace, -1)).toBe(true);
  expect(short.trace.length).toBeGreaterThanOrEqual(3);
  expect(short.trace.at(-1)!, 'it followed the finger part of the way').toBeLessThan(height - 40);
  expect(short.trace.at(-1)!).toBeGreaterThan(height / 2);
  await expect(panel(page)).toHaveCount(0);

  // A long pull opens it.
  await drag(page, { from, dx: 0, dy: -320, steps: 8, stepMs: 40, holdMs: 120, follow: PANEL });
  await expect.poll(() => panelY(page)).toBe(0);

  // A short pull down by the grabber springs back; a long one closes it, with the finger.
  const grabber = await centre(page.locator('[data-testid="phone-dock-drawer-panel"] [data-sheet-drag-surface]'));
  await drag(page, { from: grabber, dx: 0, dy: 40, steps: 4, stepMs: 40, holdMs: 120 });
  await expect.poll(() => panelY(page)).toBe(0);
  const down = await drag(page, { from: grabber, dx: 0, dy: 300, steps: 6, stepMs: 40, holdMs: 120, follow: PANEL });
  expect(monotone(down.trace, 1)).toBe(true);
  expect(down.trace.at(-1)!).toBeGreaterThan(100);
  await expect(panel(page)).toHaveCount(0);

  // A tap on the dimmed page closes it too.
  await bar(page).getByTestId('phone-dock-all').click();
  await expect.poll(() => panelY(page)).toBe(0);
  await page.mouse.click(195, 30);
  await expect(panel(page)).toHaveCount(0);
});

test('the chevrons turn down while the drawer is open and close it', async ({ page }) => {
  await setup(page);
  const all = bar(page).getByTestId('phone-dock-all');
  const turn = () => all.locator('svg').evaluate((node) => new DOMMatrix(getComputedStyle(node).transform).a);
  await expect(all).toHaveAccessibleName('Show all');
  await all.click();
  await expect(panel(page)).toBeVisible();
  await expect(all).toHaveAccessibleName('Hide all');
  await expect.poll(turn).toBeLessThan(-0.9);
  await all.click();
  await expect(panel(page)).toHaveCount(0);
  await expect(all).toHaveAccessibleName('Show all');
  await expect.poll(turn).toBeGreaterThan(0.9);
});

// The open set is the workspace saved in this browser. A page that is not the dashboard reads it on a cold load, and the
// page on screen is an open item: it joins the set, is the current slot and moves to the front.
const slotKeys = (page: Page) => bar(page).locator('[data-workspace-switcher-key]')
  .evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-workspace-switcher-key')));

test('a reload of a chat opened from the dashboard shows the saved open items and the page itself as the current one', async ({ page }) => {
  await setup(page);
  const rect = { x: 0, y: 0, width: 600, height: 600 };
  // Tasks and documents live in the dashboard's saved windows; chats in the retained conversation store.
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
  // The page keeps its dashboard context through a reload: it was opened from there.
  await page.reload();
  await expect(bar(page)).toBeVisible();

  await expect(bar(page).getByText('Nothing open')).toHaveCount(0);
  await expect.poll(() => slotKeys(page)).toEqual(['conversation:conv-task-chat', 'conversation:conv-task-chat-b', 'task:task-stage39-cockpit']);
  await expect(bar(page).locator('[data-current="true"]')).toHaveCount(1);
  await expect(bar(page).locator('[data-workspace-switcher-key="conversation:conv-task-chat"] [data-current="true"], [data-workspace-switcher-key="conversation:conv-task-chat"][data-current="true"]')).toHaveCount(1);

  // Opening another item from the bar moves it to the front.
  await bar(page).getByTestId('workspace-dock-restore-task:task-stage39-cockpit').click();
  await expect(page).toHaveURL(/\/tasks\/task-stage39-cockpit/);
  await expect.poll(() => slotKeys(page)).toEqual(['task:task-stage39-cockpit', 'conversation:conv-task-chat', 'conversation:conv-task-chat-b']);

  // Switching to a chat from the bar stays in the dashboard's context: its page has the bar, not the Chat app's list.
  await bar(page).getByTestId('workspace-dock-restore-conversation:conv-task-chat-b').click();
  await expect(page).toHaveURL(/\/chat\/conv-task-chat-b$/);
  await expect(bar(page)).toBeVisible();
  await expect(bar(page).locator('[data-current="true"]')).toHaveCount(1);
});

test('the dashboard with nothing open shows the empty text', async ({ page }) => {
  await setup(page);
  await expect(bar(page).getByText('Nothing open. Swipe up for agents and apps.')).toBeVisible();
});
