import { expect, test, type Page, type TestInfo } from '@playwright/test';
import { installLibraryRoutes, libraryCatalog } from './library-fixture';
import { installTaskCockpitFixture } from './task-cockpit-fixture';
import { ENTRY_ID, PERSONAL_ID, PROJECT_ID, installStoreMock } from './store-mock';
import { longReport } from './fixtures/rich-pages-fixtures';

/**
 * Closing an app or document returns to where it was opened from, and a dashboard or project
 * workspace opens what it launches as a window that closes back into the workspace.
 */

const OWNER = 'owner@cognis.test';
const REPORT_ID = 'dlv_release_review';
/** An app's entry document is a Rich deliverable: it takes the whole screen. */
const entry = { ...libraryCatalog[0], id: ENTRY_ID, title: 'Journal', format: 'rich', lineage_id: ENTRY_ID, revision: 1, app_configuration_id: PERSONAL_ID };

/** A chat with enough history to scroll, and an answer that links a report. */
const timeline = Array.from({ length: 30 }, (_, index) => {
  const sequence = index + 1;
  const role = sequence % 2 === 0 ? 'assistant' : 'user';
  const content = sequence === 20
    ? `The review is ready: [Release readiness review](/d/${REPORT_ID}).`
    : role === 'user' ? `Question ${sequence} about the release.` : `Answer ${sequence}: the check passed.`;
  return {
    id: `message:return-${sequence}`, kind: 'message', stable: true, role, content, partial: false, attachments: [],
    sort_key: `0000:${String(sequence).padStart(15, '0')}:000000:02:000000000`, message_id: `msg-return-${sequence}`,
    source_refs: [{ store: 'intaris', session_id: 'sess-task-chat', seq: sequence, event_type: `${role}_message` }],
  };
});

async function install(page: Page, store: { projects?: boolean } = {}) {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installTaskCockpitFixture(page, { conversationTimelineItems: timeline, dashboardWorkspaceWindows: true });
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { email: OWNER, name: 'Owner', role: 'user' } }));
  await page.routeWebSocket('**/api/ws', (socket) => {
    socket.send(JSON.stringify({ type: 'authenticated' }));
    socket.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') socket.send(JSON.stringify({ type: 'pong' })); });
  });
  await installStoreMock(page, { entry: true, ...store });
  await installLibraryRoutes(page, [...libraryCatalog, entry]);
  await page.route(`**/api/v1/library/deliverables/${ENTRY_ID}/content`, (route) => route.fulfill({ json: {
    deliverable_id: ENTRY_ID, title: 'Journal', format: 'rich', status: 'delivered', lineage_id: ENTRY_ID, revision: 1, version: 1,
    latest_deliverable_id: ENTRY_ID, latest_revision: 1, revision_count: 1, is_latest: true,
    content: 'Journal', rich_payload: { version: 1, ...longReport },
  } }));
  return errors;
}

const phone = (info: TestInfo) => info.project.name === 'chromium-phone';
const shot = (page: Page, info: TestInfo, name: string) => page.screenshot({ path: info.outputPath(`${name}-${info.project.name}.png`) });
const reader = (page: Page) => page.getByTestId('resource-reader');
/** An app's launch link: its entry document, marked as opened from an app. */
const LAUNCH = `/d/${ENTRY_ID}?from=apps`;
const atLaunch = new RegExp(`/d/${ENTRY_ID}\\?from=apps$`);

/** The ✕ of the document header: the reader's own close control (on a phone it sits in the fixed top bar). */
async function closeDocument(page: Page) {
  await page.locator('button[aria-label="Close"]:visible').first().click();
}

const closers = {
  close: closeDocument,
  escape: async (page: Page) => { await page.keyboard.press('Escape'); },
  back: async (page: Page) => { await page.goBack(); },
} as const;

for (const [how, close] of Object.entries(closers)) {
  test(`an app opened from Apps closes back to Apps (${how})`, async ({ page }, info) => {
    const errors = await install(page);
    await page.goto('/apps');
    await page.getByTestId('app-tile').filter({ hasText: 'Personal Journal' }).click();
    await expect(page).toHaveURL(atLaunch);
    await expect(reader(page)).toBeVisible();
    if (how === 'close') await shot(page, info, 'apps-open');
    await close(page);
    await expect(page).toHaveURL(/\/apps$/);
    await expect(page.getByTestId('app-tile').filter({ hasText: 'Personal Journal' })).toBeVisible();
    if (how === 'close') await shot(page, info, 'apps-closed');
    expect(errors).toEqual([]);
  });
}

