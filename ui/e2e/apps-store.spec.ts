import { expect, test, type Page, type TestInfo } from '@playwright/test';
import { installLibraryFixture, installLibraryRoutes, libraryCatalog, menuItem } from './library-fixture';
import { DEFAULT_USER_PREFERENCES } from '../src/lib/user-preferences';
import { AGENT_NAMES, CAR_ID, CONFIGURATION_ID, ENTRY_ID, FOLLOWUP_ID, ISSUE_ID, NOTES_ID, PACKAGE_ID, PERSONAL_ID, PROJECT_ID, STORE_BLOCKED_ID, STORE_SKILL_DIGEST, STORE_SKILL_ID, TEAM_ID, installStoreMock, packages } from './store-mock';

/** The app scrolls inside its shell: grow the viewport to the content so a capture shows the whole screen. */
async function capture(page: Page, info: TestInfo, name: string) {
  const { width, height } = page.viewportSize()!;
  const content = await page.evaluate(() => Math.max(0, ...[...document.querySelectorAll('main, [data-app-scroll], body *')]
    .filter((node) => /(auto|scroll)/.test(getComputedStyle(node).overflowY) && node.scrollHeight > node.clientHeight)
    .map((node) => node.scrollHeight - node.clientHeight)));
  await page.setViewportSize({ width, height: Math.min(height + content, 3200) });
  // A capture starts at the top of the screen, whatever the page was scrolled to for the checks before it.
  await page.evaluate(() => document.querySelectorAll('main, [data-app-scroll], body *').forEach((node) => { if (node.scrollTop) node.scrollTop = 0; }));
  await page.screenshot({ path: info.outputPath(`${name}-${info.project.name}.png`) });
  await page.setViewportSize({ width, height });
}

const AGENT_NAME = /Stage 39 Agent/;

const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);

/** Every image of the page decoded: a broken media URL would leave a zero-width image. */
async function imagesLoaded(page: Page) {
  await expect.poll(() => page.evaluate(() => [...document.images].filter((image) => image.loading !== 'lazy' || image.getBoundingClientRect().top < innerHeight)
    .every((image) => image.complete && image.naturalWidth > 0))).toBe(true);
}

async function fillSetup(page: Page) {
  await expect(page.getByLabel(/^Time zone/)).not.toHaveValue('');
  await page.getByLabel(/^Agent/).first().click();
  await page.getByRole('option', { name: AGENT_NAME }).click();
  await page.getByRole('button', { name: 'Add agent' }).click();
  await page.getByLabel(/^Agent/).nth(1).click();
  await page.getByRole('option', { name: AGENT_NAME }).click();
}

for (const start of ['apps', 'health']) {
  test(`owner approval from ${start} reviews saved settings before applying`, async ({ page }) => {
    await installLibraryFixture(page);
    const mock = await installStoreMock(page);
    const app = packages.approval;
    const plan = packages.plans.approval;
    let approved = false;
    await page.route('**/api/v1/package-**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith('/package-configurations')) return route.fulfill({ json: [app] });
      if (path.endsWith(`/${app.id}`)) return route.fulfill({ json: approved
        ? { ...app, health: { status: 'ok', issues: [] }, health_issue_count: 0, health_status: 'ok', needs_owner_approval: false } : app });
      if (path.endsWith('/package-plans')) {
        expect(route.request().postDataJSON()).toEqual({ package_id: app.package_id, configuration_id: app.id, action: 'configure', config: app.config });
        return route.fulfill({ json: plan });
      }
      if (path.endsWith(`/${plan.plan_id}/apply`)) {
        expect(route.request().postDataJSON()).toEqual({ plan_hash: plan.plan_hash });
        approved = true;
        return route.fulfill({ json: packages.apply.approval });
      }
      return route.fallback();
    });
    await page.goto(start === 'apps' ? '/apps' : `/apps/${app.id}`);
    const card = page.getByTestId('health-card');
    if (start === 'apps') await page.getByRole('link', { name: 'Approve', exact: true }).click();
    else await card.getByRole('button', { name: 'Approve', exact: true }).click();
    const review = page.getByTestId('plan-review');
    await expect(review.getByText(/Restore your approval/).first()).toBeVisible();
    expect(approved).toBe(false);
    await review.getByRole('button', { name: 'Apply' }).click();
    await expect(card).toContainText('No problems found');
    expect(approved).toBe(true);
    expect(mock.requests.filter((item) => item.path.includes('/package-'))).toEqual([]);
  });
}

