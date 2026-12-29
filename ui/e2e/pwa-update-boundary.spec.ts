import { expect, test, type Page } from '@playwright/test';
import { installTaskCockpitFixture } from './task-cockpit-fixture';

// A deployed build reaches an open app as a waiting service worker. The app applies it only at a
// boundary (long absence, cold start, idle dashboard), never because the user switched back to it.
// The service worker is simulated: the page sees the registration events and messages a real
// worker produces, and SKIP_WAITING hands control to the new worker as the browser would.

declare global {
  interface Window {
    __swTest: {
      deliverUpdate(): void;
      observed(): boolean;
      skipWaitingCount(): number;
    };
  }
}

async function installServiceWorkerSimulation(page: Page) {
  await page.addInitScript(() => {
    const loads = Number(sessionStorage.getItem('sw-test-loads') ?? '0') + 1;
    sessionStorage.setItem('sw-test-loads', String(loads));

    const containerListeners = new Map<string, Set<(event: Event) => void>>();
    const registrationListeners = new Map<string, Set<() => void>>();
    const emit = (listeners: Map<string, Set<(event: Event) => void>>, type: string, event: Event) => {
      for (const listener of listeners.get(type) ?? []) listener(event);
    };
    let skipWaitingCount = 0;

    const makeWorker = (version: string) => {
      const listeners = new Set<() => void>();
      const worker = {
        state: 'installing',
        addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
        removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
        postMessage(message: { type?: string }, transfer?: MessagePort[]) {
          if (message.type === 'GET_VERSION') transfer?.[0]?.postMessage({ type: 'VERSION', version });
          if (message.type !== 'SKIP_WAITING') return;
          skipWaitingCount += 1;
          setTimeout(() => {
            sessionStorage.setItem('sw-test-version', version);
            worker.state = 'activated';
            registration.waiting = null;
            container.controller = worker;
            emit(containerListeners, 'controllerchange', new Event('controllerchange'));
            emit(containerListeners, 'message', new MessageEvent('message', {
              data: { type: 'COGNIS_SW_ACTIVATED', version },
            }));
          }, 50);
        },
        setState(state: string) {
          worker.state = state;
          for (const listener of listeners) listener();
        },
      };
      return worker;
    };

    const registration = {
      installing: null as ReturnType<typeof makeWorker> | null,
      waiting: null as ReturnType<typeof makeWorker> | null,
      active: null as ReturnType<typeof makeWorker> | null,
      update: async () => undefined,
      addEventListener: (type: string, listener: () => void) => {
        if (!registrationListeners.has(type)) registrationListeners.set(type, new Set());
        registrationListeners.get(type)!.add(listener);
      },
    };
    const container = {
      controller: makeWorker(sessionStorage.getItem('sw-test-version') ?? 'v1') as unknown,
      register: async () => registration,
      getRegistration: async () => registration,
      ready: Promise.resolve(registration),
      addEventListener: (type: string, listener: (event: Event) => void) => {
        if (!containerListeners.has(type)) containerListeners.set(type, new Set());
        containerListeners.get(type)!.add(listener);
      },
      removeEventListener: (type: string, listener: (event: Event) => void) => {
        containerListeners.get(type)?.delete(listener);
      },
    };
    Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: container });

    window.__swTest = {
      deliverUpdate() {
        const worker = makeWorker(`v${loads + 1}`);
        registration.installing = worker;
        for (const listener of registrationListeners.get('updatefound') ?? []) listener();
        registration.installing = null;
        registration.waiting = worker;
        worker.setState('installed');
      },
      observed: () => registrationListeners.has('updatefound'),
      skipWaitingCount: () => skipWaitingCount,
    };
  });
}

async function installAccount(page: Page) {
  await page.route('**/api/auth/me', route => route.fulfill({
    json: { email: 'owner@cognis.test', role: 'user', name: 'Owner' },
  }));
  await page.routeWebSocket('**/api/ws', ws => {
    ws.send(JSON.stringify({ type: 'authenticated' }));
    ws.onMessage(message => {
      if (JSON.parse(String(message)).type === 'ping') ws.send(JSON.stringify({ type: 'pong' }));
    });
  });
}

function setVisibility(page: Page, state: 'hidden' | 'visible') {
  return page.evaluate((value) => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => value });
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => value === 'hidden' });
    document.dispatchEvent(new Event('visibilitychange'));
  }, state);
}

async function deliverUpdate(page: Page) {
  await expect.poll(() => page.evaluate(() => window.__swTest.observed())).toBe(true);
  await page.evaluate(() => window.__swTest.deliverUpdate());
}

