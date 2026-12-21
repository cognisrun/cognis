import { expect, test, type Locator, type Page } from '@playwright/test';

// Wednesday 16 December 2026, 14:37 in Prague; the document zone is Europe/Prague.
const NOW = new Date('2026-12-16T13:37:00Z');

async function open(page: Page, query = '') {
  await page.clock.setFixedTime(NOW);
  await page.goto(`/e2e/fixtures/rich-items/index.html?${query}`);
  await expect(row(page, 't1')).toBeVisible();
}
const row = (page: Page, key: string) => page.locator(`[data-item-key="${key}"]`);
const bar = (page: Page) => page.getByTestId('undo-bar');
/** Shows the undo bar at rest: the fixed test clock holds its entry animation at the first frame. */
const settledBar = (page: Page) => page.evaluate(() => document.getAnimations()
  .filter((animation) => (animation as CSSAnimation).animationName?.includes('undo-bar-in'))
  .forEach((animation) => animation.finish()));

/**
 * One finger moving from the middle of `target` by `dx` (0 = a long press held `hold` ms).
 * Chromium gets real touches through CDP, so the browser's own touch-action and click rules
 * apply; WebKit has no touch input API, so it gets touch pointer events at the same points.
 */
async function finger(page: Page, target: Locator, dx: number, hold = 0) {
  const box = (await target.boundingBox())!;
  const y = Math.round(box.y + box.height / 2);
  const x = Math.round(box.x + box.width / 2 - dx / 2);
  const points = [x, ...Array.from({ length: dx ? 8 : 0 }, (_, step) => Math.round(x + (dx * (step + 1)) / 8))];
  if (page.context().browser()?.browserType().name() === 'chromium') {
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y, id: 1 }] });
    if (hold) await page.waitForTimeout(hold);
    for (const point of points.slice(1)) {
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: point, y, id: 1 }] });
      await page.waitForTimeout(16);
    }
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await cdp.detach();
    return;
  }
  await page.evaluate(async ({ points, y, hold }) => {
    const node = document.elementFromPoint(points[0], y)!;
    const send = (type: string, clientX: number) => node.dispatchEvent(new PointerEvent(type, {
      bubbles: true, cancelable: true, composed: true, pointerId: 7, pointerType: 'touch', isPrimary: true, clientX, clientY: y,
    }));
    send('pointerdown', points[0]);
    if (hold) await new Promise((resolve) => setTimeout(resolve, hold));
    for (const point of points.slice(1)) {
      send('pointermove', point);
      await new Promise((resolve) => setTimeout(resolve, 16));
    }
    send('pointerup', points.at(-1)!);
  }, { points, y, hold });
}
const swipe = (target: Locator, dx: number) => finger(target.page(), target, dx);
const longPress = (target: Locator) => finger(target.page(), target, 0, 650);

