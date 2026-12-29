import { writeFileSync } from 'node:fs';
import { expect, test, type Page, type Route } from '@playwright/test';
import { installTaskCockpitFixture } from './task-cockpit-fixture';
import { DEFAULT_USER_PREFERENCES } from '../src/lib/user-preferences';

// Returning to the installed app on an iPad: either the page is still alive (warm resume) or the
// system discarded it and the app starts again with the data on the device (cold start). Both must
// show the screen the user left, at once.

const OWNER = { email: 'owner@cognis.test', role: 'user', name: 'Owner' };

async function installAccount(page: Page, user = OWNER) {
  await page.route('**/api/auth/me', route => route.fulfill({ json: user }));
  await page.routeWebSocket('**/api/ws', ws => {
    ws.send(JSON.stringify({ type: 'authenticated' }));
    ws.onMessage(message => {
      if (JSON.parse(String(message)).type === 'ping') ws.send(JSON.stringify({ type: 'pong' }));
    });
  });
}

/** The dashboard with windows (the iPad layout), served by the fixture. */
async function installDashboard(page: Page) {
  await installTaskCockpitFixture(page, { dashboardWorkspaceWindows: true, dashboardConversation: true });
  const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
  preferences.display.dashboard_workspace_windows = true;
  await page.route('**/api/v1/user-preferences', route => route.fulfill({ json: preferences }));
}

async function launch(page: Page, href: string) {
  await expect(page.getByTestId('control-center')).toBeVisible();
  // The window layer loads lazily; a launch before it is there opens a sheet instead.
  await expect(page.getByTestId('workspace-layer')).toBeAttached();
  return page.evaluate((target) => {
    const link = document.createElement('a');
    link.href = target;
    link.setAttribute('data-workspace-launch', '');
    document.body.append(link);
    link.click();
    link.remove();
  }, href);
}

/** The dashboard with a conversation window showing its messages, as the user leaves it. */
async function leaveDashboardWithConversation(page: Page) {
  await installDashboard(page);
  await installAccount(page);
  await page.goto('/');
  await expect(page.getByTestId('dashboard-conversation-row-conv-task-chat')).toBeVisible();
  await launch(page, '/chat/conv-task-chat');
  const conversation = page.locator('[data-window-key]').first();
  await expect(page.locator('[data-window-key]')).toHaveCount(1);
  await expect(conversation.locator('[data-timeline-item-id]').first()).toBeVisible();
  // The cached timeline and the dashboard picture are on the device before the app is discarded.
  await page.waitForTimeout(1500);
  return conversation;
}

/** Records whether the start-up splash or the workspace loading screen was ever painted. */
function watchLoadingScreens(page: Page) {
  return page.addInitScript(() => {
    const seen = ((window as unknown as { __loadingSeen: string[] }).__loadingSeen = [] as string[]);
    const check = () => {
      const splash = document.getElementById('cognis-startup-loading');
      if (splash && getComputedStyle(splash).visibility === 'visible' && splash.getBoundingClientRect().width > 0) seen.push('splash');
      const label = /Loading workspace|Preparing workspace/.exec(document.body?.textContent ?? '')?.[0];
      if (label && !seen.some(entry => entry.startsWith(label))) seen.push(`${label} at ${Math.round(performance.now())} ms`);
      const marks0 = ((window as unknown as { __marks?: Record<string, number> }).__marks ??= {});
      for (const [name, selector] of [['body', 'body > *'], ['shell', '.skip-link'], ['dashboard', '[data-testid="control-center"]'], ['row', '[data-testid="dashboard-conversation-row-conv-task-chat"]'], ['window', '[data-window-key]'], ['message', '[data-window-key] [data-timeline-item-id]']]) {
        if (marks0[name] === undefined && document.querySelector(selector)) marks0[name] = Math.round(performance.now());
      }
      const restored = document.querySelector('[data-testid="dashboard-conversation-row-conv-task-chat"]')
        && document.querySelector('[data-window-key] [data-timeline-item-id]');
      const marks = window as unknown as { __restoredAt?: number };
      if (restored && marks.__restoredAt === undefined) marks.__restoredAt = Math.round(performance.now());
      requestAnimationFrame(check);
    };
    requestAnimationFrame(check);
  });
}