test('Apps → Store → search → product → Set up → review → app detail with health', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installLibraryFixture(page);
  const mock = await installStoreMock(page, { recovers: true });
  const shot = (name: string) => capture(page, info, name);

  // Launcher: the app that needs attention, its health dot and the Store button.
  await page.goto('/apps');
  const tiles = page.getByTestId('app-tile');
  await expect(tiles).toHaveText([/Follow-up Journal/, /Personal Journal/]);
  await expect(tiles.first().getByRole('img', { name: 'Health: Error' })).toBeVisible();
  await expect(tiles.last().getByRole('img', { name: 'Health: Healthy' })).toBeVisible();
  await imagesLoaded(page);
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await shot('01-launcher');
  await page.getByTestId('open-store').click();

  // Discover: the person's apps, the card rows, the categories and what comes with Cognis; every package once.
  // Without Cognis Store there is nothing to feature, and the bundled Journal never takes the hero.
  await expect(page).toHaveURL(/\/store$/);
  await expect(page.getByTestId('store-your-apps').getByTestId('app-tile')).toHaveText([/Follow-up Journal/, /Personal Journal/]);
  await expect(page.getByTestId('store-hero')).toHaveCount(0);
  await expect(page.getByTestId('store-row')).toHaveText([/^Shared in this Cognis/]);
  await expect(page.getByTestId('listing-card')).toHaveCount(1);
  await expect(page.getByTestId('store-comes-with-cognis').getByTestId('comes-with-cognis-item')).toHaveText([/Journal/, /Reading Log/]);
  await imagesLoaded(page);
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await shot('02-store-discover');

  await page.getByRole('list', { name: 'Categories' }).getByRole('link', { name: /^Money/ }).click();
  await expect(page).toHaveURL(/tab=categories&category=money/);
  await expect(page.getByRole('radio', { name: 'Discover' })).toBeChecked();
  await expect(page.getByTestId('listing-card')).toHaveCount(1);
  await shot('04-store-category');
  await page.getByRole('button', { name: 'All categories' }).click();
  await expect(page.getByRole('list', { name: 'Categories' }).getByRole('listitem')).toHaveCount(3);
  await shot('03-store-categories');

  await page.getByRole('radio', { name: 'Yours' }).click();
  await expect(page).toHaveURL(/tab=installed/);
  await expect(page.getByTestId('installed-row')).toHaveCount(1);
  await expect(page.getByTestId('installed-row')).toContainText('2 apps · Error');
  await shot('05-store-installed');
  await page.getByRole('radio', { name: 'Discover' }).click();

  // Search replaces the tab content; it matches keywords and the publisher too.
  const search = page.getByLabel('Search the store');
  await search.fill('budget');
  await expect(page.getByRole('list', { name: 'Search results' }).getByRole('listitem')).toHaveCount(1);
  await search.fill('example labs');
  await expect(page.getByTestId('listing-card')).toContainText('Household Budget');
  await search.fill('zzz');
  await expect(page.getByText('Nothing matches')).toBeVisible();
  await search.fill('reminders');
  await expect(page.getByTestId('listing-card')).toContainText('Journal');
  await shot('06-store-search');
  await page.getByTestId('listing-card').click();

  // Product page: sections in order, screenshots, What's New and the version history.
  await expect(page).toHaveURL(new RegExp(`/store/${PACKAGE_ID}$`));
  await expect(page.getByRole('heading', { level: 1, name: 'Journal' })).toBeVisible();
  await expect(page.getByTestId('screenshots').locator('li')).toHaveCount(4);
  // The Journal's screenshots are all desktop captures: a phone shows them below each other as figures.
  if (info.project.name === 'chromium-phone') {
    await expect(page.getByTestId('screenshots-computer').getByRole('figure')).toHaveCount(4);
    await expect(page.getByTestId('screenshots')).toBeHidden();
  }
  await expect(page.getByTestId('whats-new')).toContainText('goes to your preferred channel');
  // What it can do reads in plain words; the raw identifiers wait behind Technical details.
  const abilities = page.getByRole('list', { name: 'What it can do' });
  await expect(abilities).toContainText('Add check');
  await expect(abilities).toContainText('Documents and files');
  await expect(abilities).not.toContainText('builtin:');
  await expect(page.getByText('builtin:manage_schedules')).toHaveCount(0);
  await page.getByRole('button', { name: 'Technical details' }).click();
  await expect(page.getByTestId('technical-details')).toContainText('builtin:manage_schedules');
  await page.getByRole('button', { name: 'Technical details' }).click();
  await expect(page.getByText('Included with Cognis').first()).toBeVisible();
  await expect(page.getByText('Bundled')).toHaveCount(0);
  await expect(page.getByTestId('product-information')).toContainText('Apache-2.0');
  await expect(page.getByTestId('product-open')).toHaveAttribute('href', '/apps');
  await expect(page.getByTestId('product-facts').getByRole('definition')).toHaveText(['Productivity', '1.4.4', 'Any', 'Apache-2.0']);
  const headings = await page.locator('h2, h3').allTextContents();
  expect(headings.filter((text) => ['What’s New', 'Information', 'What it can do'].includes(text))).toEqual(['What’s New', 'Information', 'What it can do']);
  await imagesLoaded(page);
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await shot('07-product');
  await page.getByRole('button', { name: /^Open screenshot 1/ }).click();
  await expect(page.getByRole('dialog', { name: 'Dashboard overview' })).toBeVisible();
  await shot('08-product-screenshot');
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'Version history' }).click();
  await expect(page.getByRole('dialog', { name: 'Version history' })).toContainText('1.0.0');
  await shot('09-product-history');
  await page.getByRole('dialog', { name: 'Version history' }).getByRole('button', { name: 'Close' }).click();

  // Set up: required fields are reported before any request, then review and apply.
  await page.getByRole('button', { name: 'Set up another' }).click();
  await page.getByRole('button', { name: 'Review setup' }).click();
  await expect(page.getByRole('alert').filter({ hasText: 'Required.' }).first()).toBeVisible();
  expect(mock.requests).toEqual([]);
  await fillSetup(page);
  await shot('10-setup-form');
  await page.getByRole('button', { name: 'Review setup' }).click();
  const review = page.getByTestId('plan-review');
  await expect(review).toBeVisible();
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await shot('11-review');
  await review.getByRole('button', { name: 'Apply' }).click();
  // A complete setup takes the person into the app itself: the dashboard it created, not the Applied review.
  await expect(page).toHaveURL(new RegExp(`/d/${packages.configuration.entry.id}\\?from=apps$`));
  await expect(page.getByText('Journal is ready')).toBeVisible();
  expect(mock.requests.find((item) => item.path.endsWith('/apply'))?.body).toEqual({ plan_hash: packages.plans.new.plan_hash });
  expect(mock.requests.find((item) => item.path === '/api/v1/package-plans')!.body).toMatchObject({
    package_id: PACKAGE_ID, action: 'configure',
    config: { collector: { agent_id: 'agent-stage39' }, handlers: [{ agent_id: 'agent-stage39' }], triage_interval_minutes: 60, dashboard: true },
  });

  // App detail: a healthy app first, then the one that needs attention.
  await page.goto(`/apps/${CONFIGURATION_ID}`);
  await expect(page).toHaveURL(new RegExp(`/apps/${CONFIGURATION_ID}$`));
  await expect(page.getByTestId('health-card')).toContainText('No problems found');
  await imagesLoaded(page);
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await shot('12-app-detail');
  // What it set up: agents by name, parts by the words people use.
  const parts = page.getByRole('list', { name: 'What it set up' });
  await expect(parts.getByText(AGENT_NAMES.atlas, { exact: true })).toBeVisible();
  await expect(parts.getByText('Journal handler - ' + AGENT_NAMES.brook)).toBeVisible();
  await expect(parts).not.toContainText(/\b(atlas|brook|cedar)\b/);
  await expect(parts).toContainText('Agent access');
  await expect(parts).not.toContainText('Access grants');
  await expect(parts).not.toContainText('Settings rows');
  await expect(page.getByText('Setup did not finish.')).toHaveCount(0);

  await page.goto(`/apps/${FOLLOWUP_ID}`);
  const card = page.getByTestId('health-card');
  const issues = card.getByTestId('health-issue');
  // Errors first, each coloured and labelled by its own severity.
  await expect(issues).toHaveCount(3);
  await expect(issues.nth(1)).toContainText('The last scheduled run failed.');
  // The health card says what went wrong once; no second line repeats it below.
  await expect(issues.nth(0)).toContainText('The last change did not finish.');
  await expect(page.getByText('Setup did not finish.')).toHaveCount(0);
  await expect(issues.getByTestId('health-severity')).toHaveText([/Error/, /Error/, /Warning/]);
  await expect(page.getByRole('region', { name: 'Health' }).locator('.primitive-badge', { hasText: 'Error' })).toBeVisible();
  await expect(issues.nth(0).getByRole('button', { name: 'Plan again' })).toBeVisible();
  await expect(issues.nth(1).getByRole('link', { name: 'Open task' })).toHaveAttribute('href', /^\/tasks\/task_/);
  await expect(issues.nth(1).getByRole('link', { name: 'Open schedule' })).toHaveAttribute('href', /^\/schedules\/sched_/);
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await shot('13-app-detail-health');
  // Check again reads the configuration anew: the problems are fixed by now.
  await page.getByRole('button', { name: 'Check again' }).click();
  await expect(card).toContainText('No problems found');
  await expect(issues).toHaveCount(0);

  // The launcher now lists both apps, the unhealthy one first.
  await page.goto('/apps');
  await expect(page.getByTestId('app-tile')).toHaveText([/Follow-up Journal/, /^\s*Journal\s*$/, /Personal Journal/]);
  await expect(page.getByTestId('app-tile').first().getByRole('img', { name: 'Health: Healthy' })).toBeVisible();
  await shot('14-launcher-two-apps');
  // The Store counts the same three apps, now all healthy.
  await page.goto('/store?tab=installed');
  await expect(page.getByTestId('installed-row')).toContainText('3 apps · Healthy');
  // The product page lists the same three, all healthy.
  await page.goto(`/store/${PACKAGE_ID}`);
  await expect(page.getByRole('list', { name: 'Your apps' }).getByRole('listitem')).toHaveCount(3);
  await expect(page.getByRole('list', { name: 'Your apps' }).getByRole('img', { name: 'Health: Healthy' })).toHaveCount(3);
  expect(errors).toEqual([]);
});

