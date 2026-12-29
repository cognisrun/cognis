import { expect, test, type Page } from '@playwright/test';
import { installTaskCockpitFixture } from './task-cockpit-fixture';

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

async function openChat(page: Page) {
  await installTaskCockpitFixture(page);
  await installAccount(page);
  await page.goto('/chat/conv-task-chat');
  return page.getByRole('textbox', { name: 'Chat message', exact: true });
}

function draftSaved(page: Page, text: string) {
  return page.evaluate(value => Object.keys(localStorage).some(key =>
    key.includes('cognis-chat-draft:') && localStorage.getItem(key)?.includes(value)), text);
}

/** WebKit drops the IndexedDB connection of a suspended app: the next account check needs it and fails. */
function loseCoordinationDatabase(page: Page) {
  return page.evaluate(() => {
    const open = IDBFactory.prototype.open;
    IDBFactory.prototype.open = function (name: string, version?: number) {
      if (name !== 'cognis-profile-intent-v1') return open.call(this, name, version);
      IDBFactory.prototype.open = open;
      document.documentElement.dataset.coordinationLost = 'true';
      throw new DOMException('Connection to Indexed Database server lost.', 'UnknownError');
    };
  });
}

/** Another window of the app signs in to a different account: the shared login intent moves on
 * and the server session now belongs to that account. */
async function signInElsewhere(page: Page, email: string) {
  await page.unroute('**/api/auth/me');
  await page.route('**/api/auth/me', route => route.fulfill({ json: { email, role: 'user', name: 'Second' } }));
  await page.evaluate(async (account) => {
    const db = await new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open('cognis-profile-intent-v1', 1);
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction('profiles', 'readwrite');
      const cursor = tx.objectStore('profiles').openCursor();
      cursor.onsuccess = () => {
        const row = cursor.result;
        if (!row) return;
        row.update({ ...row.value, epoch: crypto.randomUUID(), account, blocked: false, refresh: '', revision: row.value.revision + 2 });
        row.continue();
      };
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
    db.close();
    new BroadcastChannel('cognis-scope-invalidation-v1').postMessage({ changed: true });
  }, email);
}

function leaveAndReturn(page: Page) {
  return page.evaluate(() => {
    const visibility = (state: 'hidden' | 'visible') => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => state === 'hidden' });
      document.dispatchEvent(new Event('visibilitychange'));
    };
    visibility('hidden');
    window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }));
    visibility('visible');
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
  });
}

// Coming back to the installed app, the lost connection makes the app verify the same account on
// the same server again. A conversation that stays on screen through that check keeps working: its
// input was not cancelled, so typing never ends in "The account or server changed".
test('typing in an open conversation while the app verifies the same account again keeps the screen', async ({ page }) => {
  await page.setViewportSize({ width: 1180, height: 820 });
  await installTaskCockpitFixture(page, { dashboardWorkspaceWindows: true, dashboardConversation: true });
  await installAccount(page);
  await page.goto('/');
  await page.getByTestId('dashboard-conversation-row-conv-task-chat').getByRole('button').click();
  const conversation = page.getByTestId('workspace-window-conversation:conv-task-chat');
  const composer = conversation.getByRole('textbox', { name: 'Conversation message' });
  await composer.fill('Started before leaving.');
  await expect.poll(() => draftSaved(page, 'Started before leaving.')).toBe(true);

  await loseCoordinationDatabase(page);
  await leaveAndReturn(page);
  // The account is verified again before the user goes on typing in the same window.
  await expect(page.locator('html[data-coordination-lost]')).toHaveCount(1);
  await expect(page.getByText('Loading workspace')).toHaveCount(0);
  await composer.press('End');
  await composer.pressSequentially(' Typed on return.');

  await expect(page.locator('body')).not.toContainText('could not show this screen');
  await expect(composer).toHaveValue('Started before leaving. Typed on return.');
  await expect.poll(() => draftSaved(page, 'Typed on return.')).toBe(true);
  await expect(page.getByTestId('app-render-failure')).toHaveCount(0);
});