test('a document opened from a chat closes back to that conversation where it was read', async ({ page }, info) => {
  const errors = await install(page);
  await page.goto('/chat/conv-task-chat');
  const link = page.getByRole('link', { name: 'Release readiness review' });
  // The chat settles at its newest message first; then the reader scrolls back up to the link.
  await expect(page.getByText('Answer 30: the check passed.')).toBeInViewport();
  const answer = await page.getByText('Answer 30: the check passed.').boundingBox();
  await page.mouse.move(answer!.x + 20, answer!.y);
  await expect.poll(async () => {
    if (await link.evaluate((node) => { const box = node.getBoundingClientRect(); return box.top > 120 && box.bottom < innerHeight - 160; })) return true;
    await page.mouse.wheel(0, -150);
    return false;
  }, { timeout: 15_000 }).toBe(true);
  const before = await link.boundingBox();
  await link.click();
  await expect(page).toHaveURL(new RegExp(`/d/${REPORT_ID}$`));
  await expect(reader(page)).toBeVisible();
  await expect(page.getByTestId('document-return')).toHaveText('← Chat');
  await closeDocument(page);
  await expect(page).toHaveURL(/\/chat\/conv-task-chat$/);
  await expect(link).toBeInViewport();
  const after = await link.boundingBox();
  expect(Math.abs(after!.y - before!.y)).toBeLessThan(80);
  await shot(page, info, 'chat-closed');
  expect(errors).toEqual([]);
});