test.describe('touch', () => {
  test.skip(({ hasTouch }) => !hasTouch, 'touch gestures');

  test('swipe right completes, the undo bar brings the row back', async ({ page }) => {
    await open(page);
    await swipe(row(page, 't1'), 200);
    await expect(row(page, 't1')).toHaveCount(0);
    await expect(bar(page)).toContainText('Hotovo: Poslat rozpočet Janě');
    await bar(page).getByRole('button', { name: 'Vrátit' }).click();
    await expect(row(page, 't1')).toBeVisible();
    await expect(bar(page)).toContainText('Vráceno: Poslat rozpočet Janě');
    // The server state agrees once the inverse ran.
    await expect.poll(() => page.evaluate(() => (window as never as { __items: { rows: Map<string, { state: string }> } }).__items.rows.get('t1')!.state)).toBe('open');
  });

  test('swipe left offers snooze times, long-press offers every gesture', async ({ page }) => {
    await open(page);
    await swipe(row(page, 't2'), -200);
    const menu = page.locator('[data-item-menu="snooze"]');
    await expect(menu).toBeVisible();
    await expect(page.getByText('Odložit „Objednat servis auta“')).toBeVisible();
    await expect(menu.locator('[data-snooze-preset="hour"]')).toContainText('15:40');
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog')).toHaveCount(0);
    // The row slides back into place before the next gesture.
    await expect.poll(async () => (await row(page, 't2').boundingBox())!.x).toBeGreaterThanOrEqual(0);
    await longPress(row(page, 't2'));
    const full = page.locator('[data-item-menu="menu"]');
    await expect(full).toBeVisible();
    await expect(full.locator('[data-item-slot]')).toHaveText(['Hotovo', 'Odložit', 'Upravit', 'Delegovat', 'Zahodit']);
  });

  test('reduced motion turns a swipe into the menu', async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await open(page);
    await swipe(row(page, 't1'), 200);
    await expect(page.locator('[data-item-menu="menu"]')).toBeVisible();
    await expect(row(page, 't1')).toBeVisible();
  });

  test('the page does not zoom or scroll sideways while swiping', async ({ page }) => {
    await open(page);
    await swipe(row(page, 't5'), -120);
    expect(await page.evaluate(() => [window.scrollX, window.visualViewport?.scale ?? 1])).toEqual([0, 1]);
  });
});

test('snooze menu shows resolved times in the document zone', async ({ page }) => {
  await open(page);
  await row(page, 't2').getByRole('button', { name: /Další akce/ }).click();
  await page.locator('[data-item-menu="menu"] [data-item-slot="snooze"]').click();
  const menu = page.locator('[data-item-menu="snooze"]');
  await expect(menu.locator('[data-snooze-preset]')).toHaveText([
    /Za hodinu\s*15:40/, /Dnes večer\s*19:00/, /Zítra ráno\s*čt 8:30/, /Příští týden\s*po 8:30/, /Vybrat datum a čas/,
  ]);
  await menu.locator('[data-snooze-preset="morning"]').click();
  await expect(row(page, 't2')).toHaveCount(0);
  await expect.poll(() => page.evaluate(() => (window as never as { __items: { runs: () => Array<{ inputs: Record<string, unknown> }> } }).__items.runs()[0].inputs))
    .toEqual({ id: 't2', was: 'open', until: '2026-12-17T07:30:00.000Z' });
});

test('keyboard: x completes, z undoes, s snoozes', async ({ page, hasTouch }) => {
  test.skip(hasTouch, 'keyboard list');
  await open(page);
  await row(page, 't1').focus();
  await page.keyboard.press('j');
  await expect(row(page, 't2')).toBeFocused();
  await page.keyboard.press('x');
  await expect(row(page, 't2')).toHaveCount(0);
  // Focus moves to the row that took its place.
  await expect(row(page, 't3')).toBeFocused();
  await page.waitForTimeout(400);
  await page.keyboard.press('z');
  await expect(row(page, 't2')).toBeVisible();
  await row(page, 't5').focus();
  await page.keyboard.press('s');
  await expect(page.locator('[data-item-menu="snooze"]')).toBeVisible();
  await page.locator('[data-snooze-preset="hour"]').click();
  await expect(row(page, 't5')).toHaveCount(0);
});

test('detail sheet shows facts, source, note and history', async ({ page }) => {
  await open(page);
  await row(page, 't1').getByText('Poslat rozpočet Janě').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet.getByTestId('item-detail')).toContainText('Poslat rozpočet Janě');
  await expect(sheet.getByRole('link', { name: /E-mail od Jany/ })).toHaveAttribute('href', 'https://example.org/mail/1');
  await expect(sheet.locator('textarea')).toHaveValue('Chce to do konce dne, verze B.');
  await expect(sheet.locator('.item-detail-history li')).toHaveCount(2);
  await sheet.locator('textarea').fill('Verze B, poslat i Petrovi.');
  await sheet.getByRole('button', { name: 'Uložit poznámku' }).click();
  await expect.poll(() => page.evaluate(() => (window as never as { __items: { rows: Map<string, { note: string }> } }).__items.rows.get('t1')!.note))
    .toBe('Verze B, poslat i Petrovi.');
});

