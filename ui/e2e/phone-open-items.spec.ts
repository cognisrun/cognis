import { expect, test, type Page } from '@playwright/test';

import { timeline as chatTimeline } from './ios-fixture';
import { installLibraryRoutes, libraryCatalog } from './library-fixture';
import { installTaskCockpitFixture } from './task-cockpit-fixture';
import { ENTRY_ID, PERSONAL_ID, installStoreMock } from './store-mock';
import { kavaDashboard, longReport } from './fixtures/rich-pages-fixtures';

/**
 * On a phone, whatever the dashboard opens (an installed app, a Rich document, a dashboard, a file) is a page in the
 * dashboard's context: the dock bar stays under it, the item is the bar's current open item with its own icon and
 * title, Back keeps it open there and its × closes it back to the dashboard. The same app or document reached from
 * the menu's Apps or Library is not the dashboard's: no bar.
 */
test.use({ serviceWorkers: 'block' });
test.setTimeout(60_000);

const OWNER = 'owner@cognis.test';
const NOW = new Date().toISOString();
const REPORT_ID = `dlv_${'a1'.repeat(16)}`;
const BOARD_ID = `dlv_${'b2'.repeat(16)}`;
const PHOTO_ID = `art_${'c3'.repeat(16)}`;
// A photo an agent saved: an artifact with its own document page (an upload's `att_` file opens in the Library instead).
const IMAGE = { ...libraryCatalog.find((item) => item.id === 'att_photo')!, id: PHOTO_ID, lineage_id: PHOTO_ID, origin: 'agent' as const };
const NOTES = { ...libraryCatalog.find((item) => item.id === 'att_requirements')!, id: `art_${'d4'.repeat(16)}`, lineage_id: `art_${'d4'.repeat(16)}`, title: 'Release checklist.txt', origin: 'agent' as const };
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAFElEQVR4nGP8z8Dwn4EIwESMolGFlCkEAGQ8Af+mPIyFAAAAAElFTkSuQmCC', 'base64');

const rich = (id: string, title: string) => ({ ...libraryCatalog[0], id, title, format: 'rich', lineage_id: id, revision: 1 });
const entry = { ...rich(ENTRY_ID, 'Journal'), app_configuration_id: PERSONAL_ID };
const report = rich(REPORT_ID, 'Release report');
const board = rich(BOARD_ID, 'Káva');
const payloads: Record<string, Record<string, unknown>> = {
  [ENTRY_ID]: { version: 1, ...longReport, title: 'Journal' },
  [REPORT_ID]: { version: 1, ...longReport, title: 'Release report' },
  [BOARD_ID]: { version: 1, ...kavaDashboard },
};

/** `rich`: its reader is the Rich full view, which must end at the bar. */
interface Item { key: string; title: string; path: RegExp; kind: 'app' | 'page'; rich: boolean }
const APP: Item = { key: `deliverable:${ENTRY_ID}`, title: 'Personal Journal', path: new RegExp(`/d/${ENTRY_ID}(\\?from=apps)?$`), kind: 'app', rich: true };
const REPORT: Item = { key: `deliverable:${REPORT_ID}`, title: 'Release report', path: new RegExp(`/d/${REPORT_ID}$`), kind: 'page', rich: true };
// Starred opens the exact revision it lists.
const BOARD: Item = { key: `deliverable:${BOARD_ID}`, title: 'Káva', path: new RegExp(`/(d|library/deliverable)/${BOARD_ID}$`), kind: 'page', rich: true };
const PHOTO: Item = { key: `artifact:${PHOTO_ID}`, title: IMAGE.title!, path: new RegExp(`/d/${PHOTO_ID}$`), kind: 'page', rich: false };

const preview = (item: { id: string; kind: string; title: string | null; format: string }) => ({
  link: `/d/${item.id}`, available: true, kind: 'document', open_href: `/d/${item.id}`, app: null,
  document: { kind: item.kind, id: item.id, lineage_id: item.id, title: item.title, format: item.format, icon: null },
});