// The same check on the chat page: the text whose save needed the lost connection stays in the
// composer and is saved, without another edit, once the account is verified again.
test('returning to the app keeps the draft that was being saved when IndexedDB was lost', async ({ page }) => {
  const composer = await openChat(page);
  await composer.fill('First line.');
  await expect.poll(() => draftSaved(page, 'First line.')).toBe(true);

  await loseCoordinationDatabase(page);
  await composer.fill('First line. Typed while leaving.');
  await leaveAndReturn(page);

  await expect(composer).toHaveValue('First line. Typed while leaving.');
  await expect.poll(() => draftSaved(page, 'First line. Typed while leaving.')).toBe(true);
  await expect(page.getByTestId('app-render-failure')).toHaveCount(0);
  await expect(page).toHaveURL(/\/chat\/conv-task-chat$/);
});

// A sign-in to a different account in another window cancels this window's work for the old
// account. The app opens the new account's home: no error screen, no error text, nothing in the address.
test('a sign-in to another account elsewhere opens that account home without an error', async ({ page }) => {
  const addresses: string[] = [];
  page.on('framenavigated', frame => { if (frame === page.mainFrame()) addresses.push(frame.url()); });
  const composer = await openChat(page);
  await composer.fill('Draft of the first account.');
  await expect.poll(() => draftSaved(page, 'Draft of the first account.')).toBe(true);

  await signInElsewhere(page, 'second@cognis.test');

  await expect(page).toHaveURL('http://127.0.0.1:4255/');
  await expect(page.getByTestId('app-render-failure')).toHaveCount(0);
  await expect(page.locator('body')).not.toContainText('account or server changed');
  await expect(page.locator('body')).not.toContainText('Draft of the first account.');
  expect(addresses.join('\n')).not.toMatch(/staledocumenterror|account%20or%20server/i);
});

// An installed iPhone app that returns to the foreground can find its IndexedDB connection gone.
// Account coordination then verifies the session again and the app re-creates its screens. A
// screen that throws while it is re-created must leave a way out, not a frozen or empty app.
test('a screen that fails while the app recovers on return offers Reload and keeps the draft', async ({ page }) => {
  const composer = await openChat(page);
  const draft = 'Keep this unsent draft across the recovery.';
  await composer.fill(draft);
  // The draft is on the device before the app goes to the background.
  await expect.poll(() => page.evaluate(text => Object.keys(localStorage).some(key =>
    key.includes('cognis-chat-draft:') && localStorage.getItem(key)?.includes(text)), draft)).toBe(true);

  await page.evaluate(() => {
    const visibility = (state: 'hidden' | 'visible') => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => state === 'hidden' });
      document.dispatchEvent(new Event('visibilitychange'));
    };
    visibility('hidden');
    window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }));
    // WebKit drops the IndexedDB connection of a suspended app.
    const open = IDBFactory.prototype.open;
    IDBFactory.prototype.open = function (name: string, version?: number) {
      if (name !== 'cognis-profile-intent-v1') return open.call(this, name, version);
      IDBFactory.prototype.open = open;
      throw new DOMException('Connection to Indexed Database server lost.', 'UnknownError');
    };
    visibility('visible');
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
  });
  // The screen stays while the account is verified again; the next screen opened during that throws.
  await page.evaluate(() => {
    const clone = Node.prototype.cloneNode;
    Node.prototype.cloneNode = function () {
      Node.prototype.cloneNode = clone;
      throw new TypeError('Simulated render failure');
    };
    const link = document.createElement('a');
    link.href = '/tasks';
    document.body.append(link);
    link.click();
  });

  const failure = page.getByTestId('app-render-failure');
  await expect(failure).toBeVisible();
  await expect(failure).toContainText('TypeError: Simulated render failure');
  await Promise.all([
    page.waitForEvent('framenavigated', { predicate: frame => frame === page.mainFrame() }),
    failure.getByRole('button', { name: 'Reload' }).click(),
  ]);
  await page.goBack();
  await expect(composer).toHaveValue(draft);
  await expect(failure).toHaveCount(0);
});

