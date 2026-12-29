import { expect, test, type Page, type TestInfo } from '@playwright/test';

import { drag, timeline } from './ios-fixture';
import { installLibraryRoutes, libraryCatalog } from './library-fixture';
import { installTaskCockpitFixture } from './task-cockpit-fixture';
import { ENTRY_ID, PERSONAL_ID, installStoreMock } from './store-mock';
import { longReport } from './fixtures/rich-pages-fixtures';
import { newWorkspaceWindow, serializeWorkspaceWindows } from '../src/lib/dashboard/workspace';

/**
 * A phone with windows turned on (they are used on a larger screen, and the phone shares the saved workspace): the dashboard
 * never opens anything by itself, and every way back from an app or a chat opened from it lands on the dashboard through the
 * router, paints at once from the dashboard's last picture and stays there.
 */
test.use({ serviceWorkers: 'block' });
test.setTimeout(60_000);

const OWNER = 'owner@cognis.test';
const WORKSPACE_KEY = `cognis.dashboard.workspace.v1:${encodeURIComponent(OWNER)}`;
const APP_KEY = `deliverable:${ENTRY_ID}`;
const entry = { ...libraryCatalog[0], id: ENTRY_ID, title: 'Journal', format: 'rich', lineage_id: ENTRY_ID, revision: 1, app_configuration_id: PERSONAL_ID };
const atApp = new RegExp(`/d/${ENTRY_ID}\\?from=apps$`);
const PAINT_BUDGET_MS = 150;
// Headless WebKit on a Linux runner lays out and paints in software, two to three times slower than Chromium on the same
// host (and than Safari on a phone): there the bound catches a page that loads again or hangs, not the 150 ms target.
const HEADLESS_WEBKIT_PAINT_MS = 400;

async function install(page: Page): Promise<{ appReads: () => number }> {
  let appReads = 0;
  await installTaskCockpitFixture(page, { dashboardWorkspaceWindows: true, dashboardConversation: true, conversationTimelineItems: timeline });
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { email: OWNER, name: 'Owner', role: 'user' } }));
  await page.routeWebSocket('**/api/ws', (socket) => {
    socket.send(JSON.stringify({ type: 'authenticated' }));
    socket.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') socket.send(JSON.stringify({ type: 'pong' })); });
  });
  await installStoreMock(page, { entry: true });
  await installLibraryRoutes(page, [...libraryCatalog, entry]);
  await page.route(`**/api/v1/library/deliverables/${ENTRY_ID}/content`, (route) => {
    appReads += 1;
    return route.fulfill({ json: {
      deliverable_id: ENTRY_ID, title: 'Journal', format: 'rich', status: 'delivered', lineage_id: ENTRY_ID, revision: 1, version: 1,
      latest_deliverable_id: ENTRY_ID, latest_revision: 1, revision_count: 1, is_latest: true,
      content: 'Journal', rich_payload: { version: 1, ...longReport },
    } });
  });
  // Every document gets a new identity; a tap arms a watcher that records when the dashboard is on screen.
  await page.addInitScript(() => {
    const w = window as unknown as Record<string, any>;
    w.__documentId = Math.random();
    // The dashboard's first tile visible and on screen (not still moved away with an edge swipe).
    const painted = () => {
      const tile = document.querySelector('[data-testid="control-center"] [data-testid="dashboard-app-strip"] [data-testid="app-tile"]');
      if (tile === null || location.pathname !== '/' || getComputedStyle(tile).visibility === 'hidden') return false;
      const box = tile.getBoundingClientRect();
      return box.width > 0 && box.left >= 0 && box.right <= innerWidth;
    };
    w.__arm = () => {
      const run = { armedAt: performance.now(), tapAt: null as number | null, paintedAt: null as number | null };
      w.__run = run;
      const watch = () => {
        if (w.__run !== run || run.paintedAt !== null) return;
        // The frame after the one that has the dashboard is the first one painted with it.
        if (painted()) requestAnimationFrame(() => { run.paintedAt ??= performance.now(); });
        else requestAnimationFrame(watch);
      };
      requestAnimationFrame(watch);
    };
    // The tap is the release that moves the page: the last one before the dashboard is on screen.
    for (const type of ['click', 'touchend']) {
      addEventListener(type, () => { const run = w.__run; if (run && run.paintedAt === null) run.tapAt = performance.now(); }, true);
    }
    // Back has no tap in the page: it starts when the browser goes back.
    addEventListener('popstate', () => { const run = w.__run; if (run && run.tapAt === null) run.tapAt = performance.now(); }, true);
  });
  return { appReads: () => appReads };
}

