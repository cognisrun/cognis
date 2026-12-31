import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test';

const control = `http://127.0.0.1:${process.env.COGNIS_SHARED_PROJECTS_PORT ?? '8293'}`;
/** With a directory, the tests also take pictures of what they see, in light and dark. */
const pictures = process.env.COGNIS_SHARED_PROJECTS_PICTURES ?? '';
/** Is in everything on alice's instance that must not reach bob. */
const SECRET = 'PRIVATE';
interface State {
  a: string; b: string; alice: string; bob: string; dora: string; password: string; project: string; shared_project: string;
  chat: string; task: string; hostile_chat: string; hostile_task: string; dora_agent: string; board: string;
}

async function ask<T>(path: string, method = 'GET'): Promise<T> {
  const response = await fetch(`${control}${path}`, { method });
  expect(response.ok, `${method} ${path}`).toBe(true);
  return response.json() as Promise<T>;
}

/** Somebody's browser, every address that it asked for, and every answer that was refused. */
async function signIn(browser: Browser, person: 'alice' | 'bob' | 'dora'): Promise<{
  state: State; home: string; context: BrowserContext; page: Page; asked: string[]; refused: string[];
}> {
  const state = await ask<State>('/state');
  const home = person === 'bob' ? state.b : state.a;
  const context = await browser.newContext({ ...test.info().project.use, ignoreHTTPSErrors: true, serviceWorkers: 'block' });
  const signedIn = await context.request.post(`${home}/api/auth/login`, { data: { email: `${person}@example.com`, password: state.password } });
  expect(signedIn.ok(), await signedIn.text()).toBe(true);
  await context.request.put(`${home}/api/v1/onboarding`, { data: { status: 'dismissed' } });
  // The prompt for browser notifications would cover a part of every picture.
  await context.addInitScript(() => localStorage.setItem('cognis_web_push_prompt_dismissed', 'true'));
  const page = await context.newPage();
  const asked: string[] = [];
  const refused: string[] = [];
  context.on('request', request => asked.push(request.url()));
  page.on('response', response => {
    if (response.status() >= 400 && response.url().includes('/api/')) refused.push(`${response.status()} ${response.request().method()} ${new URL(response.url()).pathname}`);
  });
  return { state, home, context, page, asked, refused };
}

async function picture(page: Page, name: string): Promise<void> {
  // Nothing may stick out at the side.
  const [content, width] = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
  expect(content, name).toBeLessThanOrEqual(width);
  if (!pictures) return;
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
    await page.waitForTimeout(400);
    await page.screenshot({ path: `${pictures}/${name}-${test.info().project.name}-${scheme}.png` });
  }
  await page.emulateMedia({ colorScheme: 'light' });
}

function tab(page: Page, name: string) {
  return page.getByRole('tab', { name, exact: true });
}

test.beforeEach(async () => {
  // Whatever a test that failed before this one left behind.
  await ask('/do/restore', 'POST');
});

