import { expect, test, type BrowserContext, type Page } from '@playwright/test';

// Cognis and a scripted OpenID provider (tests/e2e/sso_login_server.py). ada@example.com has no
// password (an administrator made the account for single sign-on); grace@ and hedy@example.com have
// one, one of them for each browser, because a link stays.
const control = `http://127.0.0.1:${process.env.COGNIS_SSO_E2E_PORT ?? '8293'}`;
interface State { cognis: string; provider: string; password: string }

let state: State;

test.beforeAll(async () => {
  const response = await fetch(`${control}/state`);
  expect(response.ok).toBe(true);
  state = (await response.json()) as State;
});

// A service worker would answer requests before the browser reaches the server.
test.use({ serviceWorkers: 'block' });

async function signedInAs(context: BrowserContext): Promise<string | null> {
  const answer = await context.request.get(`${state.cognis}/api/auth/me`);
  return answer.ok() ? ((await answer.json()) as { email: string }).email : null;
}

/** Choose the provider on the sign-in page and decide there who signs in. */
async function atProvider(page: Page, person: string | null): Promise<void> {
  await page.getByRole('button', { name: 'Continue with Example ID' }).click();
  await page.waitForURL((url) => url.origin === state.provider);
  await page.getByRole('button', { name: person ? `Sign in as ${person}` : 'Cancel' }).click();
}

test('an account made for single sign-on signs in and lands where it began', async ({ page, context }) => {
  await page.goto(`${state.cognis}/login?returnTo=%2Ftasks`);
  await atProvider(page, 'Ada Lovelace');
  await page.waitForURL((url) => url.origin === state.cognis && url.pathname === '/tasks');
  expect(await signedInAs(context)).toBe('ada@example.com');
  // The attempt cookie is gone and the address carries nothing of the provider's answer.
  // (On a loopback address the attempt cookie cannot carry the __Host- prefix.)
  expect((await context.cookies(state.cognis)).map((cookie) => cookie.name)).not.toContain('cognis-sso');
  expect(new URL(page.url()).search).toBe('');
});

test('cancelling at the provider or an unknown person says why on the sign-in page', async ({ page, context }) => {
  await page.goto(`${state.cognis}/login`);
  await atProvider(page, null);
  await expect(page.getByText('You cancelled the sign-in at Example ID.')).toBeVisible();

  await atProvider(page, 'No Account');
  await expect(page.getByText('There is no Cognis account for you here. Ask an administrator.')).toBeVisible();
  expect(await signedInAs(context)).toBeNull();
  await expect(page.getByLabel('Password')).toBeEnabled();
});

test('an account with a password links the provider in settings and then signs in with it', async ({ page, context }, info) => {
  const [email, person] = info.project.name === 'webkit'
    ? ['hedy@example.com', 'Hedy Lamarr']
    : ['grace@example.com', 'Grace Hopper'];
  await page.goto(`${state.cognis}/login?returnTo=${encodeURIComponent('/settings?tab=account')}`);
  await atProvider(page, person);
  await expect(page.getByText(/Your Cognis account has a password/)).toBeVisible();
  expect(await signedInAs(context)).toBeNull();

  // The password, as the page says; the page goes on where the sign-in began.
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill(state.password);
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  // A client-side navigation: WebKit may never fire another load event for it. Until its chunks
  // have loaded, leaving the page makes SvelteKit fall back to loading the settings page again.
  await page.waitForURL((url) => url.pathname === '/settings', { waitUntil: 'commit' });
  await page.waitForLoadState('networkidle');
  const section = page.getByRole('region', { name: 'Single sign-on' });
  await section.getByRole('button', { name: 'Link Example ID' }).click();
  await section.getByLabel('Your current password').fill(state.password);
  await section.getByRole('button', { name: 'Continue to Example ID' }).click();
  await page.waitForURL((url) => url.origin === state.provider);
  await page.getByRole('button', { name: `Sign in as ${person}` }).click();
  await expect(section.getByRole('status')).toHaveText('Linked. You can sign in with Example ID from now on.');
  await expect(section.getByText(email)).toBeVisible();

  await context.clearCookies();
  await page.goto(`${state.cognis}/login`);
  await atProvider(page, person);
  await page.waitForURL((url) => url.origin === state.cognis && url.pathname !== '/login');
  expect(await signedInAs(context)).toBe(email);
});
