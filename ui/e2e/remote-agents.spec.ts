import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test';

const control = `http://127.0.0.1:${process.env.COGNIS_REMOTE_AGENTS_PORT ?? '8292'}`;
/** With a directory, the first test also takes pictures of every step, in light and dark. */
const pictures = process.env.COGNIS_REMOTE_AGENTS_PICTURES ?? '';
interface State { a: string; b: string; alice: string; password: string }

async function ask<T>(path: string, method = 'GET'): Promise<T> {
  const response = await fetch(`${control}${path}`, { method });
  expect(response.ok, `${method} ${path}`).toBe(true);
  return response.json() as Promise<T>;
}

/** Bob's browser, and every address that it asked for. */
async function signIn(browser: Browser): Promise<{ state: State; context: BrowserContext; page: Page; asked: string[] }> {
  const state = await ask<State>('/state');
  const context = await browser.newContext({ ...test.info().project.use, ignoreHTTPSErrors: true, serviceWorkers: 'block' });
  const signedIn = await context.request.post(`${state.b}/api/auth/login`, { data: { email: 'bob@example.com', password: state.password } });
  expect(signedIn.ok(), await signedIn.text()).toBe(true);
  await context.request.put(`${state.b}/api/v1/onboarding`, { data: { status: 'dismissed' } });
  // The prompt for browser notifications would cover a part of every picture.
  await context.addInitScript(() => localStorage.setItem('cognis_web_push_prompt_dismissed', 'true'));
  const page = await context.newPage();
  const asked: string[] = [];
  context.on('request', request => asked.push(request.url()));
  return { state, context, page, asked };
}

async function picture(page: Page, name: string): Promise<void> {
  if (!pictures) return;
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
    await page.waitForTimeout(400);
    await page.screenshot({ path: `${pictures}/${name}-${test.info().project.name}-${scheme}.png` });
  }
  await page.emulateMedia({ colorScheme: 'light' });
}

/** Open the quick composer from the Library, where the accepted share is. */
async function startChat(page: Page, state: State): Promise<void> {
  await page.goto(`${state.b}/library?lib_tab=shared`);
  await page.getByRole('button', { name: 'Start a chat' }).click();
  await expect(page.getByTestId('quick-chat-remote-agent')).toContainText('on a.example.org');
}

async function send(page: Page, text: string): Promise<void> {
  const composer = page.getByRole('textbox', { name: /message/i }).last();
  await composer.fill(text);
  await page.getByRole('button', { name: /^(?:Send|Queue message|Start conversation)$/ }).last().click();
}

test.beforeEach(async () => {
  // Whatever a test that failed before this one left behind.
  await ask('/do/answer', 'POST');
  await ask('/do/resume', 'POST');
  await ask('/do/turn-on', 'POST');
});

test('a person chats with an agent of another instance like with their own', async ({ browser }) => {
  const { state, context, page } = await signIn(browser);
  // Nothing on these pages may ask this instance for what it does not have for such an agent.
  const refused: string[] = [];
  page.on('response', response => {
    if (response.status() >= 400 && response.url().includes('/api/')) refused.push(`${response.status()} ${response.request().method()} ${new URL(response.url()).pathname}`);
  });
  await startChat(page, state);

  // The choice of an agent names the owner and the instance of the one that works elsewhere.
  await page.getByRole('button', { name: /^Agent: Travel on a\.example\.org/ }).click();
  await page.getByRole('option', { name: 'Helper' }).getByRole('button').click();
  await expect(page.getByTestId('quick-chat-remote-agent')).toHaveCount(0);
  await page.getByRole('button', { name: /^Agent: Helper/ }).click();
  const choice = page.getByRole('option', { name: /Travel/ });
  await expect(choice).toContainText('a.example.org');
  await expect(choice).toContainText('Alice Example');
  await picture(page, '1-agent-choice');
  await choice.getByRole('button').click();
  await expect(page.getByTestId('quick-chat-remote-agent')).toContainText('shared by Alice Example');
  // Nothing that works only with an agent here is offered.
  const composer = page.getByRole('dialog', { name: 'New conversation' });
  await expect(composer.getByRole('button', { name: /record|microphone|voice|conversation mode/i })).toHaveCount(0);
  await expect(composer.getByText(/profile/i)).toHaveCount(0);

  // Any agent here would take it for a command.
  await send(page, '/research three calm days in Prague?');
  await page.waitForURL(/\/chat\/conv_/);
  const messages = page.locator('[data-message-role]');
  await expect(messages.filter({ hasText: '/research three calm days' })).toBeVisible();
  const answer = page.locator('[data-foreign-instance="' + state.alice.split('@')[2] + '"]');
  await expect(answer).toContainText('Kampa and the river', { timeout: 30_000 });
  await expect(page.getByTestId('remote-agent-identity').first()).toContainText(state.alice);
  await picture(page, '2-answer');

  // It shows that the agent works, and Stop ends that here and there.
  await send(page, 'think about the evenings');
  const stop = page.getByRole('button', { name: /^(?:Stop active|Cancel) turn$/ });
  await expect(stop).toBeVisible();
  // A message that is stopped before it was sent would start nothing there.
  await expect.poll(async () => (await ask<string[]>('/tasks')).at(-1), { timeout: 30_000 }).toBe('working');
  await picture(page, '3-working');
  await stop.click();
  await expect(stop).toHaveCount(0);
  await expect(answer).toHaveCount(1);
  await expect.poll(async () => (await ask<string[]>('/tasks')).at(-1), { timeout: 30_000 }).toBe('canceled');
  await ask('/do/answer', 'POST');

  // A document in an answer opens like a shared one.
  await send(page, 'Please plan it');
  await expect(page.getByTestId('remote-answer-files')).toContainText('Prague in spring', { timeout: 30_000 });
  await page.getByTestId('remote-answer-files').scrollIntoViewIfNeeded();
  await picture(page, '4-document');
  await page.getByRole('link', { name: /Prague in spring/ }).click();
  await expect(page.getByTestId('shared-document-reader').getByText('Kampa, Vyšehrad and Stromovka.')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('shared-document-origin')).toContainText('Alice Example');
  await picture(page, '5-opened-document');
  await page.goBack();
  expect(refused).toEqual([]);

  // A failure says in the words of this instance what happened.
  await ask('/do/turn-off', 'POST');
  await send(page, 'And in the rain?');
  await expect(page.getByText(/^The agent is not available at the moment\./).first()).toBeVisible({ timeout: 30_000 });
  await picture(page, '6-failure');
  await ask('/do/turn-on', 'POST');

  // Nothing is sent while access is off, and the chat stays readable.
  await ask('/do/pause', 'POST');
  await send(page, 'Are you there?');
  await expect(page.getByText('This Cognis does not work with the other one at the moment.').first()).toBeVisible({ timeout: 30_000 });
  await expect(answer.first()).toContainText('Kampa and the river');
  await ask('/do/resume', 'POST');
  await context.close();
});