test('an unhealthy app is a notification that can be dismissed', async ({ page }, info) => {
  await installLibraryFixture(page);
  const mock = await installStoreMock(page, { notification: true });
  await page.goto('/');
  const issue = page.getByTestId(`dashboard-issue-${ISSUE_ID}`);
  await expect(issue).toContainText('Follow-up Journal');
  await expect(issue).toContainText('and 2 more');
  // Needs you marks a critical issue by its icon's tone.
  await expect(issue.locator('span.bg-inset')).toHaveClass(/\btext-danger\b/);
  await expect(page.locator('html')).toHaveAttribute('data-resolved-theme', 'dark');
  await page.screenshot({ path: info.outputPath(`15-dashboard-notification-${info.project.name}.png`), animations: 'disabled' });
  await page.getByTestId(`dashboard-issue-dismiss-${ISSUE_ID}`).click();
  await expect(issue).toHaveCount(0);
  expect(mock.requests.find((item) => item.path.endsWith('/dismiss'))?.body).toEqual({ incident_token: 'token0123456789abcdef0123456789ab' });
});

test('a stale dismiss quietly shows the notification as it is now', async ({ page }) => {
  await installLibraryFixture(page);
  const mock = await installStoreMock(page, { notification: true, dismissStatus: 409 });
  await page.goto('/');
  await page.getByTestId(`dashboard-issue-dismiss-${ISSUE_ID}`).click();
  // The list is read again and shows the changed incident, with no error in the way.
  await expect(page.getByTestId(`dashboard-issue-${ISSUE_ID}`)).toContainText('and 3 more');
  await expect(page.getByRole('alert')).toHaveCount(0);
  // The changed incident can be dismissed on its own token.
  await page.getByTestId(`dashboard-issue-dismiss-${ISSUE_ID}`).click();
  await expect.poll(() => mock.requests.filter((item) => item.path.endsWith('/dismiss')).length).toBe(2);
  expect(mock.requests.filter((item) => item.path.endsWith('/dismiss')).at(-1)?.body).toEqual({ incident_token: 'tokenfedcba9876543210fedcba98765' });
});

test('a failed apply names the failed operation and plans again for the configuration', async ({ page }) => {
  await installLibraryFixture(page);
  const mock = await installStoreMock(page, { apply: 'failed' });
  await page.goto(`/packages/${PACKAGE_ID}`);
  await expect(page).toHaveURL(new RegExp(`/store/${PACKAGE_ID}$`));
  await page.getByRole('button', { name: 'Set up another' }).click();
  await fillSetup(page);
  await page.getByRole('button', { name: 'Review setup' }).click();
  const review = page.getByTestId('plan-review');
  await review.getByRole('button', { name: 'Apply' }).click();
  await expect(review.getByText('Applying stopped at the first failure.', { exact: false })).toBeVisible();
  await expect(review.getByRole('button', { name: 'Apply' })).toHaveCount(0);
  // A failed setup never leaves the page: the review explains it and offers the recovery.
  await expect(page).toHaveURL(new RegExp(`/store/${PACKAGE_ID}$`));
  await expect(page.getByText(/is ready$/)).toHaveCount(0);
  await review.getByRole('button', { name: 'Plan again' }).click();
  await expect.poll(() => mock.requests.filter((item) => item.path === '/api/v1/package-plans').length).toBe(2);
  const again = mock.requests.filter((item) => item.path === '/api/v1/package-plans')[1].body;
  // The setup exists now, so the new plan changes it instead of creating a second one.
  expect(again).toMatchObject({ package_id: PACKAGE_ID, configuration_id: packages.apply.failed.configuration_id, action: 'configure' });
});

test('a setup that made no dashboard opens the app page, and Back skips the finished setup', async ({ page }) => {
  await installLibraryFixture(page);
  await installStoreMock(page, { withoutDashboard: true });
  await page.goto('/store');
  await page.goto(`/store/${PACKAGE_ID}`);
  await page.getByRole('button', { name: 'Set up another' }).click();
  await fillSetup(page);
  await page.getByRole('button', { name: 'Review setup' }).click();
  await page.getByTestId('plan-review').getByRole('button', { name: 'Apply' }).click();
  await expect(page).toHaveURL(new RegExp(`/apps/${CONFIGURATION_ID}$`));
  await expect(page.getByText('Journal is ready')).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(/\/store$/);
});

test('Discover in the light theme', async ({ page }, info) => {
  await installLibraryFixture(page);
  await installStoreMock(page);
  // The account's preference decides the theme: this one is saved as Light.
  const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
  preferences.display.theme = 'light';
  await page.route('**/api/v1/user-preferences', (route) => route.fulfill({ json: preferences }));
  await page.goto('/store');
  await expect(page.locator('html')).toHaveAttribute('data-resolved-theme', 'light');
  await expect(page.getByTestId('store-comes-with-cognis')).toBeVisible();
  await imagesLoaded(page);
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await capture(page, info, '16-store-discover-light');
});

