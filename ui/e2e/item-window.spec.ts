import { expect, test, type Page } from '@playwright/test';

/**
 * An item list's detail panel and its "more" menu inside a dashboard window: they stay inside the window, the title
 * is fully visible below the title bar, and the menu opens again after the window is resized.
 * Set ITEM_WINDOW_SHOTS=<dir> to write a capture of each state.
 */
const SHOTS = process.env.ITEM_WINDOW_SHOTS;

async function boxes(page: Page) {
  const box = async (selector: string) => (await page.locator(selector).first().boundingBox())!;
  return {
    window: await box('[data-window-key]'),
    titleBar: await box('[data-testid^="workspace-window-drag-"]'),
    title: await box('.item-detail-title'),
  };
}

async function shot(page: Page, name: string): Promise<void> {
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` });
}

async function openFixture(page: Page, scenario = 'item'): Promise<void> {
  await page.route((url) => url.pathname.startsWith('/api/'), (route) => {
    const body = route.request().url().endsWith('/auth/me') ? { email: 'owner@cognis.test', role: 'user' } : {};
    return route.fulfill({ json: body });
  });
  await page.goto(`/?scenario=${scenario}`);
  await expect(page.locator('.item-detail-title')).toBeVisible();
  await page.waitForTimeout(600); // the window's open animation scales it until then
}

const inside = (inner: { x: number; y: number; width: number; height: number }, outer: { x: number; y: number; width: number; height: number }) =>
  inner.x >= outer.x - 0.5 && inner.y >= outer.y - 0.5
  && inner.x + inner.width <= outer.x + outer.width + 0.5 && inner.y + inner.height <= outer.y + outer.height + 0.5;

let menuShots = 0;

async function expectMenuInsideWindow(page: Page): Promise<void> {
  await page.getByTestId('item-detail-more').click();
  const menu = page.locator('[data-anchored-panel]');
  await expect(menu).toBeVisible();
  await shot(page, `menu-${menuShots++}`);
  const { window } = await boxes(page);
  const box = (await menu.boundingBox())!;
  expect(inside(box, window), `menu ${JSON.stringify(box)} inside window ${JSON.stringify(window)}`).toBe(true);
  // The menu is clickable where it is drawn, not clipped: its entry is the topmost element at its centre.
  const entry = menu.getByRole('menuitem').first();
  const entryBox = (await entry.boundingBox())!;
  const top = await page.evaluate(([x, y]) => document.elementFromPoint(x, y)?.closest('[role="menuitem"]') !== null, [entryBox.x + entryBox.width / 2, entryBox.y + entryBox.height / 2]);
  expect(top).toBe(true);
  // The menu title stays on one line inside the menu.
  const heading = menu.locator('.item-menu-title');
  expect((await heading.boundingBox())!.height).toBeLessThan(28);
  await page.getByTestId('item-detail-more').click();
  await expect(menu).toBeHidden();
}

async function resizeWindow(page: Page, dx: number, dy: number): Promise<void> {
  const handle = (await page.locator('[data-testid^="workspace-window-resize-"]').boundingBox())!;
  const x = handle.x + handle.width / 2, y = handle.y + handle.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + dx / 2, y + dy / 2, { steps: 4 });
  await page.mouse.move(x + dx, y + dy, { steps: 4 });
  await page.mouse.up();
  await page.waitForTimeout(400);
}

test('the detail panel and its menu stay inside the window, also after it is resized', async ({ page }) => {
  await openFixture(page);
  await shot(page, 'open');
  const { window, titleBar, title } = await boxes(page);
  // The title is not under the title bar and not cut off by the window.
  expect(title.y).toBeGreaterThanOrEqual(titleBar.y + titleBar.height - 0.5);
  expect(inside(title, window)).toBe(true);
  expect(title.height).toBeGreaterThan(20);

  await expectMenuInsideWindow(page);
  await resizeWindow(page, -380, -160);
  await shot(page, 'resized');
  await expectMenuInsideWindow(page);
  const after = await boxes(page);
  expect(inside(after.title, after.window)).toBe(true);
  expect(after.title.y).toBeGreaterThanOrEqual(after.titleBar.y + after.titleBar.height - 0.5);
});

test('a narrow window keeps the panel and its menu inside it', async ({ page }) => {
  await openFixture(page);
  await resizeWindow(page, 400 - (await boxes(page)).window.width, 0);
  await shot(page, 'narrow');
  const narrow = await boxes(page);
  expect(narrow.window.width).toBeLessThanOrEqual(420);
  expect(inside(narrow.title, narrow.window)).toBe(true);
  expect(narrow.title.y).toBeGreaterThanOrEqual(narrow.titleBar.y + narrow.titleBar.height - 0.5);
  const panel = (await page.locator('.item-detail-panel').boundingBox())!;
  expect(inside(panel, narrow.window)).toBe(true);
  await expectMenuInsideWindow(page);
});

test('an open menu moves with its window and goes when the window is minimized', async ({ page }) => {
  await openFixture(page);
  const trigger = page.getByTestId('item-detail-more');
  await trigger.click();
  const menu = page.locator('[data-anchored-panel]');
  await expect(menu).toBeVisible();
  const gap = async () => (await menu.boundingBox())!.y - (await trigger.boundingBox())!.y;
  const before = await gap();
  const bar = (await page.locator('[data-testid^="workspace-window-drag-"]').boundingBox())!;
  await page.mouse.move(bar.x + 60, bar.y + bar.height / 2);
  await page.mouse.down();
  await page.mouse.move(bar.x + 160, bar.y + 90, { steps: 6 });
  await page.mouse.up();
  await page.waitForTimeout(400);
  // Either the press outside closed it, or it travelled with the window: never left behind.
  if (await menu.isVisible()) expect(Math.abs((await gap()) - before)).toBeLessThan(1);
  if (!(await menu.isVisible())) await trigger.click();
  await expect(menu).toBeVisible();
  await page.locator('[data-testid^="workspace-window-minimize-"]').click();
  await expect(menu).toBeHidden();
});

test('on a phone the sheet is a bottom sheet and its menu keeps opening after a rotation', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openFixture(page, 'item-phone');
  await shot(page, 'phone');
  const title = (await page.locator('.item-detail-title').boundingBox())!;
  const sheet = (await page.locator('.item-detail-panel').boundingBox())!;
  expect(inside(title, { x: 0, y: 0, width: 390, height: 844 })).toBe(true);
  expect(inside(sheet, { x: 0, y: 0, width: 390, height: 844 })).toBe(true);
  for (const size of [{ width: 390, height: 844 }, { width: 844, height: 390 }, { width: 390, height: 844 }]) {
    await page.setViewportSize(size);
    await page.waitForTimeout(300);
    await page.getByTestId('item-detail-more').click();
    const menu = page.getByRole('menu').first();
    await expect(menu).toBeVisible();
    const box = (await menu.boundingBox())!;
    expect(inside(box, { x: 0, y: 0, ...size })).toBe(true);
    await page.getByRole('menuitem').first().click();
    await expect(menu).toBeHidden();
  }
});