async function install(page: Page): Promise<void> {
  // The chat opened from the dashboard links the report; the agent's reply carries it as a link card.
  const timeline = chatTimeline.map((message, index) => index === chatTimeline.length - 1
    ? { ...message, content: `The [Release report](/d/${REPORT_ID}) is ready.` } : message);
  await installTaskCockpitFixture(page, { dashboardWorkspaceWindows: true, dashboardConversation: true, conversationTimelineItems: timeline });
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { email: OWNER, name: 'Owner', role: 'user' } }));
  await page.routeWebSocket('**/api/ws', (socket) => {
    socket.send(JSON.stringify({ type: 'authenticated' }));
    socket.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') socket.send(JSON.stringify({ type: 'pong' })); });
  });
  await installStoreMock(page, { entry: true });
  await installLibraryRoutes(page, [...libraryCatalog, entry, report, board, IMAGE, NOTES]);
  await page.route(`**/api/v1/artifacts/${PHOTO_ID}/bytes**`, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: PNG }));
  await page.route(`**/api/v1/library/artifacts/${NOTES.id}/edit`, (route) => route.fulfill({ json: { content: 'Release checklist\n', filename: NOTES.title } }));
  await page.route('**/api/v1/library/deliverables/*/content', (route) => {
    const id = new URL(route.request().url()).pathname.split('/').at(-2)!;
    const row = [entry, report, board].find((item) => item.id === id);
    if (!row) return route.fallback();
    return route.fulfill({ json: {
      deliverable_id: id, title: row.title, format: 'rich', status: 'delivered', lineage_id: id, revision: 1, version: 1,
      latest_deliverable_id: id, latest_revision: 1, revision_count: 1, is_latest: true, content: row.title, rich_payload: payloads[id],
    } });
  });
  // Starred: the dashboard.
  await page.route('**/api/v1/library/items?**', (route) => new URL(route.request().url()).searchParams.get('favorites') === 'true'
    ? route.fulfill({ json: { items: [{ ...board, is_favorite: true }], next_cursor: null } })
    : route.fallback());
  // Recently opened on this device: the report and the photo.
  await page.addInitScript(([key, value]) => { localStorage.setItem(key, value); }, [
    `cognis.dashboard.recent.v1:${OWNER}`,
    JSON.stringify([`/d/${REPORT_ID}`, `/d/${IMAGE.id}`, `/d/${NOTES.id}`].map((href, index) => ({ href, at: Date.now() - (index + 1) * 60_000 }))),
  ] as const);
  await page.route('**/api/v1/link-previews', (route) => {
    const { links } = route.request().postDataJSON() as { links: string[] };
    const known = new Map([report, board, IMAGE, NOTES].map((item) => [`/d/${item.id}`, preview(item as never)]));
    return route.fulfill({ json: { items: links.map((link) => known.get(link) ?? { link, available: false, kind: null, open_href: null, app: null, document: null }) } });
  });
  // Needs you: the journal app asks for today's entry.
  await page.route('**/api/v1/inbox**', (route) => route.fulfill({ json: {
    items: [{ notification_id: 'n-journal', kind: 'package.notification', title: 'Write today’s journal entry', body: 'Personal Journal',
      href: `/d/${ENTRY_ID}?from=apps`, created_at: NOW, read_at: null }],
    unread_count: 1, next_cursor: null,
  } }));
}

const bar = (page: Page) => page.getByTestId('phone-dock-bar');
const barItem = (page: Page, item: Item) => bar(page).locator(`[data-workspace-switcher-key="${item.key}"] .dock-it`);
const openNavigation = async (page: Page) => {
  await page.getByRole('button', { name: 'Open navigation' }).click();
  return page.getByRole('dialog', { name: 'Navigation menu' });
};

async function dashboard(page: Page): Promise<void> {
  await page.goto('/');
  await expect(page.getByTestId('dashboard-app-strip').getByTestId('app-tile').first()).toBeVisible();
  await expect(page.getByTestId('dashboard-recent-document').first()).toBeVisible();
}

/** The ways the dashboard (or a page in its context) opens an item, each starting on the dashboard. */
const entries: Array<{ name: string; item: Item; open: (page: Page) => Promise<void> }> = [
  { name: 'an app from the Apps strip', item: APP,
    open: (page) => page.getByTestId('dashboard-app-strip').getByTestId('app-tile').filter({ hasText: 'Personal Journal' }).click() },
  { name: 'an app from the drawer', item: APP, open: async (page) => {
    await bar(page).getByTestId('phone-dock-all').click();
    await page.getByTestId('phone-dock-section-apps').locator('.dock-it').filter({ hasText: 'Personal Journal' }).click();
  } },
  { name: 'an app from Spotlight', item: APP, open: async (page) => {
    await (await openNavigation(page)).getByRole('button', { name: 'Search Cognis' }).click();
    await page.getByRole('combobox').fill('Personal Journal');
    await page.getByRole('option', { name: /Personal Journal/ }).first().click();
  } },
  { name: 'an app from Needs you', item: APP,
    open: (page) => page.getByRole('button', { name: 'Write today’s journal entry' }).first().click() },
  { name: 'a Rich document from Recently opened', item: REPORT,
    open: (page) => page.getByTestId('dashboard-recent-document').filter({ hasText: 'Release report' }).click() },
  { name: 'a dashboard from Starred', item: BOARD,
    open: (page) => page.getByTestId('dashboard-starred').getByText('Káva').first().click() },
  { name: 'a photo from Recently opened', item: PHOTO,
    open: (page) => page.getByTestId('dashboard-recent-document').filter({ hasText: IMAGE.title! }).click() },
  { name: 'a Rich document from a link card in a chat opened from the dashboard', item: REPORT, open: async (page) => {
    await page.getByTestId('dashboard-conversation-row-conv-task-chat').click();
    await expect(page).toHaveURL(/\/chat\/conv-task-chat$/);
    await page.getByRole('region', { name: 'Timeline' }).getByRole('link', { name: 'Release report' }).click();
  } },
];