test('a project lists its apps, and an app is set up in it from the project page', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installLibraryFixture(page);
  const mock = await installStoreMock(page, { projects: true });
  const shot = (name: string) => capture(page, info, name);

  await page.goto(`/projects/${PROJECT_ID}?tab=apps`);
  await expect(page.getByRole('tab', { name: /Apps/ })).toContainText('1');
  const tile = page.getByTestId('project-app');
  await expect(tile).toHaveText(/Team Journal/);
  await expect(tile.getByRole('img', { name: 'Health: Error' })).toBeVisible();
  await expect(tile).toHaveAttribute('href', `/apps/${TEAM_ID}`);
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await shot('16-project-apps');

  // Set up an app in this project: the Store carries the project to the product page and into the form.
  await page.getByTestId('project-set-up-app').click();
  await expect(page).toHaveURL(new RegExp(`/store\\?project=${PROJECT_ID}$`));
  await expect(page.getByTestId('store-project')).toContainText('Setting up an app in Marketing');
  // A project setup leaves out the person's own apps.
  await expect(page.getByTestId('store-your-apps')).toHaveCount(0);
  await page.getByTestId('store-comes-with-cognis').getByRole('link', { name: /Journal/ }).first().click();
  await expect(page).toHaveURL(new RegExp(`/store/${PACKAGE_ID}\\?project=${PROJECT_ID}$`));
  await page.getByRole('button', { name: 'Set up in Marketing' }).click();
  const field = page.getByTestId('project-choice');
  await expect(field).toContainText('Marketing');
  await expect(page.getByRole('combobox', { name: 'Project' })).toHaveCount(0);

  // Only the person's agents that work in the project can be chosen.
  await page.getByLabel(/^Agent/).first().click();
  await expect(page.getByRole('listbox').getByRole('option')).toHaveText([/Research helper/, /Inbox helper/]);
  await page.getByRole('option', { name: /Research helper/ }).click();
  await page.getByRole('button', { name: 'Add agent' }).click();
  await page.getByLabel(/^Agent/).nth(1).click();
  await page.getByRole('option', { name: /Inbox helper/ }).click();
  await expect(page.getByLabel(/^Time zone/)).not.toHaveValue('');
  await shot('17-configure-in-project');
  await page.getByRole('button', { name: 'Review setup' }).click();
  await expect(page.getByTestId('plan-review')).toBeVisible();
  expect(mock.requests.find((item) => item.path === '/api/v1/package-plans')!.body).toMatchObject({
    package_id: PACKAGE_ID, action: 'configure', project_id: PROJECT_ID,
    config: { collector: { agent_id: 'atlas' }, handlers: [{ agent_id: 'brook' }] },
  });
  expect(errors).toEqual([]);
});

test('a setup from the product page chooses among the projects the person can work in', async ({ page }) => {
  await installLibraryFixture(page);
  await installStoreMock(page, { projects: true });
  await page.goto(`/store/${PACKAGE_ID}`);
  await page.getByRole('button', { name: 'Set up another' }).click();
  // Marketing, not Legal: the person can only read that one.
  await expect(page.getByRole('combobox', { name: 'Project' }).getByRole('option')).toHaveText(['Just for me', 'Marketing']);
  await page.getByLabel(/^Agent/).first().click();
  await expect(page.getByRole('listbox').getByRole('option')).toHaveCount(4);
  await page.keyboard.press('Escape');
  await page.getByRole('combobox', { name: 'Project' }).selectOption({ label: 'Marketing' });
  await page.getByLabel(/^Agent/).first().click();
  await expect(page.getByRole('listbox').getByRole('option')).toHaveText([/Research helper/, /Inbox helper/]);
});

test('a project member reads a colleague’s app but cannot change it', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installLibraryFixture(page);
  const mock = await installStoreMock(page, { projects: true });

  // The launcher shows it with the project it belongs to.
  await page.goto('/apps');
  const tile = page.getByTestId('app-tile').filter({ hasText: 'Team Journal' });
  await expect(tile).toContainText('Marketing');
  await tile.click();

  await expect(page).toHaveURL(new RegExp(`/apps/${TEAM_ID}$`));
  await expect(page.getByRole('heading', { level: 1, name: 'Team Journal' })).toBeVisible();
  await expect(page.getByTestId('managed-by')).toHaveText('Managed by Alice Novak');
  await expect(page.getByTestId('app-project')).toContainText('Marketing');
  const issues = page.getByTestId('health-issue');
  await expect(issues).toHaveCount(2);
  await expect(issues.getByRole('link', { name: 'Open task' })).toHaveCount(0);
  // The schedules are the colleague's: no link leads to one the reader cannot open.
  await expect(page.locator('a[href^="/schedules/"]')).toHaveCount(0);
  for (const name of ['Settings', 'Remove', 'Plan again', 'Review settings']) await expect(page.getByRole('button', { name })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Check again' })).toBeEnabled();
  const resources = page.getByRole('list', { name: 'What it set up' });
  await expect(resources.getByText('Research helper', { exact: true })).toBeVisible();
  await expect(resources).not.toContainText(/\batlas\b/);
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await capture(page, info, '18-app-reader');
  expect(mock.requests.filter((item) => item.method !== 'GET')).toEqual([]);
  expect(errors).toEqual([]);
});

/** The personal journal's entry document, as the Library reader serves it: the exact read names the app configuration. */
async function installEntryDocument(page: Page) {
  const entry = { ...libraryCatalog[0], id: ENTRY_ID, title: 'Journal', lineage_id: ENTRY_ID, revision: 1, app_configuration_id: PERSONAL_ID };
  await installLibraryRoutes(page, [...libraryCatalog, entry]);
}

test('an app tile shows the release icon and launches the entry document; the viewer menu leads to App details', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installLibraryFixture(page);
  await installStoreMock(page, { entry: true });
  await installEntryDocument(page);

  await page.goto('/apps');
  const tile = page.getByTestId('app-tile').filter({ hasText: 'Personal Journal' });
  await expect(tile.locator('img')).toHaveAttribute('src', /\/api\/v1\/store\/packages\/cognis\.journal\/versions\/[^/]+\/media\/media\/icon\.svg$/);
  await imagesLoaded(page);
  await expect(tile).toHaveAttribute('href', `/d/${ENTRY_ID}?from=apps`);
  // Right-click opens the menu instead of the browser's; the app without an entry has no separate Open.
  await tile.click({ button: 'right' });
  const menu = page.getByRole('menu', { name: 'Personal Journal options' });
  await expect(menu.getByRole('menuitem')).toHaveText(['Open', 'App details']);
  await expect(page.getByTestId('app-tile').filter({ hasText: 'Follow-up Journal' })).toHaveAttribute('href', `/apps/${FOLLOWUP_ID}`);
  await page.screenshot({ path: info.outputPath(`22-launcher-menu-${info.project.name}.png`) });
  await page.keyboard.press('Escape');
  await expect(menu).toBeHidden();

  await tile.click();
  await expect(page).toHaveURL(new RegExp(`/d/${ENTRY_ID}\\?from=apps$`));
  await expect(page.getByTestId('resource-reader')).toBeVisible();
  const appDetails = await menuItem(page, 'App details');
  await expect(appDetails).toBeVisible();
  await page.screenshot({ path: info.outputPath(`26-document-menu-app-details-${info.project.name}.png`), animations: 'disabled' });
  await appDetails.click();
  await expect(page).toHaveURL(new RegExp(`/apps/${PERSONAL_ID}$`));
  expect(errors).toEqual([]);
});