test('the edit form shows the title and note, not the item key', async ({ page, hasTouch }) => {
  test.skip(hasTouch, 'keyboard list');
  await open(page);
  await row(page, 't2').focus();
  await page.keyboard.press('e');
  const form = page.getByRole('dialog');
  await expect(form.getByRole('textbox')).toHaveCount(2);
  await expect(form.getByRole('textbox').first()).toHaveValue('Objednat servis auta');
  await form.getByRole('textbox').first().fill('Objednat servis auta na pátek');
  await form.getByRole('button', { name: 'Upravit' }).click();
  await expect.poll(() => page.evaluate(() => (window as never as { __items: { rows: Map<string, { title: string }> } }).__items.rows.get('t2')!.title))
    .toBe('Objednat servis auta na pátek');
});

test('quick capture reads the date and adds the item', async ({ page }) => {
  await open(page);
  const input = page.getByTestId('item-capture').getByRole('textbox');
  // The example in the empty field is shown whole at every width.
  const fit = await input.evaluate((field: HTMLInputElement) => {
    const style = getComputedStyle(field);
    const context = document.createElement('canvas').getContext('2d')!;
    context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    return { text: context.measureText(field.placeholder).width, room: field.clientWidth };
  });
  expect(fit.text).toBeLessThanOrEqual(fit.room);
  await input.fill('Koupit dárek zítra v 9');
  await expect(page.getByTestId('capture-when')).toHaveText('čt 17. 12. v 9:00');
  await input.press('Enter');
  await expect(page.locator('[data-item-row]', { hasText: 'Koupit dárek' })).toBeVisible();
  await expect(page.locator('[data-item-row]', { hasText: 'Koupit dárek' })).toContainText('zítra 9:00');
});

test('action history lists the action and undoes it', async ({ page }) => {
  await open(page);
  await row(page, 't3').getByRole('button', { name: 'Okna Plus' }).click();
  await expect(row(page, 't3')).toHaveCount(0);
  const history = page.locator('[data-rich-block-type="action_history"]');
  const entry = history.locator('.history-row').first();
  await expect(entry).toContainText('Rozhodnuto');
  await expect(entry).toContainText('Vybrat dodavatele oken');
  await entry.getByRole('button', { name: 'Vrátit' }).click();
  await expect(row(page, 't3')).toBeVisible();
  await expect(history.locator('.history-row').nth(1)).toContainText('Už vráceno');
});

test('a failed run restores the row and offers retry', async ({ page }) => {
  await open(page, 'fail=drop');
  await row(page, 't5').getByRole('button', { name: /Další akce/ }).click();
  await page.locator('[data-item-menu="menu"] [data-item-slot="drop"]').click();
  await expect(row(page, 't5')).toHaveCount(0);
  await expect(row(page, 't5')).toBeVisible();
  await expect(bar(page)).toContainText('Nepodařilo se: Zaplatit fakturu za internet. Položku mezitím změnil někdo jiný.');
  await expect(bar(page).getByRole('button', { name: 'Znovu' })).toBeVisible();
});

test('a row that leaves hands focus to the row that took its place', async ({ page, hasTouch }) => {
  test.skip(hasTouch, 'keyboard focus');
  await open(page);
  // t2 was the current row; completing t1 above it must not skip to t3.
  await row(page, 't2').getByRole('button', { name: /Další akce/ }).click();
  await page.keyboard.press('Escape');
  await row(page, 't1').getByRole('button', { name: /^Hotovo:/ }).click();
  await expect(row(page, 't1')).toHaveCount(0);
  await expect(row(page, 't2')).toBeFocused();
});