function draftKey(page: Page) {
  return page.evaluate(() => `composer-v3:cognis-chat-draft:conv-task-chat:account-v2:${
    encodeURIComponent(`${location.origin}\nowner@cognis.test`)}`);
}

function sentContents(state: Awaited<ReturnType<typeof installTaskCockpitFixture>>) {
  return state.messageRequests().map(request => request.body.content);
}

// A suspended installed app can lose its storage process: IndexedDB loses its connection and
// localStorage comes back as last written to disk, without this window's newest draft saves. The
// draft on screen is still this window's own, so it is saved and sent without a conflict, also after
// a notification tap opened another page and the chat was shown again.
test('a draft whose newest saves storage lost on return sends without a conflict', async ({ page }) => {
  const state = await installTaskCockpitFixture(page);
  await installAccount(page);
  await page.goto('/chat/conv-task-chat');
  const composer = page.getByRole('textbox', { name: 'Chat message', exact: true });
  await composer.fill('First words.');
  await expect.poll(() => draftSaved(page, 'First words.')).toBe(true);
  const key = await draftKey(page);
  const onDisk = await page.evaluate(key => localStorage.getItem(key)!, key);
  await composer.fill('First words. Typed before leaving.');
  await expect.poll(() => draftSaved(page, 'Typed before leaving.')).toBe(true);

  await page.evaluate(([key, value]) => localStorage.setItem(key, value), [key, onDisk]);
  await loseCoordinationDatabase(page);
  await leaveAndReturn(page);
  await page.evaluate(() => navigator.serviceWorker.dispatchEvent(new MessageEvent('message', {
    data: { type: 'OPEN_NOTIFICATION_TARGET', url: `${location.origin}/` },
  })));
  await expect(page).toHaveURL('http://127.0.0.1:4255/');
  await page.goBack();
  await expect(composer).toHaveValue('First words. Typed before leaving.');
  await composer.press('End');
  await composer.pressSequentially(' Back.');
  await page.getByRole('button', { name: 'Send', exact: true }).click();

  await expect.poll(() => sentContents(state)).toEqual(['First words. Typed before leaving. Back.']);
  await expect(composer).toHaveValue('');
  await expect(page.getByText(/changed in another window/)).toHaveCount(0);
});

// Another window changed the draft while this one did not hear about it (for example a page restored
// from the back-forward cache). Sending keeps the notice until the user picks a text; one tap decides
// and Send then works without a reload.
for (const [choice, sent] of [
  ['Use this text', 'Text from this window.'],
  ['Use the other', 'Text from the other window.'],
] as const) {
  test(`a draft changed in another window is sent after "${choice}"`, async ({ page, context }) => {
    const state = await installTaskCockpitFixture(page);
    await installAccount(page);
    await page.goto('/chat/conv-task-chat');
    const composer = page.getByRole('textbox', { name: 'Chat message', exact: true });
    await composer.fill('Text from this window.');
    await expect.poll(() => draftSaved(page, 'Text from this window.')).toBe(true);

    const other = await context.newPage();
    await installTaskCockpitFixture(other);
    await installAccount(other);
    await other.goto('/chat/conv-task-chat');
    const otherComposer = other.getByRole('textbox', { name: 'Chat message', exact: true });
    await expect(otherComposer).toHaveValue('Text from this window.');
    await page.evaluate(() => window.addEventListener('storage', event => event.stopImmediatePropagation(), true));
    await otherComposer.fill('Text from the other window.');
    await expect.poll(() => draftSaved(other, 'Text from the other window.')).toBe(true);
    await other.close();

    await page.bringToFront();
    await page.getByRole('button', { name: 'Send', exact: true }).click();
    const conflict = page.getByTestId('composer-draft-conflict');
    await expect(conflict).toContainText('changed in another window');
    expect(sentContents(state)).toEqual([]);

    await conflict.getByRole('button', { name: choice }).click();
    await expect(conflict).toHaveCount(0);
    await expect(composer).toHaveValue(sent);
    await page.getByRole('button', { name: 'Send', exact: true }).click();
    await expect.poll(() => sentContents(state)).toEqual([sent]);
    await expect(composer).toHaveValue('');
  });
}