test('Make this an app: one sentence and one button, kinds and IDs under Details, then the review link', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installLibraryFixture(page);
  await installStoreMock(page);
  const { preview, result: made } = packages.make_app;
  const sentence = 'Káva becomes an app. It keeps your document, its data (coffee.json), 1 workflow and 1 schedule. Nothing is copied or deleted.';
  const coffee = { ...libraryCatalog[0], id: preview.document_id, lineage_id: preview.document_id, title: 'Káva', format: 'rich', revision: 1,
    project_id: null, project_name: null, project_icon: null, project_color: null, sharing: [] };
  await installLibraryRoutes(page, [...libraryCatalog, coffee]);
  await page.route(`**/api/v1/library/deliverables/${coffee.id}/content`, (route) => route.fulfill({ json: {
    deliverable_id: coffee.id, title: 'Káva', format: 'rich', status: 'delivered', lineage_id: coffee.id, revision: 1, version: 1,
    latest_deliverable_id: coffee.id, latest_revision: 1, revision_count: 1, is_latest: true, content: '# Káva\n\nCoffee on the shelf.',
    rich_payload: { type: 'report', title: 'Káva', metadata: { viewer_identity: { label: 'Káva', icon: { name: 'flag' }, accent: 'amber' } },
      blocks: [{ type: 'markdown', content: 'Coffee on the shelf.' }] } } }));
  const posted: unknown[] = [];
  await page.route('**/api/v1/package-apps**', (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/preview')) {
      expect(url.searchParams.get('document_id')).toBe(coffee.id);
      return route.fulfill({ json: preview });
    }
    posted.push(route.request().postDataJSON());
    return route.fulfill({ json: made });
  });
  let applied = false;
  await page.route(`**/api/v1/package-plans/${made.plan.plan_id}**`, (route) => {
    if (route.request().method() === 'GET') return route.fulfill({ json: made.plan });
    expect(route.request().postDataJSON()).toEqual({ plan_hash: made.plan.plan_hash });
    applied = true;
    return route.fulfill({ json: { plan_id: made.plan.plan_id, status: 'applied', configuration_id: PERSONAL_ID, applied_by_agent_id: null, operation_results: [] } });
  });

  await page.goto(`/d/${coffee.id}`);
  await expect(page.getByTestId('resource-reader')).toBeVisible();
  const makeItem = await menuItem(page, 'Make this an app');
  await expect(makeItem).toBeVisible();
  await page.screenshot({ path: info.outputPath(`30-document-menu-make-app-${info.project.name}.png`), animations: 'disabled' });
  await makeItem.click();

  const dialog = page.getByTestId('make-app-dialog');
  await expect(dialog.getByTestId('make-app-summary')).toHaveText(sentence);
  // Kinds, IDs and the uncertain writers wait under Details; the writers are not adopted by default.
  await expect(dialog.getByTestId('make-app-adopted').first()).toBeHidden();
  await expect(page.getByRole('button', { name: 'Make it an app' })).toBeVisible();
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await page.screenshot({ path: info.outputPath(`31-make-app-${info.project.name}.png`), animations: 'disabled' });
  await dialog.getByText('Details', { exact: true }).click();
  const adopted = dialog.getByTestId('make-app-adopted');
  await expect(adopted).toHaveCount(preview.adopts.length);
  for (const [index, item] of preview.adopts.entries()) await expect(adopted.nth(index)).toContainText(item.id);
  await expect(dialog.getByTestId('make-app-optional')).toHaveCount(preview.optional.length);
  for (const box of await dialog.getByTestId('make-app-optional').all()) await expect(box).not.toBeChecked();
  await page.screenshot({ path: info.outputPath(`32-make-app-details-${info.project.name}.png`), animations: 'disabled' });

  await page.getByRole('button', { name: 'Make it an app' }).click();
  await expect(page.getByRole('heading', { name: 'Káva is an app' })).toBeVisible();
  expect(posted).toEqual([{ document_id: coffee.id, include: [] }]);
  expect(applied).toBe(true);
  await expect(page.getByRole('link', { name: 'App details' })).toHaveAttribute('href', `/apps/${PERSONAL_ID}`);
  await page.screenshot({ path: info.outputPath(`33-made-app-${info.project.name}.png`), animations: 'disabled' });

  // The review link an agent gives for the plan it made reads the same way.
  applied = false;
  await page.goto(`/apps/review/${made.plan.plan_id}`);
  const review = page.getByTestId('plan-review');
  await expect(review.getByTestId('adoption-summary')).toHaveText(sentence);
  await expect(review.getByTestId('adopted-object').first()).toBeHidden();
  await expect(review.getByRole('button', { name: 'Make it an app' })).toBeVisible();
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await capture(page, info, '34-make-app-plan-review');
  await review.getByText('Details', { exact: true }).click();
  await expect(review.getByTestId('adopted-object')).toHaveCount(made.plan.operations.length);
  await capture(page, info, '35-make-app-plan-review-details');
  expect(errors).toEqual([]);
});

test('Make this an app is offered only for the person’s own Rich documents', async ({ page }) => {
  await installLibraryFixture(page);
  await installStoreMock(page);
  // A Markdown document of the person's own, and a Rich document someone shared with them.
  const shared = { ...libraryCatalog[0], id: 'dlv_shared_rich', lineage_id: 'dlv_shared_rich', format: 'rich', owner_email: 'colleague@cognis.test', is_readonly: true };
  await installLibraryRoutes(page, [...libraryCatalog, shared]);
  for (const id of ['dlv_library_design', 'dlv_shared_rich']) {
    await page.goto(`/d/${id}`);
    await expect(page.getByTestId('resource-reader')).toBeVisible();
    await expect(await menuItem(page, 'Copy document')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Make this an app' })).toHaveCount(0);
  }
});

test('the viewer menu offers App details only for an entry document', async ({ page }) => {
  await installLibraryFixture(page);
  await installStoreMock(page, { entry: true });
  await page.goto('/d/dlv_library_design');
  await expect(page.getByTestId('resource-reader')).toBeVisible();
  await expect(await menuItem(page, 'Copy document')).toBeVisible();
  await expect(page.getByRole('button', { name: 'App details' })).toHaveCount(0);
});

test('the dashboard Apps strip launches the entry document and keeps the menu one right-click away', async ({ page }, info) => {
  await installLibraryFixture(page);
  await installStoreMock(page, { entry: true });
  // The Apps strip is a phone surface; a desktop dashboard has the apps in its dock.
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/');
  // The home shows the strip directly, without a tab to choose.
  const strip = page.getByRole('navigation', { name: 'Apps' });
  await expect(strip).toHaveAttribute('data-testid', 'dashboard-app-strip');
  const tile = strip.getByTestId('app-tile').filter({ hasText: 'Personal Journal' });
  await expect(tile).toHaveAttribute('href', `/d/${ENTRY_ID}?from=apps`);
  await expect(tile.locator('img')).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('data-resolved-theme', 'dark');
  await page.screenshot({ path: info.outputPath(`23-control-center-apps-${info.project.name}.png`), animations: 'disabled' });
  await tile.click({ button: 'right' });
  await expect(page.getByRole('menu', { name: 'Personal Journal options' }).getByRole('menuitem')).toHaveText(['Open', 'App details']);
  await page.screenshot({ path: info.outputPath(`24-control-center-apps-menu-${info.project.name}.png`), animations: 'disabled' });
});

test('a long press on a phone opens the app menu without launching the app or selecting text', async ({ page }, info) => {
  test.skip(info.project.name !== 'chromium-phone', 'Touch only');
  await installLibraryFixture(page);
  await installStoreMock(page, { entry: true });
  await page.goto('/apps');
  const tile = page.getByTestId('app-tile').filter({ hasText: 'Personal Journal' });
  await expect(tile).toBeVisible();
  const box = (await tile.boundingBox())!;
  const point = { x: box.x + box.width / 2, y: box.y + box.height / 2, id: 1 };
  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] });
  await page.waitForTimeout(700);
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  const menu = page.getByRole('menu', { name: 'Personal Journal options' });
  await expect(menu.getByRole('menuitem')).toHaveText(['Open', 'App details']);
  await expect(page).toHaveURL(/\/apps$/);
  expect(await page.evaluate(() => window.getSelection()?.toString() ?? '')).toBe('');
  await page.screenshot({ path: info.outputPath(`25-launcher-long-press-menu-${info.project.name}.png`) });
  // A plain tap launches.
  await page.keyboard.press('Escape');
  await tile.tap();
  await expect(page).toHaveURL(new RegExp(`/d/${ENTRY_ID}\\?from=apps$`));
});