/** Background the app, let the deploy arrive, stay away for `awayMs`, come back. */
async function updateArrivesWhileAway(page: Page, awayMs: number) {
  await setVisibility(page, 'hidden');
  await deliverUpdate(page);
  await page.clock.fastForward(awayMs);
  await setVisibility(page, 'visible');
}

// While the update reload is in flight there is no document to ask; count that as "not yet".
const loads = (page: Page) => page.evaluate(() => Number(sessionStorage.getItem('sw-test-loads'))).catch(() => 0);
const draftSaved = (page: Page, text: string) => page.evaluate(value => Object.keys(localStorage).some(key =>
  key.includes('cognis-chat-draft:') && localStorage.getItem(key)?.includes(value)), text);

test.beforeEach(async ({ page }) => {
  await page.clock.install();
  await installServiceWorkerSimulation(page);
  await installTaskCockpitFixture(page);
  await installAccount(page);
});

test('an update that arrives while the app is away for a minute does not reload it on return', async ({ page }) => {
  await page.goto('/chat/conv-task-chat');
  const composer = page.getByRole('textbox', { name: 'Chat message', exact: true });
  await expect(composer).toBeVisible();
  await page.mouse.click(5, 5);

  await updateArrivesWhileAway(page, 60_000);
  await page.waitForTimeout(1_500);

  expect(await page.evaluate(() => window.__swTest.skipWaitingCount())).toBe(0);
  expect(await loads(page)).toBe(1);
  await expect(composer).toBeVisible();
});

test('after 31 minutes away the update applies on return, keeping the route and saved drafts', async ({ page }) => {
  await page.goto('/chat/conv-task-chat');
  const composer = page.getByRole('textbox', { name: 'Chat message', exact: true });
  await composer.fill('Draft kept across the update.');
  await expect.poll(() => draftSaved(page, 'Draft kept across the update.')).toBe(true);
  // The user leaves the conversation for the dashboard; the draft stays saved on the device.
  await page.goto('/');
  await expect(page.locator('main')).toBeVisible();

  await updateArrivesWhileAway(page, 31 * 60_000);

  await expect.poll(() => loads(page)).toBe(3);
  await expect(page).toHaveURL(/\/$/);
  await expect(page.locator('main')).toBeVisible();
  // Exactly one reload; this also lets the reloaded app finish its own startup navigation.
  await page.waitForTimeout(3_000);
  expect(await loads(page)).toBe(3);
  await page.goto('/chat/conv-task-chat');
  await expect(composer).toHaveValue('Draft kept across the update.');
});

test('a saved draft in the open composer does not hold the update back and is there after it', async ({ page }) => {
  await page.goto('/chat/conv-task-chat');
  const composer = page.getByRole('textbox', { name: 'Chat message', exact: true });
  await composer.fill('Still writing this.');
  await expect.poll(() => draftSaved(page, 'Still writing this.')).toBe(true);

  await updateArrivesWhileAway(page, 45 * 60_000);

  await expect.poll(() => loads(page)).toBe(2);
  await expect(composer).toHaveValue('Still writing this.');
});

test('text that is saved nowhere holds the update back, even after a long absence', async ({ page }) => {
  await page.goto('/chat/conv-task-chat');
  await expect(page.getByRole('textbox', { name: 'Chat message', exact: true })).toBeVisible();
  await page.evaluate(() => {
    const field = document.body.appendChild(document.createElement('textarea'));
    field.value = 'Only on this page.';
  });

  await updateArrivesWhileAway(page, 45 * 60_000);
  await page.waitForTimeout(1_500);

  expect(await page.evaluate(() => window.__swTest.skipWaitingCount())).toBe(0);
  expect(await loads(page)).toBe(1);
});

test('an idle dashboard without a draft applies the update silently after two minutes', async ({ page }) => {
  await page.goto('/');
  await expect(page.locator('main')).toBeVisible();
  await page.mouse.click(5, 5);
  await deliverUpdate(page);

  // Advance idle time in small steps so the app's own I/O (socket pings, auth) settles between
  // them, as on a real idle page; one large jump fires the workspace-loading timeout instead.
  const idleFor = async (ms: number) => {
    for (let elapsed = 0; elapsed < ms; elapsed += 5_000) {
      await page.clock.runFor(5_000);
      await page.waitForTimeout(50);
    }
  };

  await idleFor(60_000);
  expect(await page.evaluate(() => window.__swTest.skipWaitingCount())).toBe(0);

  await idleFor(90_000);
  await expect.poll(() => loads(page)).toBe(2);
  await expect(page).toHaveURL(/\/$/);
});