const bar = (page: Page) => page.getByTestId('phone-dock-bar');
const appTile = (page: Page) => page.getByTestId('dashboard-app-strip').getByTestId('app-tile').filter({ hasText: 'Personal Journal' });
const fullView = (page: Page) => page.getByTestId('rich-deliverable-full-view');

/** The dashboard with its content, its picture taken (a moment after the data settles). */
async function dashboard(page: Page): Promise<void> {
  await page.goto('/');
  await expect(appTile(page)).toBeVisible();
  await expect(page.getByTestId('dashboard-conversation-row-conv-task-chat')).toBeVisible();
  await page.waitForTimeout(700);
}

/** An installed app opened from the dashboard's Apps strip: its page, the reader taking the whole screen. */
async function openApp(page: Page): Promise<void> {
  await dashboard(page);
  await appTile(page).click();
  await expect(page).toHaveURL(atApp);
  await expect(fullView(page)).toBeVisible();
  // Fully open, as a person sees it before going back: the bar shows it as the app on screen.
  await expect(bar(page).locator('.dock-it[data-current="true"]')).toHaveAttribute('data-dock-kind', 'app');
}

async function openChat(page: Page): Promise<void> {
  await dashboard(page);
  await page.getByTestId('dashboard-conversation-row-conv-task-chat').click();
  await expect(page).toHaveURL(/\/chat\/conv-task-chat$/);
  await expect(page.locator('pre').first()).toBeVisible();
  await expect(bar(page)).toBeVisible();
}

const edgeSwipe = async (page: Page) => {
  await drag(page, { from: { x: 6, y: 400 }, dx: 240, dy: 8, steps: 12, stepMs: 20 });
};

async function arm(page: Page): Promise<unknown> {
  return page.evaluate(() => {
    const w = window as unknown as Record<string, any>;
    w.__arm();
    return w.__documentId;
  });
}

/** On the dashboard, nothing over it, for 2 s; the same document; painted within the budget after the tap. */
async function landsOnDashboard(page: Page, info: TestInfo, documentId: unknown, path: string): Promise<void> {
  await expect(page).toHaveURL(/\/$/);
  await expect.poll(() => page.evaluate(() => (window as unknown as Record<string, any>).__run?.paintedAt ?? null), { timeout: 5_000 }).not.toBeNull();
  const run = await page.evaluate(() => (window as unknown as Record<string, any>).__run);
  const paintMs = Math.round(run.paintedAt - (run.tapAt ?? run.armedAt));
  info.annotations.push({ type: 'paint-ms', description: `${path}: ${paintMs}` });
  console.log(`[${info.project.name}] ${path}: dashboard painted ${paintMs} ms after the tap`);
  expect(await page.evaluate(() => (window as unknown as Record<string, any>).__documentId), 'no document load').toBe(documentId);
  await staysOnDashboard(page);
  expect(paintMs, 'first paint of the dashboard after the tap').toBeLessThan(info.project.name.startsWith('webkit') ? HEADLESS_WEBKIT_PAINT_MS : PAINT_BUDGET_MS);
}

async function staysOnDashboard(page: Page): Promise<void> {
  await expect(page.getByTestId('control-center')).toBeVisible();
  await page.waitForTimeout(2_000);
  expect(new URL(page.url()).pathname).toBe('/');
  await expect(fullView(page)).toHaveCount(0);
  await expect(page.getByTestId('resource-reader')).toHaveCount(0);
  await expect(page.getByRole('dialog', { name: 'Navigation menu' })).toHaveCount(0);
  await expect(page.locator('[data-app-content="true"]')).toHaveCSS('transform', 'none');
  await expect(page.getByTestId('control-center')).toBeVisible();
}

test('the dashboard opens nothing by itself, even when the saved workspace has the app open and focused', async ({ page }) => {
  const { appReads } = await install(page);
  const window = newWorkspaceWindow({ kind: 'deliverable', entityId: ENTRY_ID, title: 'Journal', canonicalHref: `/d/${ENTRY_ID}?from=apps` },
    { x: 0, y: 0, width: 1200, height: 800 }, 9, 9);
  await page.addInitScript(([key, value]) => { localStorage.setItem(key, value); }, [WORKSPACE_KEY, serializeWorkspaceWindows([{ ...window, minimized: false }])] as const);
  await page.goto('/');
  await expect(appTile(page)).toBeVisible();
  await staysOnDashboard(page);
  // The app is at most an item of the bar; the dashboard never read it.
  await expect(bar(page).locator(`[data-workspace-switcher-key="${APP_KEY}"]`)).toBeVisible();
  expect(appReads()).toBe(0);
  await page.reload();
  await expect(appTile(page)).toBeVisible();
  await staysOnDashboard(page);
  expect(appReads()).toBe(0);
});

