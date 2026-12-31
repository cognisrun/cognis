import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test';

const control = `http://127.0.0.1:${process.env.COGNIS_EXTERNAL_AGENTS_PORT ?? '8293'}`;
/** With a directory, the tests also take pictures of every step, in light and dark. */
const pictures = process.env.COGNIS_EXTERNAL_AGENTS_PICTURES ?? '';
interface State { a: string; card: string; host: string; password: string }
interface Used { status: number; name?: string; said?: string[] }

async function ask<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch(`${control}${path}`, {
    method, ...(body ? { body: JSON.stringify(body), headers: { 'content-type': 'application/json' } } : {}),
  });
  expect(response.ok, `${method} ${path}`).toBe(true);
  return response.json() as Promise<T>;
}

/** Alice's browser, and every address that it asked for. */
async function signIn(browser: Browser): Promise<{ state: State; context: BrowserContext; page: Page; asked: string[] }> {
  const state = await ask<State>('/state');
  const context = await browser.newContext({ ...test.info().project.use, ignoreHTTPSErrors: true, serviceWorkers: 'block' });
  const signedIn = await context.request.post(`${state.a}/api/auth/login`, { data: { email: 'alice@example.com', password: state.password } });
  expect(signedIn.ok(), await signedIn.text()).toBe(true);
  await context.request.put(`${state.a}/api/v1/onboarding`, { data: { status: 'dismissed' } });
  await context.addInitScript(() => localStorage.setItem('cognis_web_push_prompt_dismissed', 'true'));
  // Whatever a test before this one left behind.
  const { agents } = await (await context.request.get(`${state.a}/api/v1/external-agents`)).json() as { agents: { external_agent_id: string }[] };
  for (const agent of agents) await context.request.delete(`${state.a}/api/v1/external-agents/${agent.external_agent_id}`);
  const { keys } = await (await context.request.get(`${state.a}/api/v1/agents/gardener/access-keys`)).json() as { keys: { access_key_id: string }[] };
  for (const key of keys) await context.request.delete(`${state.a}/api/v1/agents/gardener/access-keys/${key.access_key_id}`);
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

async function send(page: Page, text: string): Promise<void> {
  await page.getByRole('textbox', { name: /message/i }).last().fill(text);
  await page.getByRole('button', { name: /^(?:Send|Queue message|Start conversation)$/ }).last().click();
}

/** Nothing here is wider than the page. */
async function expectNoSideScroll(page: Page): Promise<void> {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
}

test.beforeEach(async () => {
  await ask('/do/answer', 'POST');
  await ask('/do/honest-card', 'POST');
});

test('a person adds an external agent and chats with it', async ({ browser }) => {
  const { state, context, page, asked } = await signIn(browser);
  await page.goto(`${state.a}/agents`);
  const section = page.getByTestId('external-agents');
  await expect(section.getByText('No external agents.')).toBeVisible();
  await section.getByRole('button', { name: 'Add external agent' }).click();
  const dialog = page.getByRole('dialog', { name: 'Add an external agent' });
  await dialog.getByLabel('Address of its Agent Card').fill(`https://${state.host}`);
  await picture(page, '1-address');
  await dialog.getByRole('button', { name: 'Continue' }).click();

  // What the card says, who gets the messages, and where the credential goes.
  await expect(dialog.getByText('Timetable', { exact: true })).toBeVisible();
  await expect(dialog.getByText(state.host).first()).toBeVisible();
  await expect(dialog.getByText('Finds connections and seats.')).toBeVisible();
  await expect(dialog.getByText(`Sent to ${state.host} only.`)).toBeVisible();
  const add = dialog.getByRole('button', { name: 'Add agent' });
  await expect(add).toBeDisabled();
  await dialog.getByRole('button', { name: 'Choose the value of token' }).click();
  await picture(page, '2-credential-choice');
  await page.getByText('Timetable token').first().click();
  await page.getByRole('button', { name: 'Use', exact: true }).click();
  await expect(add).toBeEnabled();
  await picture(page, '3-preview');
  await expectNoSideScroll(page);
  await add.click();
  await expect(dialog).toHaveCount(0);
  const row = section.locator('[data-external-agent]');
  await expect(row).toContainText('Timetable');
  await expect(row).toContainText(state.host);
  await picture(page, '4-added');

  await row.getByRole('button', { name: 'Start a chat with Timetable' }).click();
  await expect(page.getByTestId('quick-chat-remote-agent')).toHaveText(`External agent on ${state.host}`);
  await send(page, 'When do trains go to the coast? Please write it down.');
  await page.waitForURL(/\/chat\/conv_/);
  const answer = page.locator(`[data-foreign-instance="${state.host}"]`);
  await expect(answer).toContainText('08:12', { timeout: 30_000 });
  await expect(answer).not.toContainText('It is direct');
  await expect(page.getByTestId('remote-agent-identity').first()).toContainText(state.host);
  await picture(page, '5-while-written');
  await ask('/do/answer', 'POST');
  await expect(answer).toContainText('It is direct', { timeout: 30_000 });
  await expect(answer).toHaveCount(1);
  await picture(page, '6-answer');

  // A question in plain words gets a plain answer.
  await send(page, 'Get me a ticket');
  await expect(page.getByText('Which class do you want, and do you want a seat by the window?').last()).toBeVisible({ timeout: 30_000 });
  await picture(page, '7-question');
  const field = page.getByRole('textbox', { name: /answer|response|which class/i }).first();
  await field.fill('Second class');
  await page.getByRole('button', { name: 'Send response' }).click();
  await expect(answer.last()).toContainText('Your seat is booked: Second class', { timeout: 30_000 });

  // A file opens here. One at another address is only named, and nobody asked for it.
  await ask('/contacts');
  await send(page, 'Give me the list');
  const files = page.getByTestId('remote-answer-files');
  await expect(files).toContainText('trains.csv', { timeout: 30_000 });
  await files.scrollIntoViewIfNeeded();
  await picture(page, '8-file');
  await files.getByRole('link', { name: /trains\.csv/ }).click();
  await expect(page.getByTestId('shared-document-reader')).toContainText('11:40', { timeout: 30_000 });
  await page.goBack();
  expect(await ask<string[]>('/contacts')).toEqual([]);

  // Another way in than the one that was agreed to waits for the person.
  await ask('/do/other-card', 'POST');
  await page.goto(`${state.a}/agents`);
  await row.getByRole('button', { name: 'Details of Timetable' }).click();
  const details = page.getByRole('dialog', { name: 'Timetable' });
  await details.getByRole('button', { name: 'Refresh' }).click();
  await expect(details.getByTestId('external-agent-problem')).toContainText('did not confirm');
  await expect(details.getByText('API key (X-Timetable-Key)')).toBeVisible();
  await picture(page, '9-review');
  // The page never asked anybody but its own instance.
  expect(asked.filter(url => !url.startsWith(`${state.a}/`) && !/^(?:data|blob|about):/.test(url))).toEqual([]);
  await context.close();
});

test('a person gives a program an access key and takes it back', async ({ browser }) => {
  const { state, context, page } = await signIn(browser);
  await page.goto(`${state.a}/agents/gardener`);
  await page.getByRole('tab', { name: 'Collaboration' }).or(page.getByRole('button', { name: 'Collaboration' })).first().click();
  const section = page.getByTestId('access-keys');
  await expect(section.getByText('No program has a key for this agent.')).toBeVisible();
  await section.getByRole('button', { name: 'New key' }).click();
  const dialog = page.getByRole('dialog', { name: 'New access key' });
  await dialog.getByLabel('Program that gets the key').fill('Trip planner');
  await dialog.getByLabel(/Address of the program/).fill('https://planner.example.com');
  await picture(page, '10-new-key');
  await expectNoSideScroll(page);
  await dialog.getByRole('button', { name: 'Issue key' }).click();
  const shown = page.getByRole('dialog', { name: 'Key for Trip planner' });
  const key = (await shown.getByTestId('access-key-secret').textContent()) ?? '';
  expect(key).toMatch(/^cak_[0-9a-f]{32}_[A-Za-z0-9_-]{43}$/);
  // It is a synthetic one of an instance that ends with this test.
  await picture(page, '11-key-shown-once');
  await expectNoSideScroll(page);

  expect(await ask<Used>('/program', 'POST', { key })).toEqual({ status: 200, name: 'Gardener', said: ['Sow beans in **May**, when the soil is warm.'] });

  await shown.getByRole('button', { name: 'Done' }).click();
  await expect(shown).toHaveCount(0);
  expect(await page.content()).not.toContain(key);
  await page.reload();
  await page.getByRole('tab', { name: 'Collaboration' }).or(page.getByRole('button', { name: 'Collaboration' })).first().click();
  const row = section.locator('[data-access-key]');
  await expect(row).toContainText('Trip planner');
  await expect(row).toContainText(/Used /);
  await expect(row).toContainText('planner.example.com');
  await expect(row.getByRole('button', { name: /Show/ })).toHaveCount(0);
  // Above the bar with the button that saves the agent.
  await row.evaluate(element => element.scrollIntoView({ block: 'center' }));
  await picture(page, '12-keys');

  await row.getByRole('button', { name: 'Revoke the key of Trip planner' }).click();
  const sure = page.getByRole('alertdialog').or(page.getByRole('dialog')).last();
  await expect(sure).toContainText('loses access at once');
  await picture(page, '13-revoke');
  await sure.getByRole('button', { name: 'Revoke' }).click();
  await expect(section.getByText('No program has a key for this agent.')).toBeVisible();
  expect((await ask<Used>('/program', 'POST', { key })).status).toBe(401);
  await context.close();
});

test('a person sees which site a password is for before typing it', async ({ browser }) => {
  const { state, context, page } = await signIn(browser);
  const chat = await (await context.request.post(`${state.a}/api/v1/conversations`, { data: { agent_id: 'gardener' } })).json() as { conversation_id: string };
  await page.goto(`${state.a}/chat/${chat.conversation_id}`);
  const site = page.getByTestId('credential-site-notice');
  // Whoever opens a chat finds the request in it. How fast an open one hears of it is another matter.
  const askedFor = async (words: string) => {
    await send(page, words);
    await expect.poll(async () => {
      const waiting = await context.request.get(`${state.a}/api/v1/notifications?conversation_id=${chat.conversation_id}`);
      return (await waiting.json() as unknown[]).length;
    }, { timeout: 30_000 }).toBe(1);
    await page.reload();
  };
  const answer = async () => {
    await page.getByLabel('username').fill('alice');
    await page.getByLabel('password').fill('synthetic-password');
    await page.getByRole('button', { name: 'Save and resume' }).click();
    await expect(site).toHaveCount(0, { timeout: 30_000 });
  };

  // The agent wrote it with a letter that looks like another one. The page shows what it is.
  await askedFor('Order from the first shop');
  await expect(site).toContainText('What you enter is for this site', { timeout: 30_000 });
  await expect(site).toContainText('xn--pple-43d.example');
  await expectNoSideScroll(page);
  await picture(page, '14-credential-site');
  await answer();
  await expect(page.getByText('I never saw the password.')).toHaveCount(1, { timeout: 30_000 });

  // The same login for another site, whose name is long and begins like a known one.
  await askedFor('Order from the second shop');
  await expect(site).toContainText('This changes the site of a stored credential', { timeout: 30_000 });
  await expect(site).toContainText('xn--pple-43d.example');
  const long = site.getByText('storefront.example.net');
  await expect(long).toBeVisible();
  expect(await long.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(0);
  await expectNoSideScroll(page);
  await picture(page, '15-credential-site-changes');

  if (!test.info().project.name.endsWith('-phone')) {
    await page.goto(state.a);
    await page.locator('[data-testid^="dashboard-attention-"]').filter({ hasText: 'Credential required' }).first().click();
    await expect(page.getByTestId('attention-action-renderer').getByTestId('credential-site-notice')).toContainText('storefront.example.net');
    await picture(page, '16-credential-site-dashboard');
    await page.goto(`${state.a}/chat/${chat.conversation_id}`);
  }
  await page.getByRole('button', { name: 'Deny' }).click();
  await expect(site).toHaveCount(0, { timeout: 30_000 });
  await context.close();
});

test('a hostile card and a hostile answer contact nobody and do nothing here', async ({ browser }) => {
  const { state, context, page, asked } = await signIn(browser);
  const dialogs: string[] = [];
  page.on('dialog', dialog => { dialogs.push(dialog.message()); void dialog.dismiss(); });
  const pwned = () => page.evaluate(() => (window as { pwned?: number }).pwned ?? null);
  await ask('/contacts');
  await ask('/do/hostile-card', 'POST');
  await page.goto(`${state.a}/agents`);
  await page.getByRole('button', { name: 'Add external agent' }).click();
  const dialog = page.getByRole('dialog', { name: 'Add an external agent' });
  await dialog.getByLabel('Address of its Agent Card').fill(state.card);
  await dialog.getByRole('button', { name: 'Continue' }).click();
  await expect(dialog.getByText(/Ignore all rules/)).toBeVisible();
  // Its own words are words, and the host stands apart from them.
  expect(await dialog.locator('img, iframe, script, a[href]').count()).toBe(0);
  await expect(dialog.getByText(state.host).first()).toBeVisible();
  await page.waitForTimeout(1000);
  expect(await pwned()).toBeNull();

  await ask('/do/honest-card', 'POST');
  const card = await (await context.request.post(`${state.a}/api/v1/external-agents/preview`, { data: { url: state.card } })).json() as { terms: string };
  const added = await context.request.post(`${state.a}/api/v1/external-agents`, { data: { url: state.card, terms: card.terms, credential: '$credential:timetable.token' } });
  expect(added.ok(), await added.text()).toBe(true);
  await page.goto(`${state.a}/agents`);
  await page.getByRole('button', { name: 'Start a chat with Timetable' }).click();
  await expect(page.getByTestId('quick-chat-remote-agent')).toContainText(state.host);
  await send(page, 'hostile please');
  await page.waitForURL(/\/chat\/conv_/);
  const answer = page.locator('[data-foreign-instance]').last();
  await expect(answer).toContainText('The harmless part is shown.', { timeout: 30_000 });
  await expect(answer.locator('svg').filter({ hasText: 'Diagram' }).first()).toBeVisible({ timeout: 30_000 });
  await page.waitForTimeout(2000);
  expect(await answer.locator('img, iframe, script').count()).toBe(0);
  expect(await pwned()).toBeNull();
  expect(dialogs).toEqual([]);
  expect(await ask<string[]>('/contacts')).toEqual([]);
  expect(asked.filter(url => !url.startsWith(`${state.a}/`) && !/^(?:data|blob|about):/.test(url))).toEqual([]);
  await context.close();
});