test('an executable app shows its trust line before Get, and an app is set up straight after', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installLibraryFixture(page);
  const mock = await installStoreMock(page, { instance: 'get' });

  // Discover lists it under Shared in this Cognis.
  await page.goto('/store');
  await expect(page.getByTestId('store-row').filter({ hasText: 'Shared in this Cognis' }).getByTestId('listing-card')).toHaveCount(2);

  await page.goto(`/store/${NOTES_ID}`);
  await expect(page.getByRole('heading', { level: 1, name: 'Notes' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Set up', exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'Get', exact: true }).click();
  const sheet = page.getByRole('dialog', { name: /Get Notes/ });
  await expect(sheet.getByTestId('get-trust')).toHaveText('This app runs its own programs on your agents’ computer. Get it only if you trust Alice.');
  await expect(sheet.getByRole('list', { name: 'What it can do after you get it' })).toContainText('Connects to the internet');
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await capture(page, info, '19-get-sheet');

  await sheet.getByRole('button', { name: 'Get', exact: true }).click();
  // Getting an app goes straight on to its setup.
  await expect(page.getByText('Set up Notes')).toBeVisible();
  await expect(page.getByLabel(/^Time zone/)).not.toHaveValue('');
  expect(mock.requests.find((item) => item.path.endsWith('/install'))!.body).toMatchObject({ version: '1.0.0', audience: { type: 'user' } });
  expect(errors).toEqual([]);
});

/** The account's preference decides the theme: these captures are Dark. */
async function useDarkTheme(page: Page) {
  const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
  preferences.display.theme = 'dark';
  await page.route('**/api/v1/user-preferences', (route) => route.fulfill({ json: preferences }));
}

test('Discover lists Cognis Store apps with their source and verified publisher', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installLibraryFixture(page);
  await useDarkTheme(page);
  await installStoreMock(page, { official: 'ok' });
  await page.goto('/store');
  await expect(page.locator('html')).toHaveAttribute('data-resolved-theme', 'dark');

  // The hero shows the store's heroes in the server's order; the bundled Journal is not among them.
  const hero = page.getByTestId('store-hero');
  await expect(hero).toHaveAttribute('data-package', 'acme.ledger');
  await expect(page.getByTestId('store-hero-carousel').getByRole('tab')).toHaveText(['Ledger', 'Notes']);
  const row = page.getByTestId('store-row').filter({ hasText: 'New on Cognis Store' });
  await expect(row.getByTestId('listing-card')).toHaveText(['Ledger', 'Notes']);
  await expect(row.getByTestId('listing-action')).toHaveText(['Requires Cognis 99.0.0', 'Get']);
  await expect(row.getByLabel('Verified publisher')).toHaveCount(2);
  await expect(page.getByTestId('store-comes-with-cognis')).toContainText('Journal');
  await expect(page.getByTestId('store-unreachable')).toHaveCount(0);
  await imagesLoaded(page);
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await capture(page, info, '22-store-row');

  await page.getByRole('radio', { name: 'Yours' }).click();
  await expect(page.getByTestId('installed-row')).toContainText('Comes with Cognis 99.0.0');
  expect(errors).toEqual([]);
});

test('a store app is got for the version shown, with its digest', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installLibraryFixture(page);
  await useDarkTheme(page);
  const mock = await installStoreMock(page, { official: 'ok' });
  await page.goto(`/store/${STORE_SKILL_ID}`);
  const header = page.getByTestId('product-header');
  await expect(header).toContainText('Cognis Store');
  await expect(header.getByLabel('Verified publisher')).toBeVisible();
  await expect(header.getByTestId('publisher-avatar').locator('img')).toHaveAttribute('src', '/api/v1/store/media/publisher/acme');
  await imagesLoaded(page);
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await capture(page, info, '23-store-product');

  await header.getByRole('button', { name: 'Get', exact: true }).click();
  await page.getByRole('dialog', { name: /Get Notes/ }).getByRole('button', { name: 'Get', exact: true }).click();
  await expect(page.getByTestId('store-notice')).toHaveText('You have Notes. Your agents can use it now.');
  expect(mock.requests.find((item) => item.path.endsWith('/install'))!.body)
    .toEqual({ version: '1.0.0', audience: { type: 'user' }, release_digest: STORE_SKILL_DIGEST });
  expect(errors).toEqual([]);
});

test('a version that needs a newer Cognis is shown with Get disabled', async ({ page }, info) => {
  await installLibraryFixture(page);
  await useDarkTheme(page);
  await installStoreMock(page, { official: 'ok' });
  await page.goto(`/store/${STORE_BLOCKED_ID}`);
  const button = page.getByRole('button', { name: 'Requires Cognis 99.0.0' });
  await expect(button).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Get', exact: true })).toHaveCount(0);
  await imagesLoaded(page);
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await capture(page, info, '24-requires-cognis');
});

test('an unreachable store is one quiet line above the other apps', async ({ page }) => {
  await installLibraryFixture(page);
  await installStoreMock(page, { official: 'unreachable' });
  await page.goto('/store');
  await expect(page.getByTestId('store-unreachable')).toHaveText("Cognis Store isn't reachable right now");
  await expect(page.getByTestId('store-row')).toHaveText([/^Shared in this Cognis/]);
  await expect(page.getByTestId('store-comes-with-cognis')).toContainText('Journal');
  await expect(page.getByTestId('store-hero')).toHaveCount(0);
  await expect(page.getByRole('heading', { name: 'New on Cognis Store' })).toHaveCount(0);
});

test('a disabled store leaves no trace in the store', async ({ page }) => {
  await installLibraryFixture(page);
  await installStoreMock(page, { official: 'disabled' });
  await page.goto('/store');
  await expect(page.getByTestId('store-comes-with-cognis')).toBeVisible();
  await expect(page.getByTestId('store-hero')).toHaveCount(0);
  await expect(page.getByTestId('store-unreachable')).toHaveCount(0);
  await expect(page.getByText('Cognis Store')).toHaveCount(0);
});