/** Holds every API response for `ms`, recording which requests the page sent meanwhile. */
async function holdNetwork(page: Page, ms: number) {
  const sent: string[] = [];
  let answered = 0;
  const handler = async (route: Route) => {
    sent.push(`${route.request().method()} ${new URL(route.request().url()).pathname}`);
    await new Promise(resolve => setTimeout(resolve, ms));
    answered++;
    await route.fallback();
  };
  await page.route('**/api/**', handler);
  return { sent, answered: () => answered, release: () => page.unroute('**/api/**', handler) };
}

test.describe('cold start after the system discarded the app', () => {
  test('paints the previous dashboard and window from the device without a splash', async ({ page }) => {
    await page.setViewportSize({ width: 1366, height: 1024 });
    const conversation = await leaveDashboardWithConversation(page);
    const geometry = await conversation.boundingBox();
    await watchLoadingScreens(page);
    const held = await holdNetwork(page, 4000);

    await page.reload();
    // The restored screen (dashboard rows and the window's messages) shows while no API response has arrived.
    await expect.poll(() => page.evaluate(() => (window as unknown as { __restoredAt?: number }).__restoredAt), { timeout: 3500 })
      .toBeGreaterThan(0);
    expect(held.answered()).toBe(0);
    expect(await conversation.boundingBox()).toEqual(geometry);
    const timing = await page.evaluate(() => {
      const state = window as unknown as { __loadingSeen: string[]; __restoredAt?: number; __marks?: Record<string, number> };
      return { restoredAt: state.__restoredAt, loading: state.__loadingSeen, marks: state.__marks };
    });
    // Reported, not asserted: navigation start to the first frame showing the restored screen.
    console.log(`cold start: ${JSON.stringify(timing)}`);
    expect(timing.loading).toEqual([]);
    // Nothing but the account check went out before the server confirmed the account.
    expect(held.sent.filter(request => !request.startsWith('GET '))).toEqual([]);
    await held.release();
  });

  test('another account on the server ends the shown one quietly and opens its home', async ({ page }) => {
    await page.setViewportSize({ width: 1366, height: 1024 });
    await leaveDashboardWithConversation(page);
    const writes: string[] = [];
    page.on('request', request => {
      if (request.url().includes('/api/') && request.method() !== 'GET') writes.push(request.url());
    });
    await page.unroute('**/api/auth/me');
    await page.route('**/api/auth/me', route => route.fulfill({ json: { ...OWNER, email: 'second@cognis.test' } }));

    await page.reload();
    await expect(page).toHaveURL('http://127.0.0.1:4255/');
    await expect.poll(() => page.evaluate(() => localStorage.getItem('cognis-auth-last-verified-user') ?? ''))
      .toContain('second@cognis.test');
    // The first account's open window and its picture of the dashboard are gone.
    await expect(page.locator('[data-window-key]')).toHaveCount(0);
    await expect(page.getByTestId('app-render-failure')).toHaveCount(0);
    await expect(page.locator('body')).not.toContainText(/account or server changed|session has expired/i);
    expect(writes).toEqual([]);
  });

  test('a conversation the server no longer shows leaves the window and the device', async ({ page }) => {
    await page.setViewportSize({ width: 1366, height: 1024 });
    const conversation = await leaveDashboardWithConversation(page);
    // Answered after the device copy painted, so the denial must replace it.
    await page.route('**/api/v1/conversations/conv-task-chat?*', async route => {
      await new Promise(resolve => setTimeout(resolve, 800));
      await route.fulfill({ status: 404, json: { detail: 'Conversation not found' } });
    });

    await page.reload();
    await expect(conversation.getByText('Conversation not found')).toBeVisible();
    await expect(conversation.locator('[data-timeline-item-id]')).toHaveCount(0);
    await page.waitForTimeout(500);
    // Opening it again shows nothing from the device either.
    await page.reload();
    await expect(conversation.getByText('Conversation not found')).toBeVisible();
    await expect(conversation.locator('[data-timeline-item-id]')).toHaveCount(0);
  });

  test('offline, the device state shows with the offline notice', async ({ page, context }) => {
    await page.setViewportSize({ width: 1366, height: 1024 });
    const conversation = await leaveDashboardWithConversation(page);
    await page.route('**/api/**', route => route.abort('internetdisconnected'));
    await context.setOffline(true);
    await page.reload().catch(() => {});

    await expect(page.getByTestId('dashboard-conversation-row-conv-task-chat')).toBeVisible();
    await expect(conversation.locator('[data-timeline-item-id]').first()).toBeVisible();
    await expect(page.getByRole('status').getByText('You are offline.', { exact: false })).toBeVisible();
    await context.setOffline(false);
  });
});