/** The item's page with the bar under it, the item the bar's current one with its icon and title. */
async function shownInBar(page: Page, item: Item): Promise<void> {
  await expect(page).toHaveURL(item.path);
  await expect(bar(page)).toBeVisible();
  const tile = barItem(page, item);
  await expect(tile).toBeVisible();
  await expect(tile).toHaveAttribute('data-current', 'true');
  await expect(tile).toHaveAttribute('data-dock-kind', item.kind);
  await expect(tile.locator('.dock-cap')).toHaveText(item.title);
  // The reader is shown and the bar stays under it; a Rich full view ends where the bar starts.
  const box = (await bar(page).boundingBox())!;
  const reader = item.rich ? page.getByTestId('rich-deliverable-full-view') : page.getByTestId('resource-reader');
  await expect(reader).toBeVisible();
  // At rest: the full view may still be moving in.
  if (item.rich) await expect.poll(async () => { const view = (await reader.boundingBox())!; return Math.round(view.y + view.height); }).toBeLessThanOrEqual(Math.round(box.y));
  await page.waitForTimeout(300);
  await expect(bar(page)).toBeVisible();
  expect(await page.evaluate(([x, y]) => !!document.elementFromPoint(x, y)?.closest('[data-testid="phone-dock-bar"]'), [box.x + box.width / 2, box.y + 2])).toBe(true);
}

const close = (page: Page) => page.locator('button[aria-label="Close"]:visible, button[aria-label="Close resource"]:visible').first().click();

for (const { name, item, open } of entries) {
  test(`${name} opens over the bar, stays open after Back and closes to the dashboard`, async ({ page }) => {
    await install(page);
    await dashboard(page);
    await open(page);
    await shownInBar(page, item);
    // Back keeps it open: an item of the bar.
    await page.goBack();
    await expect(page).not.toHaveURL(item.path);
    await expect(bar(page)).toBeVisible();
    await expect(barItem(page, item)).toBeVisible();
    // From the bar it opens again; its × closes it and the dashboard stays.
    await barItem(page, item).click();
    await shownInBar(page, item);
    await close(page);
    await expect(page).toHaveURL(/\/$/);
    await page.waitForTimeout(2_000);
    expect(new URL(page.url()).pathname).toBe('/');
    await expect(barItem(page, item)).toHaveCount(0);
  });
}

test('a page that refuses to close keeps its item: × over unsaved changes, then Cancel', async ({ page }) => {
  const item: Item = { key: `artifact:${NOTES.id}`, title: NOTES.title, path: new RegExp(`/d/${NOTES.id}$`), kind: 'page', rich: false };
  await install(page);
  await dashboard(page);
  await page.getByTestId('dashboard-recent-document').filter({ hasText: 'Release checklist' }).click();
  await shownInBar(page, item);
  await page.locator('summary[aria-label="More actions"]:visible').first().click();
  await page.getByRole('button', { name: 'Edit' }).click();
  await page.getByLabel('Artifact name').fill('Release checklist (draft).txt');
  page.once('dialog', (dialog) => void dialog.dismiss());
  await close(page);
  await page.waitForTimeout(1_000);
  await expect(page).toHaveURL(item.path);
  await expect(barItem(page, item)).toBeVisible();
  // Discarding closes it.
  page.once('dialog', (dialog) => void dialog.accept());
  await close(page);
  await expect(page).toHaveURL(/\/$/);
  await expect(barItem(page, item)).toHaveCount(0);
});

test('an app from ☰ → Apps is the Apps area’s: no bar', async ({ page }) => {
  await install(page);
  await dashboard(page);
  await (await openNavigation(page)).getByRole('link', { name: 'Apps', exact: true }).click();
  await expect(page).toHaveURL(/\/apps$/);
  await page.getByTestId('app-tile').filter({ hasText: 'Personal Journal' }).first().click();
  await expect(page).toHaveURL(APP.path);
  await expect(page.getByTestId('rich-deliverable-full-view')).toBeVisible();
  await page.waitForTimeout(500);
  await expect(bar(page)).toHaveCount(0);
});

test('a document from ☰ → Library is the Library’s: no bar', async ({ page }) => {
  await install(page);
  await dashboard(page);
  await (await openNavigation(page)).getByRole('link', { name: 'Library', exact: true }).click();
  await expect(page).toHaveURL(/\/library/);
  const listed = libraryCatalog[0];
  await page.getByRole('link', { name: listed.title! }).first().click();
  // The Library opens it in its own reader, in place.
  await expect(page).toHaveURL(new RegExp(`/library\\?lib_item=${listed.id}`));
  await expect(page.getByTestId('resource-reader')).toBeVisible();
  await page.waitForTimeout(500);
  await expect(bar(page)).toHaveCount(0);
});
