import { expect, test, type Locator, type Page } from '@playwright/test';
import { centre, drag, setup } from './ios-fixture';

/**
 * iOS-style gestures at 390 wide: a bottom sheet drags down to dismiss, and a pushed page swipes back from the
 * left edge. Playwright has no real touch drag for WebKit, so the fingers are synthesised TouchEvents (what iOS
 * delivers) dispatched on the element under the start point, with real time between the moves.
 */
test.use({ serviceWorkers: 'block' });

const DRAFT = 'Please review the nightly backup report';
const SHEET = { selector: '[role="dialog"] > div:last-child', axis: 'y' } as const;
const PAGE = { selector: '[data-app-content="true"]', axis: 'x' } as const;


const sheetTransform = (page: Page) => page.getByRole('dialog', { name: 'New conversation', exact: true })
  .locator('> div').last().evaluate((panel) => new DOMMatrix(getComputedStyle(panel).transform).m42);

async function openComposer(page: Page) {
  await page.keyboard.press('Meta+Shift+k');
  const dialog = page.getByRole('dialog', { name: 'New conversation', exact: true });
  await expect(page.getByTestId('quick-chat-input')).toBeFocused();
  await expect(dialog).toBeVisible();
  // The sheet has finished flying in.
  await expect.poll(() => sheetTransform(page)).toBe(0);
  return dialog;
}

const grabber = (dialog: Locator) => dialog.locator('[data-sheet-drag-surface]').first();

test('a sheet dragged down past a quarter of its height closes, a short drag springs back', async ({ page }) => {
  await setup(page);
  const dialog = await openComposer(page);
  const from = await centre(grabber(dialog));

  // A short, slow drag: the sheet follows the finger and then springs back, still open.
  const slow = await drag(page, { from, dx: 0, dy: 30, steps: 6, stepMs: 40, holdMs: 120, follow: SHEET });
  expect(slow.peak, 'the sheet follows the finger').toBeGreaterThan(15);
  expect(slow.prevented, 'the page does not scroll along').toBe(true);
  await expect.poll(() => sheetTransform(page)).toBe(0);
  await expect(dialog).toBeVisible();

  // Past a quarter of the height, then a pause so it is the distance and not a flick that closes it.
  const height = (await dialog.locator('> div').last().boundingBox())!.height;
  await drag(page, { from, dx: 0, dy: Math.ceil(height * 0.3), steps: 10, stepMs: 40, holdMs: 150 });
  await expect(dialog).toBeHidden();
});

test('a fast flick closes a sheet that moved only a little', async ({ page }) => {
  await setup(page);
  const dialog = await openComposer(page);
  await drag(page, { from: await centre(grabber(dialog)), dx: 0, dy: 50, steps: 5, stepMs: 8 });
  await expect(dialog).toBeHidden();
});

test('scrolled content scrolls instead of moving the sheet; at the top the same drag moves and closes it', async ({ page }) => {
  await setup(page);
  const dialog = await openComposer(page);
  const surface = dialog.getByTestId('sheet-content-surface');
  // Content that overflows the sheet: a spacer after the composer.
  await surface.evaluate((element) => {
    const spacer = document.createElement('div');
    spacer.dataset.testid = 'ios-spacer';
    spacer.style.height = '1600px';
    element.append(spacer);
  });
  const spacer = dialog.getByTestId('ios-spacer');
  await surface.evaluate((element) => { element.scrollTop = 300; });
  const lower = (await surface.boundingBox())!;
  const scrolled = await drag(page, { from: { x: lower.x + lower.width / 2, y: lower.y + lower.height - 20 }, dx: 0, dy: 200, steps: 10, stepMs: 30, holdMs: 100 });
  expect(scrolled.prevented, 'the touch is left to the scroller').toBe(false);
  expect(await sheetTransform(page)).toBe(0);
  await expect(dialog).toBeVisible();

  await surface.evaluate((element) => { element.scrollTop = 0; });
  await expect(spacer).toBeAttached();
  const box = (await surface.boundingBox())!;
  const pull = await drag(page, { from: { x: box.x + box.width / 2, y: box.y + box.height - 20 }, dx: 0, dy: 80, steps: 8, stepMs: 40, holdMs: 150, follow: SHEET });
  expect(pull.peak, 'at the top of the content the sheet follows the finger').toBeGreaterThan(40);
  // 80 px is under a quarter of a sheet this tall: it springs back; a long pull closes it.
  await expect.poll(() => sheetTransform(page)).toBe(0);
  const { height } = (await dialog.locator('> div').last().boundingBox())!;
  await drag(page, { from: { x: box.x + box.width / 2, y: box.y + box.height - 20 }, dx: 0, dy: Math.ceil(height * 0.3), steps: 10, stepMs: 40, holdMs: 150 });
  await expect(dialog).toBeHidden();
});

test('a draft typed in the quick composer survives a swipe dismissal', async ({ page }) => {
  await setup(page);
  const dialog = await openComposer(page);
  await page.getByTestId('quick-chat-input').fill(DRAFT);
  const height = (await dialog.locator('> div').last().boundingBox())!.height;
  await drag(page, { from: await centre(grabber(dialog)), dx: 0, dy: Math.ceil(height * 0.3), steps: 10, stepMs: 40, holdMs: 150 });
  await expect(dialog).toBeHidden();
  await openComposer(page);
  await expect(page.getByTestId('quick-chat-input')).toHaveValue(DRAFT);
});

test.describe('edge swipe back', () => {
  const row = (page: Page) => page.getByTestId('dashboard-conversation-row-conv-task-chat');

  async function openChatFromDashboard(page: Page) {
    await row(page).click();
    await expect(page).toHaveURL(/\/chat\/conv-task-chat/);
    await expect(page.locator('pre').first()).toBeVisible();
  }

  test('from the left edge a chat opened from the dashboard goes back to it', async ({ page }) => {
    await setup(page);
    await openChatFromDashboard(page);
    await drag(page, { from: { x: 6, y: 400 }, dx: 240, dy: 8, steps: 12, stepMs: 20 });
    await expect(page).toHaveURL(/\/$/);
    await expect(page.getByTestId('control-center')).toBeVisible();
    await expect(page.locator('[data-app-content="true"]')).toHaveCSS('transform', 'none');
  });

  test('a swipe on a code block, or one that stays short and slow, leaves the chat where it is', async ({ page }) => {
    await setup(page);
    await openChatFromDashboard(page);
    const block = page.locator('pre').first();
    const at = await centre(block);
    await drag(page, { from: at, dx: 250, dy: 4, steps: 10, stepMs: 20 });
    await expect(page).toHaveURL(/\/chat\/conv-task-chat/);

    // Under a third of the width and slow: the page follows the finger, then springs back.
    const slow = await drag(page, { from: { x: 6, y: 400 }, dx: 90, dy: 4, steps: 9, stepMs: 60, holdMs: 200, follow: PAGE });
    expect(slow.peak, 'the page follows the finger').toBeGreaterThan(60);
    await expect(page.locator('[data-app-content="true"]')).toHaveCSS('transform', 'none');
    await expect(page).toHaveURL(/\/chat\/conv-task-chat/);
    await expect(page.locator('pre').first()).toBeVisible();
  });
});