test('a project of another instance looks like a project here', async ({ browser }) => {
  const { state, home, context, page, asked, refused } = await signIn(browser, 'bob');
  await page.goto(`${home}/projects?view=all`);
  const card = page.getByRole('link', { name: 'Garden', exact: true });
  await expect(card).toBeVisible();
  await expect(page.getByTestId('project-instance')).toContainText('a.example.org');
  await picture(page, '1-projects');

  await card.click();
  const project = page.getByTestId('shared-project');
  await expect(project.getByRole('heading', { name: 'Garden' })).toBeVisible();
  await expect(page.getByTestId('project-role')).toHaveText('Member');
  await expect(project.getByTestId('project-instance').first()).toContainText('a.example.org');
  await expect(tab(page, 'Conversations')).toBeVisible();
  await expect(tab(page, 'Documents')).toBeVisible();
  // What stays with the other instance has no tab.
  for (const name of ['Schedules', 'Resources', 'Knowledge', 'Apps', 'Skills', 'Settings', 'Usage', 'Sharing']) await expect(tab(page, name)).toHaveCount(0);
  await expect(project.getByText('Order seeds').first()).toBeVisible();
  await picture(page, '2-project');

  await tab(page, 'Members').click();
  await expect(page.getByTestId('shared-project-people')).toContainText(state.dora);
  await picture(page, '3-members');

  // A chat of somebody else, which is new to him until he saw it.
  await tab(page, 'Conversations').click();
  const chats = page.getByTestId('shared-project-chats');
  const planting = chats.getByRole('link', { name: /Planting/ });
  await expect(planting).toContainText('Read-only');
  await planting.click();
  const chat = page.getByTestId('shared-project-chat');
  await expect(chat).toContainText('When do we plant the beans?');
  await expect(chat).toContainText('In the middle of May.');
  await expect(chat.getByTestId('shared-conversation-banner')).toContainText('Read-only');
  await expect(page.getByRole('textbox', { name: /message/i })).toHaveCount(0);
  await picture(page, '4-chat');
  await chat.getByRole('link', { name: /Conversations/ }).click();
  await expect(planting).toBeVisible();
  await expect(planting.getByTestId('shared-chat-unread')).toHaveCount(0);

  await tab(page, 'Tasks').click();
  await page.getByTestId('shared-project-tasks').getByRole('link', { name: /Order seeds/ }).click();
  const task = page.getByTestId('shared-project-task');
  await expect(task).toContainText('Done: Order seeds');
  await expect(task).toContainText('Do this: Order seeds');
  await picture(page, '5-task');
  await task.getByRole('link', { name: /Result of Order seeds/ }).click();
  await expect(page.getByText('About Result of Order seeds')).toBeVisible();

  // The dock names the instance too. The Rich viewer rewrites its own history entry once it is ready, and
  // WebKit then drops a navigation that began just before.
  await expect(async () => { await page.goto(home); }).toPass({ timeout: 30_000 });
  if (test.info().project.name.endsWith('1440')) {
    // A phone has no dock until it is swiped up.
    await expect(page.locator(`[data-testid="workspace-dock-project-${state.shared_project}"]`)).toHaveAttribute('aria-label', /Garden · a\.example\.org/);
  }
  await picture(page, '6-dashboard');

  expect(asked.filter(url => !url.startsWith(home) && !url.startsWith('data:') && !url.startsWith('blob:'))).toEqual([]);
  // The reader of shared documents asks for the runs of every one, also when the person may not run anything.
  expect(refused.filter(line => line.includes('/federation/') && !(line.startsWith('403 ') && line.endsWith('/document/action-runs')))).toEqual([]);
  await context.close();
});

test('the owner sees who is elsewhere, which looks like the list of people here', async ({ browser }) => {
  const { state, home, context, page } = await signIn(browser, 'alice');
  await page.goto(`${home}/projects/${state.project}?tab=sharing`);
  const member = page.getByTestId('remote-member');
  await expect(member).toContainText('Bob Example');
  await expect(member).toContainText(state.bob.split('@')[2]);
  await expect(member.getByRole('combobox')).toHaveValue('member');
  await expect(member.getByRole('option', { name: 'Manager' })).toHaveCount(0);
  await member.scrollIntoViewIfNeeded();
  await picture(page, '7-people');
  await context.close();

  // Dora decides about her own agent, in the project and on the agent's page.
  const dora = await signIn(browser, 'dora');
  await dora.page.goto(`${home}/projects/${state.project}?tab=agents`);
  const consent = dora.page.getByRole('checkbox', { name: 'Also members on other Cognis instances' });
  await expect(consent).not.toBeChecked();
  await picture(dora.page, '8-consent');
  await consent.click();
  await expect(dora.page.getByRole('dialog')).toContainText('at your expense');
  await dora.page.getByRole('button', { name: 'Allow' }).click();
  await expect(consent).toBeChecked();
  await consent.click();
  await expect(consent).not.toBeChecked();
  await dora.context.close();
});