test('a document opened from the Library closes back to the Library', async ({ page }, info) => {
  const errors = await install(page);
  await page.goto('/library');
  await page.getByRole('link', { name: /Release readiness review/ }).first().click();
  await expect(reader(page)).toBeVisible();
  await shot(page, info, 'library-open');
  await closeDocument(page);
  await expect(page).toHaveURL(/\/library$/);
  await expect(reader(page)).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('a document opened from a filtered Library closes back to the same filters after a reload', async ({ page }) => {
  const errors = await install(page);
  const filtered = '/library?lib_kind=deliverable&lib_group=none';
  await page.goto(filtered);
  await expect(page.locator('#library-kind-panel-deliverable')).toBeVisible();
  await page.getByRole('link', { name: /Release readiness review/ }).first().click();
  await expect(reader(page)).toBeVisible();
  await page.reload();
  await expect(reader(page)).toBeVisible();
  await closeDocument(page);
  await expect(page).toHaveURL(/\/library\?lib_kind=deliverable&lib_group=none$/);
  await expect(page.locator('#library-kind-panel-deliverable')).toBeVisible();
  await expect(reader(page)).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('an app launched on the dashboard opens as a window and closing keeps the dashboard', async ({ page }, info) => {
  const errors = await install(page);
  await page.goto('/');
  // The phone keeps the Apps strip; a desktop has the apps in the dock.
  const tile = phone(info)
    ? page.getByTestId('dashboard-app-strip').getByTestId('app-tile').filter({ hasText: 'Personal Journal' })
    : page.getByTestId('workspace-dock-launcher').getByRole('button', { name: 'Personal Journal' });
  if (phone(info)) {
    // A phone has no windows: the app takes the screen and closing returns to the dashboard.
    await tile.click();
    await expect(page).toHaveURL(atLaunch);
    await expect(page.getByTestId('document-return')).toHaveText('← Dashboard');
    await shot(page, info, 'dashboard-open');
    await closeDocument(page);
    await expect(page).toHaveURL(/\/$/);
    await expect(tile).toBeVisible();
    expect(errors).toEqual([]);
    return;
  }
  const windowKeys = () => page.locator('[data-window-key]').evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-window-key')).sort());
  await tile.click();
  const app = page.getByTestId(`workspace-window-deliverable:${ENTRY_ID}`);
  await expect(app.getByTestId('resource-reader')).toBeVisible();
  await expect(page).toHaveURL(/\/$/);
  await shot(page, info, 'dashboard-window');
  // A link to one of its pages opens the window on that page.
  await page.getByTestId(`workspace-window-close-deliverable:${ENTRY_ID}`).click();
  await expect(app).toHaveCount(0);
  await page.evaluate((href) => {
    const link = document.createElement('a');
    link.href = href;
    link.setAttribute('data-workspace-launch', '');
    document.body.append(link);
    link.click();
    link.remove();
  }, `/d/${ENTRY_ID}#details`);
  await expect(app.getByRole('heading', { name: 'Details section 1' })).toBeVisible();
  await expect(page).toHaveURL(/\/#details$/);
  // A second window shows that closing the app leaves the rest of the workspace alone.
  await page.evaluate(() => {
    const link = document.createElement('a');
    link.href = '/chat/conv-task-chat';
    link.setAttribute('data-workspace-launch', '');
    link.textContent = 'Open chat';
    document.body.append(link);
    link.click();
    link.remove();
  });
  const chat = page.getByTestId('workspace-window-conversation:conv-task-chat');
  await expect(chat).toBeVisible();
  // The window's own placement and size; a window behind the focused one is drawn smaller, so its
  // on-screen box changes with focus while its geometry does not.
  const geometry = () => chat.evaluate((node: HTMLElement) => ({ x: node.offsetLeft, y: node.offsetTop, w: node.offsetWidth, h: node.offsetHeight }));
  const chatBox = await geometry();
  const before = await windowKeys();
  expect(before).toContain(`deliverable:${ENTRY_ID}`);

  // The chat window is on top; bring the app forward from the dock, then close it there.
  await page.getByRole('button', { name: /^Focus Journal\b/ }).click();
  await page.getByTestId(`workspace-window-close-deliverable:${ENTRY_ID}`).click();
  await expect(app).toHaveCount(0);
  await expect(page).toHaveURL(/\/(#details)?$/);
  expect(await windowKeys()).toEqual(before.filter((key) => key !== `deliverable:${ENTRY_ID}`));
  expect(await geometry()).toEqual(chatBox);
  await shot(page, info, 'dashboard-closed');
  expect(errors).toEqual([]);
});

test('an app launched in a project opens in the project workspace and closing stays in the project', async ({ page }, info) => {
  const errors = await install(page, { projects: true });
  await page.goto(`/projects/${PROJECT_ID}?tab=apps`);
  const tile = page.getByTestId('project-app');
  await expect(tile).toHaveAttribute('href', LAUNCH);
  await tile.click();
  if (phone(info)) {
    // A phone shows the project's document over the whole screen, still on the project page.
    await expect(reader(page)).toBeVisible();
    await expect(page).toHaveURL(new RegExp(`/projects/${PROJECT_ID}\\?`));
    await shot(page, info, 'project-open');
    await closeDocument(page);
    await expect(reader(page)).toHaveCount(0);
  } else {
    const app = page.getByTestId(`workspace-window-deliverable:${ENTRY_ID}`);
    await expect(app.getByTestId('resource-reader')).toBeVisible();
    await shot(page, info, 'project-window');
    await page.getByTestId(`workspace-window-close-deliverable:${ENTRY_ID}`).click();
    await expect(app).toHaveCount(0);
  }
  await expect(page).toHaveURL(new RegExp(`/projects/${PROJECT_ID}\\?tab=apps$`));
  await expect(tile).toBeVisible();
  await shot(page, info, 'project-closed');
  expect(errors).toEqual([]);
});

test('a link opened directly closes to Apps for an app and to the Library for other documents', async ({ page }, info) => {
  const errors = await install(page);
  await page.goto('/tasks');
  await page.goto(`/d/${ENTRY_ID}`);
  await expect(reader(page)).toBeVisible();
  await expect(page.getByTestId('document-return')).toHaveText('← Apps');
  await closeDocument(page);
  await expect(page).toHaveURL(/\/apps$/);
  await shot(page, info, 'deep-link-app-closed');
  // Back goes past the closed document instead of reopening it.
  await page.goBack();
  await expect(page).toHaveURL(/\/tasks$/);

  await page.goto(`/d/${REPORT_ID}`);
  await expect(reader(page)).toBeVisible();
  await closeDocument(page);
  await expect(page).toHaveURL(/\/library$/);
  await page.goBack();
  await expect(page).toHaveURL(/\/tasks$/);
  expect(errors).toEqual([]);
});