test('a limited list shows its first rows and expands in place', async ({ page }) => {
  await open(page, 'limit=2');
  await expect(row(page, 't2')).toBeVisible();
  await expect(row(page, 't3')).toHaveCount(0);
  await page.getByRole('button', { name: 'Zobrazit všech 5' }).click();
  await expect(row(page, 't5')).toBeVisible();
  // Focus continues on the first row the expansion revealed.
  await expect(row(page, 't3')).toBeFocused();
  await expect(page.getByRole('button', { name: 'Zobrazit všech 5' })).toHaveCount(0);
});

test('the key hint shows once per page, under the focused list', async ({ page, hasTouch }) => {
  test.skip(hasTouch, 'keyboard hint');
  await open(page, 'second=1');
  await expect(row(page, 'l1')).toBeVisible();
  const hintedList = () => page.locator('.item-keys').evaluateAll((hints) =>
    hints.map((hint) => hint.previousElementSibling?.getAttribute('aria-label')));
  await expect.poll(hintedList).toEqual(['Na tobě']);
  await row(page, 'l1').focus();
  await expect.poll(hintedList).toEqual(['Další']);
  await page.locator('body').click({ position: { x: 1, y: 1 } });
  await expect.poll(hintedList).toEqual(['Na tobě']);
});

test('every item control is at least 44 px', async ({ page, hasTouch }) => {
  test.skip(!hasTouch, 'touch targets');
  await open(page);
  await row(page, 't1').getByRole('button', { name: /^Hotovo:/ }).click();
  await expect(bar(page)).toBeVisible();
  const controls = await page.locator('[data-item-row] button, [data-testid="undo-bar"] button').evaluateAll((nodes) =>
    nodes.filter((node) => (node as HTMLElement).offsetParent).map((node) => {
      const rect = node.getBoundingClientRect();
      return { name: node.getAttribute('aria-label') || node.textContent?.trim(), size: Math.min(rect.width, rect.height) };
    }));
  expect(controls.length).toBeGreaterThan(5);
  expect(controls.filter((control) => control.size < 44)).toEqual([]);
});

for (const theme of ['light', 'dark'] as const) {
  test(`captures (${theme})`, async ({ page }, info) => {
    test.skip(!process.env.RICH_ITEMS_CAPTURES, 'set RICH_ITEMS_CAPTURES=<dir> to write captures');
    const dir = `${process.env.RICH_ITEMS_CAPTURES}/${info.project.name}-${theme}`;
    await open(page, `theme=${theme}`);
    await page.screenshot({ path: `${dir}-1-list.png`, fullPage: true });
    await page.getByTestId('item-capture').getByRole('textbox').fill('Zavolat Petrovi zítra v 9');
    await page.screenshot({ path: `${dir}-2-capture.png` });
    await page.getByTestId('item-capture').getByRole('textbox').press('Escape');
    await row(page, 't2').getByRole('button', { name: /Další akce/ }).click();
    await page.locator('[data-item-menu="menu"] [data-item-slot="snooze"]').click();
    await page.waitForTimeout(250);
    await page.screenshot({ path: `${dir}-3-snooze.png` });
    await page.keyboard.press('Escape');
    await row(page, 't1').getByRole('button', { name: /^Hotovo:/ }).click();
    await expect(bar(page)).toBeVisible();
    await settledBar(page);
    await page.mouse.move(0, 0);
    await page.screenshot({ path: `${dir}-4-undo-bar.png`, fullPage: true });
    await row(page, 't2').getByText('Objednat servis auta').click();
    await page.waitForTimeout(350);
    await page.screenshot({ path: `${dir}-5-detail.png` });
    await page.keyboard.press('Escape');
    await bar(page).getByRole('button').last().click();
    await expect(bar(page)).toHaveCount(0);
    await page.locator('[data-rich-block-type="action_history"]').scrollIntoViewIfNeeded();
    await page.screenshot({ path: `${dir}-6-history.png` });
  });
}