test('bundled update is visible across Apps and Store and opens the upgraded dashboard', async ({ page }) => {
  await installLibraryFixture(page);
  const mock = await installStoreMock(page, { bundledUpdate: true, entry: true });
  const href = `/store/${PACKAGE_ID}`;
  await page.goto('/apps');
  const badge = page.getByTestId('app-tile-update');
  await expect(badge).toBeVisible();
  await expect(badge).toHaveAttribute('href', href);
  await page.goto('/store');
  const yours = page.getByTestId('store-your-apps').getByTestId('app-tile-update');
  await expect(yours).toBeVisible();
  await expect(yours).toHaveAttribute('href', href);
  await page.goto('/store?tab=installed');
  await expect(page.getByTestId('installed-row').getByRole('link', { name: 'Update to 1.4.4' })).toHaveAttribute('href', href);
  await page.goto(`/apps/${PERSONAL_ID}`);
  await page.getByTestId('app-update').click();
  await expect(page).toHaveURL(href);
  const update = page.getByRole('button', { name: 'Update to 1.4.4' });
  await expect(update).toBeVisible();
  await update.click();
  await expect(page).toHaveURL(new RegExp(`/d/${ENTRY_ID}\\?from=apps$`));
  expect(mock.requests.filter(r => r.method === 'POST' && /\/(update|package-plans|apply)$/.test(r.path)).map(r => r.body)).toEqual([
    { action: 'configure', package_id: PACKAGE_ID, configuration_id: PERSONAL_ID },
    { plan_hash: packages.plans.new.plan_hash },
  ]);
  await page.goto(`/apps/${PERSONAL_ID}`);
  await expect(page.getByTestId('app-header')).toContainText('1.4.4');
  await expect(page.getByTestId('app-update')).toHaveCount(0);
});

test('update badge upgrades the saved app and opens its dashboard', async ({ page }) => {
  await installLibraryFixture(page);
  const mock = await installStoreMock(page, { instance: 'clean', entry: true });
  await page.goto('/apps');
  await page.getByTestId('app-tile-update').click();
  await page.getByTestId('update-available').getByRole('button').click();
  await expect.poll(() => mock.requests.find(r => r.path.endsWith('/package-plans'))?.body).toEqual({
    action: 'configure', package_id: NOTES_ID, configuration_id: 'pcfg_notes',
  });
  await expect(page).toHaveURL(new RegExp(`/d/${ENTRY_ID}\\?from=apps$`));
  expect(mock.requests.find(r => r.path.endsWith('/apply'))?.body).toEqual({ plan_hash: packages.plans.new.plan_hash });
});

test('update badge survives a failed apply even after the Store release changed', async ({ page }) => {
  await installLibraryFixture(page);
  await installStoreMock(page, { instance: 'clean', apply: 'failed' });
  await page.goto(`/store/${NOTES_ID}`);
  await page.getByTestId('update-available').getByRole('button').click();
  await expect(page.getByTestId('plan-review')).toContainText('Applying stopped at the first failure.');
  await page.goto('/apps');
  await page.getByTestId('app-tile-update').click();
  await expect(page.getByRole('button', { name: 'Update to 1.1.0' })).toBeVisible();
});

test('an update that can do more waits for the person’s OK, with what changes', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installLibraryFixture(page);
  const mock = await installStoreMock(page, { instance: 'update' });

  // The person's Notes app carries an Update badge in the launcher and in the Store's Your apps row.
  await page.goto('/apps');
  await expect(page.getByTestId('app-tile-update')).toHaveCount(1);
  await expect(page.getByTestId('app-tile-update')).toHaveAccessibleName('Update Notes');
  await page.goto('/store');
  const yours = page.getByTestId('store-your-apps');
  await expect(yours.getByTestId('app-tile')).toHaveText([/Follow-up Journal/, /Notes/, /Personal Journal/]);
  await imagesLoaded(page);
  await capture(page, info, '20-your-apps-update');
  await yours.getByTestId('app-tile-update').click();
  await expect(page).toHaveURL(new RegExp(`/store/${NOTES_ID}$`));
  const panel = page.getByTestId('update-needs-ok');
  await expect(panel).toContainText('Version 1.1.0 can do more than 1.0.0. It only takes effect after you accept.');
  const after = panel.getByRole('list', { name: 'What it can do after the update' });
  await expect(after).toContainText('Creates documents');
  await expect(after).toContainText('cdn.example.org (new)');
  await expect(panel.getByRole('list', { name: 'What it can do now' })).not.toContainText('Creates documents');
  await expect(page.getByTestId('store-audiences')).toContainText('Update to 1.1.0 needs your OK');
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await capture(page, info, '20-update-needs-ok');

  expect(mock.requests).not.toContainEqual(expect.objectContaining({ path: '/api/v1/package-plans' }));
  await panel.getByRole('button', { name: 'Update', exact: true }).click();
  await expect(page).toHaveURL(/\/apps\/pcfg_notes$/);
  await page.goto(`/store/${NOTES_ID}`);
  await expect(page.getByTestId('update-needs-ok')).toHaveCount(0);
  await expect(page.getByTestId('store-audiences')).toContainText('Version 1.1.0');
  expect(mock.requests.find((item) => item.path.endsWith('/update'))!.body).toEqual({ version: '1.1.0', accept: true, expected: [{ audience: { type: 'user', id: null }, from_version: '1.0.0' }] });
  expect(errors).toEqual([]);
});

test('the publisher chooses who can see the app', async ({ page }, info) => {
  await installLibraryFixture(page);
  await installStoreMock(page, { instance: 'update', projects: true });

  await page.goto(`/store/${NOTES_ID}`);
  const controls = page.getByTestId('publisher-controls');
  await expect(controls.getByRole('radio', { name: 'Everyone' })).toBeChecked();
  await controls.getByRole('radio', { name: 'Projects' }).check();
  // Only projects the person works in: Marketing, not the one they can only read.
  await expect(controls.getByRole('checkbox', { name: 'Marketing' })).toBeVisible();
  await expect(controls.getByRole('checkbox', { name: 'Legal' })).toHaveCount(0);
  await controls.getByRole('checkbox', { name: 'Marketing' }).check();
  await expect(controls.getByRole('button', { name: 'Save' })).toBeEnabled();
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await capture(page, info, '21-publisher-controls');
});