test('a warm resume that loses IndexedDB and the socket changes nothing on screen', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 1024 });
  await installDashboard(page);
  await page.route('**/api/auth/me', route => route.fulfill({ json: OWNER }));
  const sockets: Array<{ close: (options: { code: number }) => Promise<void> | void }> = [];
  await page.routeWebSocket('**/api/ws', ws => {
    sockets.push(ws);
    ws.send(JSON.stringify({ type: 'authenticated' }));
    ws.onMessage(message => {
      if (JSON.parse(String(message)).type === 'ping') ws.send(JSON.stringify({ type: 'pong' }));
    });
  });
  await page.goto('/');
  for (const [href, count] of [['/chat/conv-task-chat', 1], ['/tasks/task-stage39-cockpit', 2], ['/chat/conv-task-chat-b', 3]] as const) {
    await launch(page, href);
    await expect(page.locator('[data-window-key]')).toHaveCount(count);
  }
  await page.waitForTimeout(1500);
  // Stop animations and the caret so two screenshots of the same screen are equal.
  await page.addStyleTag({ content: '*, *::before, *::after { animation: none !important; transition: none !important; caret-color: transparent !important; }' });
  await page.evaluate(() => {
    (window as unknown as { __shell: Element | null }).__shell = document.querySelector('[data-testid="control-center"]');
    const seen = ((window as unknown as { __loadingSeen: string[] }).__loadingSeen = [] as string[]);
    new MutationObserver(() => {
      if (/Loading workspace|Preparing workspace/.test(document.body.textContent ?? '')) seen.push('workspace');
    }).observe(document.body, { childList: true, subtree: true, characterData: true });
  });
  const before = await page.screenshot();

  await page.evaluate(() => {
    const visibility = (state: 'hidden' | 'visible') => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => state === 'hidden' });
      document.dispatchEvent(new Event('visibilitychange'));
    };
    visibility('hidden');
    window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }));
    // WebKit drops the IndexedDB connection of a suspended app, and reopening can fail for a while:
    // twice here, so the app also loses account coordination and verifies the account again.
    const open = IDBFactory.prototype.open;
    let failures = 2;
    IDBFactory.prototype.open = function (name: string, version?: number) {
      if (name !== 'cognis-profile-intent-v1' || failures === 0) return open.call(this, name, version);
      failures--;
      throw new DOMException('Connection to Indexed Database server lost.', 'UnknownError');
    };
    IDBDatabase.prototype.transaction = new Proxy(IDBDatabase.prototype.transaction, {
      apply(target, db: IDBDatabase, args) {
        if (db.name === 'cognis-profile-intent-v1' && !(db as unknown as { __fresh?: boolean }).__fresh) {
          throw new DOMException('The database connection is closing.', 'InvalidStateError');
        }
        return Reflect.apply(target, db, args);
      },
    });
    const reopen = IDBFactory.prototype.open;
    IDBFactory.prototype.open = function (name: string, version?: number) {
      const request = reopen.call(this, name, version);
      request.addEventListener('success', () => { (request.result as unknown as { __fresh: boolean }).__fresh = true; });
      return request;
    };
  });
  for (const socket of sockets) await socket.close({ code: 1006 });
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
  });
  const first = await page.screenshot();
  await page.waitForTimeout(1500);
  const settled = await page.screenshot();

  if (!first.equals(before)) {
    writeFileSync(test.info().outputPath('before.png'), before);
    writeFileSync(test.info().outputPath('first-after-resume.png'), first);
  }
  console.log(`warm resume: first frame ${first.equals(before) ? 'identical' : 'DIFFERENT'}, settled ${settled.equals(before) ? 'identical' : 'DIFFERENT'} (${before.length} B png)`);
  expect(first.equals(before)).toBe(true);
  expect(settled.equals(before)).toBe(true);
  expect(await page.evaluate(() => {
    const state = window as unknown as { __shell: Element | null; __loadingSeen: string[] };
    return { sameShell: state.__shell !== null && state.__shell === document.querySelector('[data-testid="control-center"]'), loading: state.__loadingSeen };
  })).toEqual({ sameShell: true, loading: [] });
});