test('an open project follows what happens on the other instance', async ({ browser }) => {
  const { state, home, context, page } = await signIn(browser, 'bob');
  await page.goto(`${home}/projects/${state.shared_project}?tab=conversations&chat=${state.chat}`);
  const chat = page.getByTestId('shared-project-chat');
  await expect(chat).toContainText('When do we plant the beans?');
  await ask('/do/write', 'POST');
  await expect(chat).toContainText('And the tomatoes?', { timeout: 30_000 });
  await expect(chat).toContainText('before the sun');

  // It goes from the screen when its author makes it private.
  await ask('/do/hide-chat', 'POST');
  await expect(chat).not.toContainText('When do we plant the beans?', { timeout: 30_000 });
  await expect(page.getByTestId('shared-project-problem')).toContainText('This conversation is not available');
  await ask('/do/show-chat', 'POST');
  await expect(chat).toContainText('When do we plant the beans?', { timeout: 30_000 });

  await page.goto(`${home}/projects/${state.shared_project}?tab=conversations`);
  await ask('/do/new-chat', 'POST');
  const watering = page.getByTestId('shared-project-chats').getByRole('link', { name: /Watering/ });
  await expect(watering.first()).toBeVisible({ timeout: 30_000 });
  await expect(watering.first().getByTestId('shared-chat-unread')).toHaveCount(1);

  await expect(tab(page, 'Agents')).toBeVisible();
  await ask('/do/viewer', 'POST');
  await expect(page.getByTestId('project-role')).toHaveText('Viewer', { timeout: 30_000 });
  await expect(tab(page, 'Agents')).toHaveCount(0);
  await ask('/do/member', 'POST');
  await expect(tab(page, 'Agents')).toBeVisible({ timeout: 30_000 });

  // What is on the screen stays while the other instance is away, and goes with the access.
  await ask('/do/pause', 'POST');
  const silent = page.getByText(/No answer from a\.example\.org/);
  await expect(async () => {
    // The person comes back to the window.
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect(silent).toBeVisible({ timeout: 2_000 });
  }).toPass({ timeout: 60_000 });
  await expect(watering.first()).toBeVisible();
  await ask('/do/resume', 'POST');
  await page.getByRole('button', { name: 'Try again' }).first().click();
  await expect(silent).toHaveCount(0, { timeout: 30_000 });
  // After an outage a page listens again within 5 minutes. One that is opened now does so at once.
  await page.reload();
  await expect(watering.first()).toBeVisible();
  await ask('/do/remove', 'POST');
  await expect(page.getByTestId('shared-project-problem')).toContainText('No longer shared', { timeout: 60_000 });
  await expect(page.getByText('Watering')).toHaveCount(0);
  await context.close();
});

