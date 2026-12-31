import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test';

const control = `http://127.0.0.1:${process.env.COGNIS_HOME_LOGIN_PORT ?? '8292'}`;
interface State { a: string; k: string; handle: string; password: string; proxy: string }

async function ask(path: string, method = 'GET'): Promise<State> {
  const response = await fetch(`${control}${path}`, { method });
  expect(response.ok, `${method} ${path}`).toBe(true);
  return response.json() as Promise<State>;
}

/** Another browser. Both instances have their real addresses in it. */
function open(browser: Browser, state: State, serviceWorkers: 'allow' | 'block' = 'allow'): Promise<BrowserContext> {
  return browser.newContext({ ignoreHTTPSErrors: true, proxy: { server: state.proxy }, serviceWorkers });
}

async function fillPassword(page: Page, state: State, person: string): Promise<void> {
  await page.getByLabel('Email').fill(`${person}@example.com`);
  await page.getByLabel('Password').fill(state.password);
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
}

async function signIn(context: BrowserContext, home: string, state: State, person = 'karel'): Promise<void> {
  const answer = await context.request.post(`${home}/api/auth/login`, { data: { email: `${person}@example.com`, password: state.password } });
  expect(answer.ok(), await answer.text()).toBe(true);
}

async function signedInAt(context: BrowserContext, home: string): Promise<string | null> {
  const answer = await context.request.get(`${home}/api/auth/me`);
  return answer.ok() ? ((await answer.json()) as { email: string }).email : null;
}

async function chooseHome(page: Page, home: string): Promise<void> {
  await page.getByRole('button', { name: 'Sign in with your home Cognis' }).click();
  await page.getByLabel('Your home Cognis').fill(home);
  await page.getByRole('button', { name: 'Continue' }).click();
}

const consent = (page: Page, state: State) => page.getByRole('heading', { name: `Sign in to ${new URL(state.a).host}?` });

/** Link karel's accounts, whatever an earlier test left. */
async function link(browser: Browser, state: State): Promise<void> {
  const context = await open(browser, state);
  await signIn(context, state.a, state);
  await signIn(context, state.k, state);
  const page = await context.newPage();
  await page.goto(`${state.a}/settings?tab=account`);
  const section = page.getByRole('region', { name: 'Home Cognis' });
  await expect(section).toBeVisible();
  await expect(section.getByText(state.handle).or(section.getByRole('button', { name: 'Link your home Cognis' }))).toBeVisible();
  if (!await section.getByText(state.handle).isVisible()) {
    await section.getByRole('button', { name: 'Link your home Cognis' }).click();
    await section.getByLabel('Your handle there').fill(state.handle);
    await section.getByLabel('Your current password here').fill(state.password);
    await section.getByRole('button', { name: 'Continue' }).click();
    await expect(consent(page, state)).toBeVisible();
    await page.getByRole('button', { name: 'Continue' }).click();
    await expect(section.getByText(state.handle)).toBeVisible();
  }
  await context.close();
}