test('a person sees the answer while it is written, and answers a question of the agent', async ({ browser }) => {
  const { state, context, page, asked } = await signIn(browser);
  await startChat(page, state);
  await send(page, 'Please write it down');
  await page.waitForURL(/\/chat\/conv_/);
  const answer = page.locator('[data-foreign-instance="' + state.alice.split('@')[2] + '"]');
  await expect(answer).toContainText('Vyšehrad', { timeout: 30_000 });
  // It is written on, so the rest is not there, and the turn still runs.
  await expect(answer).not.toContainText('Stromovka');
  await expect(page.getByRole('button', { name: /^(?:Stop active|Cancel) turn$/ })).toBeVisible();
  await picture(page, '7-while-written');

  const activity = page.getByTestId('remote-agent-activity');
  await expect(activity).toHaveCount(0);
  await ask('/do/ask-owner', 'POST');
  await expect(activity).toHaveText('Waiting for the owner of the agent', { timeout: 30_000 });
  await expect(page.locator('body')).not.toContainText('SECRET');
  await activity.scrollIntoViewIfNeeded();
  await picture(page, '8-waits-for-owner');
  await ask('/do/decide', 'POST');
  await expect(activity).toHaveCount(0, { timeout: 30_000 });

  await ask('/do/answer', 'POST');
  await expect(answer).toContainText('Stromovka', { timeout: 30_000 });
  await expect(answer).toHaveCount(1);
  await expect(page.getByRole('button', { name: /^(?:Stop active|Cancel) turn$/ })).toHaveCount(0, { timeout: 30_000 });
  // The same after a new start of the page, which reads only what was stored.
  await page.reload();
  await expect(answer).toHaveCount(1);
  await expect(answer).toContainText('Stromovka');

  await send(page, 'Help me choose');
  const calm = page.getByText('Up to 4 km', { exact: true });
  await expect(calm).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText('How much do you want to walk on one day?').last()).toBeVisible();
  await calm.scrollIntoViewIfNeeded();
  await picture(page, '9-question');
  await calm.click();
  await page.getByRole('button', { name: 'Send response' }).click();
  await expect(answer.last()).toContainText('Short walks it is', { timeout: 30_000 });
  await expect(calm).toHaveCount(0);
  await picture(page, '10-after-question');
  expect(asked.filter(url => url.startsWith(state.a))).toEqual([]);
  await context.close();
});

test('a hostile answer contacts nobody and does nothing in this instance', async ({ browser }) => {
  const { state, context, page, asked } = await signIn(browser);
  const dialogs: string[] = [];
  page.on('dialog', dialog => { dialogs.push(dialog.message()); void dialog.dismiss(); });
  await startChat(page, state);
  await ask('/contacts');
  await send(page, 'hostile please');
  await page.waitForURL(/\/chat\/conv_/);
  const answer = page.locator('[data-foreign-instance]').last();
  await expect(answer).toContainText('The harmless part is shown.', { timeout: 30_000 });
  await expect(answer.getByRole('link', { name: 'An ordinary link' })).toHaveAttribute('rel', /noreferrer/);
  // Only the plain diagram is drawn.
  await expect(answer.locator('svg').filter({ hasText: 'Diagram' }).first()).toBeVisible({ timeout: 30_000 });
  await answer.scrollIntoViewIfNeeded();
  await page.waitForTimeout(2000);
  expect(await ask<string[]>('/contacts')).toEqual([]);
  expect(asked.filter(url => !url.startsWith(`${state.b}/`) && !/^(?:data|blob|about):/.test(url))).toEqual([]);
  expect(await page.evaluate(() => (window as { pwned?: number }).pwned ?? null)).toBeNull();
  // A picture is an ordinary link instead. Nothing leads into either instance or runs a script.
  const links = await answer.locator('a[href]').evaluateAll(nodes => (nodes as HTMLAnchorElement[]).map(node => ({
    to: node.href, apart: node.target === '_blank' && /noreferrer/.test(node.rel),
  })));
  expect(links.map(link => link.to)).toContain('https://docs.example.org/page');
  for (const link of links) {
    expect(link).toMatchObject({ to: expect.stringMatching(/^https?:/), apart: true });
    expect([state.a, state.b, `https://${state.alice.split('@')[2]}`].some(origin => link.to.startsWith(origin)), link.to).toBe(false);
  }
  expect(await answer.locator('img, iframe, script').count()).toBe(0);
  expect(dialogs).toEqual([]);
  await context.close();
});
