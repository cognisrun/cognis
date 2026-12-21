import { expect, test, type Page } from '@playwright/test';
import { installLibraryFixture } from './library-fixture';
import { DEFAULT_USER_PREFERENCES } from '../src/lib/user-preferences';
import { ENTRY_ID, installStoreMock } from './store-mock';

test.beforeEach(({}, info) => {
  test.skip(info.project.name !== 'chromium-phone', 'The bottom bar is a phone surface');
});

async function openWithTheme(page: Page, path: string, theme: 'light' | 'dark') {
  await installLibraryFixture(page);
  await installStoreMock(page, { entry: true });
  const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
  preferences.display.theme = theme;
  await page.route('**/api/v1/user-preferences', (route) => route.fulfill({ json: preferences }));
  await page.goto(path);
  await expect(page.locator('html')).toHaveAttribute('data-resolved-theme', theme);
  return page.getByRole('navigation', { name: 'Primary' });
}

for (const theme of ['light', 'dark'] as const) {
  test(`the bar switches between the five areas and marks Apps on /apps (${theme})`, async ({ page }, info) => {
    const bar = await openWithTheme(page, '/apps', theme);
    await expect(bar.getByRole('link')).toHaveText(['Chat', 'Apps', 'Tasks', 'Projects', 'Dashboard']);
    await expect(bar.locator('a[aria-current="page"]')).toHaveText('Apps');
    await expect.poll(() => page.evaluate(() => [...document.images].every((image) => image.complete && image.naturalWidth > 0))).toBe(true);
    await page.screenshot({ path: info.outputPath(`bottom-nav-apps-390-${theme}.png`), animations: 'disabled' });
  });
}

test('every label fits its slot from 320 to 430 px', async ({ page }) => {
  const bar = await openWithTheme(page, '/apps', 'dark');
  for (const width of [320, 360, 390, 430]) {
    await page.setViewportSize({ width, height: 800 });
    const fit = await bar.getByRole('link').evaluateAll((links) => links.map((link) => {
      const label = link.querySelector('span')!;
      const slot = link.getBoundingClientRect();
      const text = label.getBoundingClientRect();
      return { width: slot.width, fits: label.scrollWidth <= label.clientWidth && text.left >= slot.left && text.right <= slot.right };
    }));
    expect(fit, `${width}px`).toHaveLength(5);
    for (const entry of fit) expect(entry.fits, `${width}px`).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
  }
});

test('an app document opened from Apps keeps Apps selected, a plain document does not', async ({ page }) => {
  const bar = await openWithTheme(page, '/apps', 'dark');
  await page.getByTestId('app-tile').filter({ hasText: 'Personal Journal' }).click();
  await expect(page).toHaveURL(new RegExp(`/d/${ENTRY_ID}\\?from=apps$`));
  await expect(bar.locator('a[aria-current="page"]')).toHaveText('Apps');
  await page.goto('/d/dlv_library_design');
  await expect(bar.locator('a[aria-current="page"]')).toHaveCount(0);
});

test('Settings is one tap from the menu', async ({ page }) => {
  const bar = await openWithTheme(page, '/apps', 'dark');
  await expect(bar.getByRole('link', { name: 'Settings' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Open navigation' }).click();
  const menu = page.getByRole('dialog', { name: 'Navigation menu' });
  await menu.getByRole('link', { name: 'Settings' }).click();
  await expect(page).toHaveURL(/\/settings/);
});