test('an admin turns Cognis Store off and changes its address on the Settings page', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installLibraryFixture(page);
  await useDarkTheme(page);
  const row = (key: string, label: string, value: boolean | string, description: string) => ({
    key, label, description, value, default_value: value, category: 'packages', section: 'official_store',
    value_type: typeof value === 'boolean' ? 'boolean' : 'string', options: null, minimum: null, maximum: null, unit: null,
    is_overridden: false, apply_scope: 'hot', updated_by: null, updated_at: null,
  });
  const settings = [row('packages.official_store.enabled', 'Use Cognis Store', true,
    'Turning this off stops all contact with Cognis Store. Apps you already have keep working.'),
  row('packages.official_store.url', 'Store address', 'https://store.cognis.run', 'Address of Cognis Store: an https origin without a path. Everything fetched from it must verify against the store keys built into Cognis.')];
  const writes: { path: string; body: unknown }[] = [];
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { email: 'owner@cognis.test', name: 'Owner', role: 'admin' } }));
  await page.route((url) => url.pathname.startsWith('/api/v1/settings/packages.'), (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const body = request.postDataJSON() as { value: unknown };
    writes.push({ path, body });
    const item = settings.find((entry) => path.endsWith(entry.key))!;
    return route.fulfill({ json: { ...item, value: body.value, is_overridden: true } });
  });
  await page.route((url) => url.pathname === '/api/v1/settings', (route) => route.fulfill({ json: [{ category: 'packages', items: settings }] }));
  await page.goto('/settings?tab=system');

  const section = page.getByRole('region', { name: 'Cognis Store' });
  await expect(section.getByText('Turning this off stops all contact with Cognis Store. Apps you already have keep working.').first()).toBeVisible();
  await expect(section.getByRole('textbox', { name: 'Store address' })).toHaveValue('https://store.cognis.run');
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await section.scrollIntoViewIfNeeded();
  await capture(page, info, '25-settings-store');

  await section.getByRole('checkbox', { name: 'Use Cognis Store' }).uncheck();
  await section.locator('[data-setting-key="packages.official_store.enabled"]').getByRole('button', { name: 'Apply' }).click();
  await expect.poll(() => writes).toEqual([{ path: '/api/v1/settings/packages.official_store.enabled', body: { value: false } }]);
  expect(errors).toEqual([]);
});

/** Store look in a theme family: the catalog and the Car service book page, with the app art that keeps its own colours. */
async function showcaseIn(page: Page, family: string, theme: 'light' | 'dark') {
  const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
  preferences.display.theme = theme;
  preferences.display.theme_family = family as typeof preferences.display.theme_family;
  await page.route('**/api/v1/user-preferences', (route) => route.fulfill({ json: preferences }));
  // Captures show the first slide: the hero does not move on by itself while they are taken.
  await page.emulateMedia({ reducedMotion: 'reduce' });
}

test('the store and a product page show the app art, phone panels first, in every theme family', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installLibraryFixture(page);
  await installStoreMock(page, { official: 'ok', showcase: true });
  test.setTimeout(180_000);
  const matrix = [['classic', 'light'], ['classic', 'dark'], ['porcelain', 'light'], ['porcelain', 'dark'], ['paper', 'light'], ['paper', 'dark'], ['gruvbox', 'dark']] as const;
  for (const [family, theme] of matrix) {
    // The latest route wins: each pass saves another theme in the account's preferences.
    await showcaseIn(page, family, theme);
    await page.goto('/store');
    await expect(page.locator('html')).toHaveAttribute('data-theme-family', family);
    await expect(page.locator('html')).toHaveAttribute('data-resolved-theme', theme);
    const hero = page.getByTestId('store-hero');
    await expect(hero).toHaveAttribute('data-package', CAR_ID);
    await expect(page.getByRole('button', { name: 'Play the slides' })).toBeVisible();
    await expect(page.getByTestId('store-row').first().getByTestId('listing-card')).toHaveText(['Car service book', 'Coffee brewer', 'Family tree', 'Ledger', 'Notes']);
    await imagesLoaded(page);
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await capture(page, info, `30-store-${family}-${theme}`);

    await page.goto(`/store/${CAR_ID}`);
    await expect(page.getByRole('heading', { level: 1, name: 'Car service book' })).toBeVisible();
    const shots = page.getByTestId('screenshots').locator('li');
    await expect(shots).toHaveCount(6);
    // The publisher lists the desktop capture first; the page puts the phone panels first once it knows their shape.
    await expect(shots.last()).toHaveAttribute('data-shape', 'wide', { timeout: 10_000 });
    await expect(page.getByTestId('screenshots').locator('img').first()).toHaveAttribute('alt', 'Every car at a glance');
    await expect(page.getByTestId('screenshots').locator('img').last()).toHaveAttribute('alt', 'The garage on a wide screen');
    await expect(page.getByTestId('product-what-you-get').getByRole('listitem')).toHaveCount(4);
    const phone = info.project.name === 'chromium-phone';
    // A phone keeps the strip for the phone panels and shows the desktop capture below it, as a figure.
    await expect(page.getByTestId('screenshots-computer')).toBeVisible({ visible: phone });
    if (phone) await expect(page.getByTestId('screenshots-computer').getByRole('figure')).toContainText('On a computer');
    await imagesLoaded(page);
    // Load the screenshots outside the viewport too, so each one is measured with its real size.
    const screenshots = page.locator('[data-testid="screenshots"] img, [data-testid="screenshots-computer"] img');
    await screenshots.evaluateAll((images) => images.forEach((image) => { (image as HTMLImageElement).loading = 'eager'; }));
    await expect.poll(() => screenshots.evaluateAll((images) => images.every((image) => (image as HTMLImageElement).complete && (image as HTMLImageElement).naturalWidth > 0))).toBe(true);
    // Each visible card is as tall as its image (no stretched card, no empty frame), and a 390 strip holds no landscape image.
    const cards = await page.locator('[data-testid="screenshots"] li, [data-testid="screenshots-computer"] figure').evaluateAll((items) => items
      .filter((item) => (item as HTMLElement).offsetParent !== null)
      .map((item) => {
        const image = item.querySelector('img')!;
        const card = item.querySelector('.store-shot')!.getBoundingClientRect();
        const caption = item.querySelector('figcaption')?.getBoundingClientRect().height ?? 0;
        return { inStrip: item.tagName === 'LI', landscape: image.naturalWidth > image.naturalHeight, item: item.getBoundingClientRect().height, card: card.height, image: image.getBoundingClientRect().height, caption };
      }));
    expect(cards.filter((card) => card.inStrip)).toHaveLength(phone ? 5 : 6);
    if (phone) expect(cards.filter((card) => card.inStrip && card.landscape)).toEqual([]);
    for (const card of cards) {
      expect(card.card).toBeLessThanOrEqual(card.image + 1);
      // The figure adds its caption and the gap above it.
      expect(card.item).toBeLessThanOrEqual(card.image + card.caption + 8 + 1);
    }
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await capture(page, info, `31-product-${family}-${theme}`);
    if (!phone) {
      // The end of the strip, where the desktop capture sits in its 16:10 frame.
      await page.getByTestId('screenshots').evaluate((strip) => { strip.scrollLeft = strip.scrollWidth; });
      await page.getByRole('region', { name: 'Screenshots' }).screenshot({ path: info.outputPath(`32-product-strip-end-${family}-${theme}-${info.project.name}.png`) });
    }
  }
  expect(errors).toEqual([]);
});