test('a member chats with an agent of the project and decides who sees it', async ({ browser }) => {
  const { state, home, context, page, refused } = await signIn(browser, 'bob');
  await page.goto(`${home}/projects/${state.shared_project}`);
  await page.getByRole('button', { name: 'New chat in project' }).click();
  await page.waitForURL(/\/chat\/conv_/);
  await page.getByRole('textbox', { name: /message/i }).last().fill('Shall I water the beans?');
  await page.getByRole('button', { name: /^(?:Send|Queue message|Start conversation)$/ }).last().click();
  await expect(page.locator('[data-foreign-instance]').filter({ hasText: 'before the sun' })).toBeVisible({ timeout: 40_000 });
  await page.getByTestId('chat-header-info').click();
  await expect(page.getByTestId('conversation-sidebar-metadata')).toContainText('a.example.org');
  await picture(page, '9-own-chat');
  const shared = page.getByTestId('conversation-visibility-project');
  await expect(shared).toBeVisible();
  await shared.click();
  await expect(page.getByTestId('conversation-visibility-private')).toBeVisible();

  // His own chat opens where he can go on.
  await page.goto(`${home}/projects/${state.shared_project}?tab=conversations`);
  const mine = page.getByTestId('shared-project-chats').getByRole('link', { name: /^.*You with Alice's gardener/ }).first();
  await expect(mine).toContainText('Private');
  await mine.click();
  await page.waitForURL(/\/chat\/conv_/);
  await expect(page.getByRole('textbox', { name: /message/i }).last()).toBeEditable();
  expect(refused).toEqual([]);
  await context.close();
});

test('a document of a project has its private notes, its discussions and its history', async ({ browser }) => {
  await ask('/do/new-board', 'POST');
  const [bob, dora] = [await signIn(browser, 'bob'), await signIn(browser, 'dora')];
  const { state } = bob;
  const document = `${bob.home}/library/shared/${state.shared_project}-${state.board}`;
  await Promise.all([bob.page.goto(document), dora.page.goto(`${dora.home}/library/deliverable/${state.board}`)]);
  const notes = (page: Page) => page.getByTestId('item-notes');
  for (const { page } of [bob, dora]) await page.getByText('Mend the roof').first().click();

  // Each one hears of the other's note while the item is open, and learns who wrote it.
  await ask('/do/note', 'POST');
  await expect(notes(bob.page)).toContainText('The neighbour has a ladder', { timeout: 30_000 });
  await expect(notes(bob.page)).toContainText(`Dora Example ${state.dora}`);
  await notes(bob.page).getByRole('textbox', { name: 'Write a private note' }).fill('I have one too');
  await notes(bob.page).getByRole('button', { name: 'Save' }).click();
  await expect(notes(bob.page)).toContainText('I have one too');
  await expect(notes(bob.page).getByRole('button', { name: 'Edit note' })).toHaveCount(1);
  await expect(notes(dora.page)).toContainText(`Bob Example ${state.bob}`, { timeout: 30_000 });
  await expect(notes(bob.page)).not.toContainText('@example.com');
  await picture(bob.page, '11-private-notes');
  for (const { page } of [bob, dora]) await page.keyboard.press('Escape');

  // One discussion, with the same Reply on both sides.
  const comments = (page: Page) => page.getByRole('button', { name: /^(?:Comments|Show comments)/ }).first();
  const reply = async (page: Page, body: string) => {
    await page.getByRole('button', { name: 'Reply', exact: true }).click();
    await page.getByPlaceholder('Reply…').fill(body);
    await page.getByRole('button', { name: 'Reply', exact: true }).click();
    await expect(page.getByPlaceholder('Reply…')).toHaveCount(0);
  };
  await comments(bob.page).click();
  await bob.page.getByRole('button', { name: 'Comment on document' }).click();
  await bob.page.getByRole('textbox').last().fill('Who pays for the tiles?');
  await bob.page.getByRole('button', { name: /^(?:Send|Save)/ }).last().click();
  await comments(dora.page).click();
  await expect(dora.page.getByText('Who pays for the tiles?').first()).toBeVisible({ timeout: 30_000 });
  await reply(dora.page, 'Alice does.');
  await expect(bob.page.getByText('Alice does.').first()).toBeVisible({ timeout: 30_000 });
  await reply(bob.page, 'Then I bring the nails.');
  await expect(dora.page.getByText('Then I bring the nails.').first()).toBeVisible({ timeout: 30_000 });

  // A new revision comes by itself, and the one before is in the history of both.
  const added = 'The roof comes first.';
  for (const { page } of [bob, dora]) await expect(page.getByText(added)).toHaveCount(0);
  await ask('/do/revise-board', 'POST');
  for (const [page, name] of [[bob.page, 'shared-revision'], [dora.page, 'deliverable-revision']] as const) {
    await expect(page.getByText(added).first()).toBeVisible({ timeout: 30_000 });
    await page.locator('summary[aria-label="More document actions"]:visible').first().click();
    await page.getByTestId(`${name}-toggle`).first().click();
    await page.getByTestId(`${name}-option`).filter({ hasText: 'Revision 1' }).first().click();
    await expect(page.getByText(added)).toHaveCount(0, { timeout: 30_000 });
    await expect(page.getByText('Mend the roof').first()).toBeVisible();
  }
  await expect(bob.page).toHaveURL(/\?revision=dlv_/);
  await picture(bob.page, '12-older-revision');
  for (const { context } of [bob, dora]) await context.close();
});

test('a chat that nobody confirmed as hidden is deleted only on request', async ({ browser }) => {
  const { state, home, context, page } = await signIn(browser, 'bob');
  const question = `Is it time for the ${test.info().project.name} harvest?`;
  await page.goto(`${home}/projects/${state.shared_project}`);
  await page.getByRole('button', { name: 'New chat in project' }).click();
  await page.waitForURL(/\/chat\/conv_/);
  await page.getByRole('textbox', { name: /message/i }).last().fill(question);
  await page.getByRole('button', { name: /^(?:Send|Queue message|Start conversation)$/ }).last().click();
  await expect(page.locator('[data-foreign-instance]').filter({ hasText: 'before the sun' })).toBeVisible({ timeout: 40_000 });
  const chat = page.url();
  await page.getByTestId('chat-header-info').click();
  await page.getByRole('tab', { name: 'Session', exact: true }).click();

  await ask('/do/pause', 'POST');
  const dialog = page.getByRole('dialog', { name: 'Delete it only here?' });
  const askToDelete = async () => {
    await page.getByRole('button', { name: 'Delete', exact: true }).click();
    await page.getByRole('button', { name: 'Delete conversation', exact: true }).click();
    await expect(dialog).toContainText('others in the project may go on reading it', { timeout: 40_000 });
  };
  await askToDelete();
  await picture(page, '10-delete-only-here');
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await expect(dialog).toHaveCount(0);
  expect(page.url()).toBe(chat);
  const path = `${home}/api/v1/conversations/${new URL(chat).pathname.split('/').pop()}`;
  expect((await context.request.get(path)).status()).toBe(200);

  // The other instance is back when he agrees. Only his side changes.
  await askToDelete();
  await ask('/do/resume', 'POST');
  await dialog.getByRole('button', { name: 'Delete only here' }).click();
  await page.waitForURL(url => url.href !== chat);
  expect((await context.request.get(path)).status()).toBe(404);
  await context.close();
  const alice = await signIn(browser, 'alice');
  const listed = await alice.context.request.get(`${alice.home}/api/v1/projects/${state.project}/conversations`);
  expect(await listed.text()).toContain(question);
  await alice.context.close();
});

test('hostile content of a project reaches nobody and runs nothing', async ({ browser }) => {
  const { state, home, context, page, asked } = await signIn(browser, 'bob');
  await ask('/contacts');
  for (const place of [`tab=conversations`, `chat=${state.hostile_chat}`, `tab=tasks`, `task=${state.hostile_task}`]) {
    await page.goto(`${home}/projects/${state.shared_project}?${place}`);
    await expect(page.getByText(/weeds/i).first()).toBeVisible();
    if (/^(chat|task)=/.test(place)) await expect(page.getByText('The harmless part is shown.').first()).toBeVisible();
    await page.waitForTimeout(1_500);
    expect(await page.evaluate(() => (window as unknown as { pwned?: number }).pwned)).toBeUndefined();
    expect(await page.content()).not.toContain(SECRET);
  }
  expect(await ask<string[]>('/contacts')).toEqual([]);
  expect(asked.filter(url => !url.startsWith(home) && !url.startsWith('data:') && !url.startsWith('blob:'))).toEqual([]);
  await context.close();
});
