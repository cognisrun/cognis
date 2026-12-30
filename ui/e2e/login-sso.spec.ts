import { expect, test, type Page } from '@playwright/test';

// The login page with every API call answered here: only the built UI is needed, no provider or account.
const provider = { display_name: 'Example ID', login_url: '/api/auth/oidc/login' };
const ada = { email: 'ada@example.com', name: 'Ada', role: 'user', avatar_url: null, has_password: false };

interface Server {
  /** True once the provider's redirect has created a session for this browser. */
  session: boolean;
  profileRequests: number;
}

async function serve(page: Page, sso: typeof provider | null = provider): Promise<Server> {
  const server: Server = { session: false, profileRequests: 0 };
  const refused = { status: 401, json: { detail: 'Unauthenticated' } };
  await page.route((url) => url.pathname.startsWith('/api/'), (route) => {
    const { pathname } = new URL(route.request().url());
    if (pathname === '/api/auth/methods') return route.fulfill({ json: { password: true, sso } });
    if (pathname === '/api/auth/oidc/login') return route.fulfill({ contentType: 'text/plain', body: 'provider' });
    if (pathname === '/api/auth/me') {
      server.profileRequests += 1;
      return route.fulfill(server.session ? { json: ada } : refused);
    }
    return route.fulfill(refused);
  });
  return server;
}

// A service worker would answer requests before the routes below see them.
test.use({ serviceWorkers: 'block' });

const signIn = (page: Page) => page.getByRole('button', { name: 'Sign in', exact: true });
const continueWithProvider = (page: Page) => page.getByRole('button', { name: 'Continue with Example ID' });

test('offers the provider next to the password form and starts there with the return page', async ({ page }) => {
  await serve(page);
  await page.goto('/login?returnTo=%2Ftasks');
  await expect(signIn(page)).toBeVisible();
  await expect(continueWithProvider(page)).toBeVisible();

  await continueWithProvider(page).click();
  await page.waitForURL((url) => url.pathname === '/api/auth/oidc/login');
  expect(new URL(page.url()).searchParams.get('returnTo')).toBe('/tasks');
});

test('shows the password form alone when the server has no provider', async ({ page }) => {
  await serve(page, null);
  await page.goto('/login');
  await expect(signIn(page)).toBeVisible();
  await expect(page.getByRole('button', { name: /Continue with/ })).toHaveCount(0);
});

test('completes the sign-in the server returned with', async ({ page }) => {
  const server = await serve(page);
  server.session = true;
  const arrived = page.waitForURL((url) => url.pathname === '/theme-preview');
  await page.goto('/login?sso=complete&returnTo=%2Ftheme-preview');
  await arrived;
  expect(server.profileRequests).toBeGreaterThan(0);
});

test('completes a sign-in in a profile that holds an explicit sign-in attempt', async ({ page }) => {
  const server = await serve(page);
  await page.goto('/login');
  await page.getByLabel('Email').fill(ada.email);
  await page.getByLabel('Password').fill('not-the-password');
  await signIn(page).click();
  await expect(page.getByText('Unauthenticated')).toBeVisible();

  // The attempt holds the profile: a session that appears now is not picked up by a page load alone.
  server.session = true;
  const before = server.profileRequests;
  await page.goto('/login');
  await expect(signIn(page)).toBeVisible();
  expect(server.profileRequests).toBe(before);

  // The provider's return is an explicit sign-in again.
  const arrived = page.waitForURL((url) => url.pathname === '/theme-preview');
  await page.goto('/login?sso=complete&returnTo=%2Ftheme-preview');
  await arrived;
  expect(server.profileRequests).toBe(before + 1);
});

test('says why the provider sign-in failed and keeps both ways to sign in', async ({ page }) => {
  await serve(page);
  await page.goto('/login?sso_error=not_provisioned');
  await expect(page.getByText('There is no Cognis account for you yet. Ask an administrator for access.')).toBeVisible();
  await expect(signIn(page)).toBeEnabled();
  await expect(continueWithProvider(page)).toBeEnabled();
});

test('reports a return without a session and never leaves this site', async ({ page }) => {
  await serve(page);
  await page.goto(`/login?sso=complete&returnTo=${encodeURIComponent('//example.org/')}`);
  await expect(page.getByText('Single sign-on did not complete. Try again.')).toBeVisible();
  expect(new URL(page.url()).pathname).toBe('/login');
});
