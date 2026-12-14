import { expect, test, type Page } from '@playwright/test';

// Car pictures: an SVG per media key, served instead of the controller's media route.
const COLORS: Record<string, string> = { '1': '#2f6f9f', '2': '#8a3b2e', '3': '#5d6b3a' };
const SHOTS = process.env.GALLERY_SCREENSHOTS;

async function open(page: Page) {
  await page.route('**/api/v1/deliverables/*/media/**', async (route) => {
    const digit = /media_(\d)/.exec(route.request().url())?.[1] ?? '1';
    const color = COLORS[digit] ?? '#555';
    await route.fulfill({ contentType: 'image/svg+xml', body:
      `<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="800" viewBox="0 0 1200 800">`
      + `<defs><linearGradient id="g" x2="0" y2="1"><stop offset="0" stop-color="#cfe3f3"/><stop offset="1" stop-color="#f3efe6"/></linearGradient></defs>`
      + `<rect width="1200" height="800" fill="url(#g)"/><rect y="600" width="1200" height="200" fill="#9a9a92"/>`
      + `<path d="M230 560 L320 420 Q350 380 410 380 L760 380 Q820 380 860 430 L960 520 Q1010 530 1010 580 L1010 620 L190 620 L190 580 Q190 560 230 560 Z" fill="${color}"/>`
      + `<path d="M360 430 L420 400 L590 400 L590 500 L330 500 Z M620 400 L760 400 Q800 400 830 440 L880 500 L620 500 Z" fill="#dfeaf2"/>`
      + `<circle cx="340" cy="620" r="62" fill="#222"/><circle cx="340" cy="620" r="26" fill="#bbb"/>`
      + `<circle cx="860" cy="620" r="62" fill="#222"/><circle cx="860" cy="620" r="26" fill="#bbb"/></svg>` });
  });
  await page.goto('/e2e/fixtures/rich-gallery/index.html');
  const gallery = page.getByRole('region', { name: 'Your cars' });
  // The first load compiles the dev bundle.
  await expect(gallery.getByText('Škoda Octavia Combi')).toBeVisible({ timeout: 60_000 });
  return gallery;
}

async function noSidewaysScroll(page: Page) {
  const overflow = await page.evaluate(() => {
    const roots = [document.documentElement, document.getElementById('app')!, ...document.querySelectorAll<HTMLElement>('[data-rich-block-type="gallery"]')];
    return Math.max(...roots.map(element => element.scrollWidth - element.clientWidth));
  });
  expect(overflow).toBeLessThanOrEqual(0);
}

test('tapping a car sets the single-select car and its page changes', async ({ page }) => {
  const gallery = await open(page);
  const selected = page.locator('[data-rich-block-type="metric"]');
  await expect(selected).toContainText('Škoda Fabia');
  // One column on phones, several side by side on a desktop.
  const cards = gallery.locator('li');
  const [first, second] = await Promise.all([cards.nth(0).boundingBox(), cards.nth(1).boundingBox()]);
  if ((page.viewportSize()?.width ?? 1440) < 600) expect(second!.y).toBeGreaterThan(first!.y);
  else expect(second!.y).toBe(first!.y);
  // A missing picture is a placeholder in the same 4:3 frame, never a broken image.
  await expect(gallery.locator('[data-gallery-placeholder]')).toHaveCount(1);
  // A sold car is not one of the options: no link.
  await expect(gallery.getByRole('button', { name: /Old Felicia/ })).toHaveCount(0);
  await expect(gallery.getByText('Old Felicia')).toBeVisible();
  await noSidewaysScroll(page);
  for (const colorScheme of SHOTS ? ['light', 'dark'] as const : []) {
    await page.emulateMedia({ colorScheme });
    // Let the theme switch repaint before capturing.
    await page.waitForTimeout(500);
    await page.evaluate(() => document.getElementById('app')!.scrollTo(0, 0));
    await page.screenshot({ path: `${SHOTS}/gallery-${test.info().project.name}-${colorScheme}-top.png` });
    await gallery.evaluate(element => element.scrollIntoView({ block: 'start' }));
    // The document header collapses on scroll; capture after its transition and the scroll indicators fade.
    await page.waitForTimeout(1500);
    await page.screenshot({ path: `${SHOTS}/gallery-${test.info().project.name}-${colorScheme}-cards.png` });
  }

  await gallery.getByRole('button', { name: 'Škoda Octavia Combi, Oil change due, 2019 · 84 000 km' }).click();
  await expect(selected).toContainText('Škoda Octavia Combi');
  await expect.poll(() => page.evaluate(() => (window as unknown as { __galleryParams: Record<string, unknown> }).__galleryParams.car)).toBe('c1');
});

test('without a link a tap enlarges the picture', async ({ page }) => {
  await open(page);
  const pictures = page.getByRole('region', { name: 'Pictures' });
  await pictures.getByRole('button', { name: 'Škoda Fabia, 2015 · 132 000 km' }).click();
  const viewer = page.getByRole('dialog');
  // The shared viewer is a lazy chunk; the dev server compiles it on first use.
  await expect(viewer).toBeVisible({ timeout: 30_000 });
  await expect(viewer).toContainText('Škoda Fabia');
  await noSidewaysScroll(page);
});