/** A way back: what it needs first (an open menu), then the tap that moves the page. */
interface Way { prepare?: (page: Page) => Promise<void>; tap: (page: Page) => Promise<void> }
const closeApp = (page: Page) => page.locator('button[aria-label="Close"]:visible').first().click();

// The app's reader takes the screen above the bar: its own × and Back, and the bar's Dashboard tile and the app's tile.
const fromApp: Record<string, Way> = {
  'the x': { tap: closeApp },
  'Back': { tap: async (page) => { await page.goBack(); } },
  'the Dashboard tile': { tap: (page) => bar(page).getByTestId('phone-dock-dashboard').click() },
  'the app tapped again': { tap: (page) => bar(page).locator('.dock-it[data-current="true"]').click() },
  // The reader is portaled out of the page shell; the swipe still starts on it and moves it.
  'the edge swipe': { tap: async (page) => { await edgeSwipe(page); } },
};

for (const [path, way] of Object.entries(fromApp)) {
  test(`an app opened from the dashboard returns to it with ${path}`, async ({ page }, info) => {
    await install(page);
    await openApp(page);
    await way.prepare?.(page);
    const documentId = await arm(page);
    await way.tap(page);
    await landsOnDashboard(page, info, documentId, `app, ${path}`);
    // Closing takes the app off the bar; the other ways keep it open there.
    await expect(bar(page).locator(`[data-workspace-switcher-key="${APP_KEY}"]`)).toHaveCount(path === 'the x' ? 0 : 1);
  });
}

const openMenu = async (page: Page) => {
  await page.locator('button[aria-label="Navigation"]:visible, button[aria-label="Open navigation"]:visible').first().click();
  await expect(page.getByRole('dialog', { name: 'Navigation menu' })).toBeVisible();
};
const menuDashboard = (page: Page) => page.getByRole('dialog', { name: 'Navigation menu' }).getByRole('link', { name: 'Dashboard' }).click();

const fromChat: Record<string, Way> = {
  '← Back': { tap: (page) => page.getByRole('button', { name: 'Back to Dashboard' }).click() },
  'the Dashboard tile': { tap: (page) => bar(page).getByTestId('phone-dock-dashboard').click() },
  'the chat tapped again': { tap: (page) => bar(page).locator('.dock-it[data-current="true"]').click() },
  'the edge swipe': { tap: async (page) => { await edgeSwipe(page); } },
  '☰ → Dashboard': { prepare: openMenu, tap: menuDashboard },
};

for (const [path, way] of Object.entries(fromChat)) {
  test(`a chat opened from the dashboard returns to it with ${path}`, async ({ page }, info) => {
    await install(page);
    await openChat(page);
    await way.prepare?.(page);
    const documentId = await arm(page);
    await way.tap(page);
    await landsOnDashboard(page, info, documentId, `chat, ${path}`);
  });
}

test('☰ → Dashboard from the Chat app reaches the dashboard without a reload', async ({ page }, info) => {
  await install(page);
  await dashboard(page);
  await page.getByRole('button', { name: 'Open navigation' }).click();
  await page.getByRole('dialog', { name: 'Navigation menu' }).getByRole('link', { name: 'Chat' }).click();
  await expect(page).toHaveURL(/\/chat/);
  await expect(page.getByTestId('chat-v2-composer').first()).toBeVisible();
  await expect(bar(page)).toHaveCount(0);
  await openMenu(page);
  const documentId = await arm(page);
  await menuDashboard(page);
  await landsOnDashboard(page, info, documentId, 'Chat app, ☰ → Dashboard');
});

test('a reload and a resume on the dashboard after the app keep the dashboard', async ({ page }) => {
  const { appReads } = await install(page);
  await openApp(page);
  // Back to the dashboard with the app still open: it is an item of the bar.
  await page.goBack();
  await expect(page).toHaveURL(/\/$/);
  await expect(bar(page).locator(`[data-workspace-switcher-key="${APP_KEY}"]`)).toBeVisible();
  const reads = appReads();
  // A resume of the installed app: the page comes back from the background as it was.
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }));
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
  });
  await staysOnDashboard(page);
  await page.reload();
  await expect(appTile(page)).toBeVisible();
  await staysOnDashboard(page);
  expect(appReads()).toBe(reads);
});