test('a person links their home Cognis, signs in with it and unlinks it', async ({ browser, browserName }) => {
  const state = await ask('/state');
  // Signing out looks for a push subscription of the service worker. In the WebKit of Playwright
  // that call fails and the page never answers again, whatever it was about to do.
  const context = await open(browser, state, browserName === 'webkit' ? 'block' : 'allow');
  const shown: string[] = [];
  const referrers: string[] = [];
  context.on('page', opened => {
    opened.on('framenavigated', frame => { if (frame === opened.mainFrame()) shown.push(frame.url()); });
  });
  context.on('request', request => { referrers.push(request.headers().referer ?? ''); });
  const signedOut = () => expect.poll(() => signedInAt(context, state.a)).toBeNull();
  let page = await context.newPage();

  await page.goto(`${state.a}/login?returnTo=${encodeURIComponent('/settings?tab=account')}`);
  await fillPassword(page, state, 'karel');
  await expect(page).toHaveURL(`${state.a}/settings?tab=account`);
  let section = page.getByRole('region', { name: 'Home Cognis' });
  await section.getByRole('button', { name: 'Link your home Cognis' }).click();
  await section.getByLabel('Your handle there').fill(state.handle);
  await section.getByLabel('Your current password here').fill('not the password');
  await section.getByRole('button', { name: 'Continue' }).click();
  await expect(section.getByRole('alert')).toHaveText('The password or the authentication code is not right.');
  await section.getByLabel('Your current password here').fill(state.password);
  await section.getByRole('button', { name: 'Continue' }).click();

  // Nobody is signed in at home yet: that comes first, and then the question.
  await expect(page).toHaveURL(`${state.k}/login?returnTo=%2Fhome-login`);
  await fillPassword(page, state, 'karel');
  await expect(consent(page, state)).toBeVisible();
  await expect(page.getByText(state.handle)).toBeVisible();
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(section.getByRole('status')).toHaveText('Linked. You can sign in here with it from now on.');
  await expect(section.getByText(state.handle)).toBeVisible();
  await expect(page).toHaveURL(`${state.a}/settings?tab=account`);

  await page.getByRole('button', { name: 'Sign out' }).first().click();
  await signedOut();
  // A page of its own, because the old one may still be on its way to the sign-in.
  await page.close();
  page = await context.newPage();
  section = page.getByRole('region', { name: 'Home Cognis' });
  await page.goto(`${state.a}/login?returnTo=${encodeURIComponent('/settings?tab=account')}`);
  await chooseHome(page, state.handle);
  await expect(consent(page, state)).toBeVisible();
  await page.getByRole('button', { name: 'Cancel' }).click();
  await expect(page.getByRole('alert')).toHaveText('You cancelled the sign-in on your home Cognis.');
  expect(await signedInAt(context, state.a)).toBeNull();

  // Asked again every time, and back where the person wanted to go.
  await page.getByLabel('Your home Cognis').fill(new URL(state.k).host);
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(consent(page, state)).toBeVisible();
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(page).toHaveURL(`${state.a}/settings?tab=account`);
  expect(await signedInAt(context, state.a)).toBe('karel@example.com');

  // Neither the history nor a referrer has what only the redirect needs.
  expect(shown.length).toBeGreaterThan(8);
  expect(shown.filter(url => /[?&](?:code|state|nonce|code_challenge)=/.test(url))).toEqual([]);
  expect(referrers.filter(url => /[?&](?:code|state|nonce|code_challenge)=/.test(url))).toEqual([]);

  await section.getByRole('button', { name: 'Unlink' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Unlink' }).click();
  await expect(page).toHaveURL(url => url.origin === state.a && url.pathname === '/login');
  await signedOut();
  await chooseHome(page, state.handle);
  await expect(consent(page, state)).toBeVisible();
  await page.getByRole('button', { name: 'Continue' }).click();
  // Every failure takes eight seconds.
  await expect(page.getByRole('alert')).toContainText('That sign-in did not work.', { timeout: 20_000 });
  expect(await signedInAt(context, state.a)).toBeNull();
  await context.close();
});

test('an answer signs in only the browser that asked', async ({ browser }) => {
  const state = await ask('/state');
  await link(browser, state);
  const context = await open(browser, state);
  await signIn(context, state.k, state);
  const page = await context.newPage();
  let answer = '';
  await page.route('**/api/auth/home-login/callback?*', async route => { answer = route.request().url(); await route.fulfill({ body: 'held' }); });
  await page.goto(`${state.a}/login`);
  await chooseHome(page, state.handle);
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect.poll(() => answer).not.toBe('');

  const other = await open(browser, state);
  const elsewhere = await other.newPage();
  await elsewhere.goto(answer);
  await expect(elsewhere.getByRole('alert')).toHaveText('This sign-in has ended, or it began in another browser. Start again.');
  expect(await signedInAt(other, state.a)).toBeNull();
  await other.close();

  await page.unroute('**/api/auth/home-login/callback?*');
  await page.goto(answer);
  await expect(page).not.toHaveURL(/\/login/);
  expect(await signedInAt(context, state.a)).toBe('karel@example.com');
  await context.close();
});

test('an installed web app gets its person back', async ({ browser }) => {
  const state = await ask('/state');
  await link(browser, state);
  const context = await open(browser, state);
  // What an installed app has here: it says so, and its service worker answers its pages.
  await context.addInitScript(() => {
    Object.defineProperty(navigator, 'standalone', { get: () => true });
    const matches = window.matchMedia.bind(window);
    window.matchMedia = query => /display-mode: standalone/.test(query) ? { ...matches(query), matches: true } : matches(query);
  });
  await signIn(context, state.k, state);
  const page = await context.newPage();
  await page.goto(`${state.a}/login`);
  await expect(page.getByRole('button', { name: 'Sign in with your home Cognis' })).toBeVisible();
  await page.evaluate(() => navigator.serviceWorker.ready.then(() => undefined));
  await page.reload();
  await expect.poll(() => page.evaluate(() => navigator.serviceWorker.controller !== null)).toBe(true);
  await chooseHome(page, state.handle);
  await expect(consent(page, state)).toBeVisible();
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(page).toHaveURL(url => url.origin === state.a && url.pathname !== '/login');
  expect(await signedInAt(context, state.a)).toBe('karel@example.com');
  await context.close();
});

test('it is offered only where the browser can come back and somebody is trusted', async ({ browser }) => {
  const state = await ask('/state');
  const offered = async (context: BrowserContext, address = state.a): Promise<boolean> => {
    const page = await context.newPage();
    const health = page.waitForResponse('**/api/health');
    await page.goto(`${address}/login`);
    await health;
    await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible();
    await page.waitForTimeout(300);
    const visible = await page.getByRole('button', { name: 'Sign in with your home Cognis' }).isVisible();
    await page.close();
    return visible;
  };
  const context = await open(browser, state);
  expect(await offered(context)).toBe(true);
  await ask('/do/untrust', 'POST');
  try { expect(await offered(context)).toBe(false); }
  finally { await ask('/do/trust', 'POST'); }

  // An address that the home instance does not send anybody back to.
  const direct = await browser.newContext({ ignoreHTTPSErrors: true });
  expect(await offered(direct, `https://127.0.0.1:${new URL(state.a).port}`)).toBe(false);
  await direct.close();

  const native = await open(browser, state);
  await native.addInitScript(() => {
    window.__cognisNative = { version: 1, generation: '00000000-0000-4000-8000-000000000000', server: window.location.origin, surface: 'main' };
  });
  expect(await offered(native)).toBe(false);
  await native.close();
  await context.close();
});

test('another page cannot place the question inside itself', async ({ browser }) => {
  const state = await ask('/state');
  const context = await open(browser, state);
  await signIn(context, state.k, state);
  const page = await context.newPage();
  await page.goto(`${state.a}/login`);
  await chooseHome(page, state.handle);
  await expect(consent(page, state)).toBeVisible();
  await page.goto(`${state.a}/login`);
  await page.evaluate(address => {
    const frame = document.createElement('iframe');
    frame.src = address;
    document.body.replaceChildren(frame);
  }, `${state.k}/home-login`);
  const frame = page.frameLocator('iframe');
  await expect(frame.getByText('Open this page in a window of its own.')).toBeVisible();
  await expect(frame.getByRole('button')).toHaveCount(0);
  await context.close();
});

test('an administrator sees the home Cognis of an account and ends it', async ({ browser }) => {
  const state = await ask('/state');
  await link(browser, state);
  const context = await open(browser, state);
  await signIn(context, state.a, state, 'admin');
  const page = await context.newPage();
  await page.goto(`${state.a}/settings?tab=users`);
  await expect(page.getByText(`Home Cognis: ${state.handle}`)).toBeVisible();
  const row = page.locator('div', { hasText: 'karel@example.com' }).filter({ has: page.getByRole('button', { name: 'Edit' }) }).last();
  await row.getByRole('button', { name: 'Edit' }).click();
  const editor = page.getByRole('dialog', { name: 'Edit user' });
  await editor.getByRole('button', { name: 'Unlink' }).click();
  await page.getByRole('dialog', { name: 'Unlink the home Cognis?' }).getByRole('button', { name: 'Unlink' }).click();
  await expect(editor.getByText(state.handle)).toHaveCount(0);
  await expect(page.getByText(`Home Cognis: ${state.handle}`)).toHaveCount(0);
  await context.close();
});
