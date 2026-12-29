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

test('keyboard: e completes, z undoes, s snoozes', async ({ page, hasTouch }) => {
  test.skip(hasTouch, 'keyboard list');
  await open(page);
  await row(page, 't1').focus();
  await page.keyboard.press('j');
  await expect(row(page, 't2')).toBeFocused();
  await page.keyboard.press('e');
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

test('notes: the reader adds, edits and deletes their own', async ({ page }, info) => {
  await open(page, 'notes=1');
  await row(page, 't1').getByText('Poslat rozpočet Janě').click();
  const notes = page.getByTestId('item-notes');
  await expect(notes.locator('li')).toHaveCount(2);
  // Only one's own can change.
  await expect(notes.getByRole('button', { name: 'Upravit poznámku' })).toHaveCount(1);
  await expect(notes.getByText(/každý v projektu i agenti nástěnky/)).toHaveCount(1);
  if (process.env.NOTES_SHOTS) { await page.getByTestId('item-note-submit').scrollIntoViewIfNeeded(); await page.screenshot({ path: `${process.env.NOTES_SHOTS}/${info.project.name}.png` }); }

  const field = notes.getByRole('textbox', { name: 'Napište soukromou poznámku' });
  const submit = page.getByTestId('item-note-submit');
  await expect(submit).toBeDisabled();
  await field.fill('Zavolat před odesláním.');
  await submit.click();
  await expect(notes.locator('li')).toHaveCount(3);
  await expect(field).toHaveValue('');
  // One field and no choice of where the text goes.
  await expect(notes.getByRole('radio')).toHaveCount(0);

  const first = notes.locator('li').first();
  await first.getByRole('button', { name: 'Upravit poznámku' }).click();
  await first.getByRole('textbox').fill('Ověřit cenu dopravy.');
  await first.getByRole('button', { name: 'Uložit' }).click();
  await expect(first).toContainText('Ověřit cenu dopravy.');
  await first.getByRole('button', { name: 'Smazat poznámku' }).click();
  await expect(first).toContainText('Ověřit cenu dopravy.');
  await first.getByRole('button', { name: 'Smazat poznámku' }).click();
  await expect(notes.getByText('Ověřit cenu dopravy.')).toHaveCount(0);
});

test('notes: a failed save keeps the text, also after the detail was closed', async ({ page }) => {
  await open(page, 'notes=1&fail=note_add');
  await row(page, 't1').getByText('Poslat rozpočet Janě').click();
  const notes = page.getByTestId('item-notes');
  const field = notes.getByRole('textbox', { name: 'Napište soukromou poznámku' });
  await field.fill('Zavolat v 16:00.');
  await page.getByTestId('item-note-submit').click();
  await expect(notes.getByRole('alert')).toHaveText('Nepodařilo se uložit. Text zůstal tady.');
  await expect(field).toHaveValue('Zavolat v 16:00.');
  await page.keyboard.press('Escape');
  await expect(notes).toHaveCount(0);
  await row(page, 't1').getByText('Poslat rozpočet Janě').click();
  await expect(field).toHaveValue('Zavolat v 16:00.');
  await page.keyboard.press('Escape');
  await row(page, 't2').getByText('Objednat servis auta').click();
  await expect(field).toHaveValue('');
});

test('the edit form shows the title and note, not the item key', async ({ page }) => {
  await open(page);
  await row(page, 't2').getByRole('button', { name: /Další akce/ }).click();
  await page.locator('[data-item-menu="menu"] [data-item-slot="edit"]').click();
  const form = page.getByRole('dialog');
  await expect(form.getByRole('textbox')).toHaveCount(2);
  await expect(form.getByRole('textbox').first()).toHaveValue('Objednat servis auta');
  await form.getByRole('textbox').first().fill('Objednat servis auta na pátek');
  await form.getByRole('button', { name: 'Upravit' }).click();
  await expect.poll(() => page.evaluate(() => (window as never as { __items: { rows: Map<string, { title: string }> } }).__items.rows.get('t2')!.title))
    .toBe('Objednat servis auta na pátek');
});

test('saving the edit form from the detail sheet keeps the screen and applies the edit', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await open(page);
  await row(page, 't2').getByText('Objednat servis auta').click();
  await page.getByTestId('item-detail').locator('xpath=ancestor::*[@role="dialog"][1]').getByRole('button', { name: 'Upravit' }).click();
  const form = page.getByRole('dialog', { name: 'Upravit', exact: true });
  await form.getByRole('textbox').first().fill('Objednat servis auta na pátek');
  await form.getByRole('button', { name: 'Upravit' }).click();
  await expect.poll(() => page.evaluate(() => (window as never as { __items: { rows: Map<string, { title: string }> } }).__items.rows.get('t2')!.title))
    .toBe('Objednat servis auta na pátek');
  await expect(row(page, 't2')).toContainText('Objednat servis auta na pátek');
  expect(errors).toEqual([]);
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

type Runs = Array<{ action: string; inputs: Record<string, unknown>; undo_of: string | null; status: string }>;
const runs = (page: Page) => page.evaluate(() => (window as never as { __items: { runs: () => Runs } }).__items.runs()
  .map(({ action, inputs, undo_of, status }) => ({ action, inputs, undo_of, status })).reverse());
const order = (page: Page) => page.locator('[data-rich-block-id="on_you"] [data-item-row], [data-rich-block-type="data_table"] [data-item-row]')
  .evaluateAll((nodes) => [...new Set(nodes.map((node) => node.getAttribute('data-item-key')))]);
const bulkBar = (page: Page) => page.getByTestId('item-bulk-bar');

test.describe('item framework', () => {
  test('keyboard: x and ⇧j select three rows, e completes them, z undoes all three', async ({ page, hasTouch }) => {
    test.skip(hasTouch, 'keyboard list');
    await open(page, 'framework=1');
    await row(page, 't1').focus();
    await page.keyboard.press('x');
    await page.keyboard.press('Shift+J');
    await page.keyboard.press('Shift+J');
    await expect(page.locator('[data-item-row][data-selected]')).toHaveCount(3);
    await expect(bulkBar(page)).toContainText('Vybráno: 3');
    await page.keyboard.press('e');
    await expect(bulkBar(page)).toHaveCount(0);
    for (const key of ['t1', 't2', 't3']) await expect(row(page, key)).toHaveCount(0);
    await expect.poll(async () => (await runs(page)).filter((run) => run.action === 'complete' && run.status === 'completed').map((run) => run.inputs.id))
      .toEqual(['t1', 't2', 't3']);
    await expect(bar(page)).toContainText('3 položky');
    await row(page, 't4').focus();
    await page.keyboard.press('z');
    for (const key of ['t1', 't2', 't3']) await expect(row(page, key)).toBeVisible();
    await expect.poll(async () => (await runs(page)).filter((run) => run.action === 'restore').length).toBe(3);
  });

  test('t plans the row for today, the bulk bar plans a selection for this week', async ({ page, hasTouch }) => {
    test.skip(hasTouch, 'keyboard list');
    await open(page, 'framework=1');
    await row(page, 't1').focus();
    await page.keyboard.press('t');
    await expect.poll(async () => (await runs(page)).at(-1)?.inputs).toEqual({ id: 't1', day: '2026-12-16' });
    await page.keyboard.press('j');
    await page.keyboard.press('x');
    await page.keyboard.press('Shift+J');
    await bulkBar(page).locator('[data-bulk-slot="plan"]').click();
    await page.locator('[data-item-menu="plan"] [data-plan-preset="this_week"]').click();
    await expect.poll(async () => (await runs(page)).filter((run) => run.action === 'plan').map((run) => run.inputs))
      .toEqual([{ id: 't1', day: '2026-12-16' }, { id: 't2', day: '2026-12-14' }, { id: 't3', day: '2026-12-14' }]);
  });

  test('⌥↓ moves a row below its neighbour with a rank between theirs; a failed move puts it back', async ({ page, hasTouch }) => {
    test.skip(hasTouch, 'keyboard list');
    await open(page, 'framework=1');
    await row(page, 't1').focus();
    await page.keyboard.press('Alt+ArrowDown');
    // t1 (rank 1) lands between t2 (rank 2) and t3 (rank 3).
    await expect.poll(() => order(page)).toEqual(['t2', 't1', 't3', 't4', 't5']);
    await expect.poll(async () => (await runs(page)).at(-1)).toMatchObject({ action: 'move', inputs: { id: 't1', rank: 2.5 }, status: 'completed' });
    await expect.poll(() => order(page)).toEqual(['t2', 't1', 't3', 't4', 't5']);

    await open(page, 'framework=1&fail=move');
    await row(page, 't3').focus();
    await page.keyboard.press('Alt+ArrowUp');
    await expect.poll(() => order(page)).toEqual(['t1', 't3', 't2', 't4', 't5']);
    await expect(bar(page)).toContainText('Vybrat dodavatele oken');
    await expect.poll(() => order(page)).toEqual(['t1', 't2', 't3', 't4', 't5']);
  });

  test('dragging the grip moves a row to the top', async ({ page, hasTouch }) => {
    test.skip(hasTouch, 'pointer drag');
    await open(page, 'framework=1');
    const target = row(page, 't4');
    await target.hover();
    const grip = target.locator('[data-item-grip]');
    const from = (await grip.boundingBox())!;
    const top = (await row(page, 't1').boundingBox())!;
    const x = from.x + from.width / 2;
    await page.mouse.move(x, from.y + from.height / 2);
    await page.mouse.down();
    for (let step = 1; step <= 6; step++) await page.mouse.move(x, from.y + from.height / 2 + (top.y + 4 - from.y - from.height / 2) * (step / 6));
    await page.mouse.up();
    await expect.poll(() => order(page)).toEqual(['t4', 't1', 't2', 't3', 't5']);
    await expect.poll(async () => (await runs(page)).at(-1)).toMatchObject({ action: 'move', inputs: { id: 't4', rank: 0 } });
  });

  test('the owner chip says who has the item and who it waits on, readable in both themes', async ({ page }) => {
    for (const theme of ['light', 'dark']) {
      await open(page, `framework=1&theme=${theme}`);
      const chip = row(page, 't1').locator('[data-owner-chip]');
      await expect(chip).toHaveAttribute('aria-label', 'Má to: Agent A, čeká na Alice Example');
      await expect(chip).toHaveText(/Agent A\s*AE\s*Alice Example/);
      await expect(chip).toHaveAttribute('data-holder-kind', 'agent');
      // Waiting on the holder itself says nothing more.
      await expect(row(page, 't5').locator('[data-owner-chip]')).toHaveAttribute('aria-label', 'Má to: Bob Example');
      const ratio = await chip.evaluate((node) => {
        // Paint each colour on a canvas: computed colours may be color-mix() results in any colour space.
        const canvas = document.createElement('canvas');
        canvas.width = canvas.height = 1;
        const context = canvas.getContext('2d', { willReadFrequently: true })!;
        const paint = (colors: string[]) => {
          context.clearRect(0, 0, 1, 1);
          for (const color of colors) { context.fillStyle = color; context.fillRect(0, 0, 1, 1); }
          return [...context.getImageData(0, 0, 1, 1).data.slice(0, 3)];
        };
        const backgrounds: string[] = [];
        for (let element: Element | null = node; element; element = element.parentElement) {
          const color = getComputedStyle(element).backgroundColor;
          if (color !== 'rgba(0, 0, 0, 0)') backgrounds.unshift(color);
        }
        const background = paint(['#fff', ...backgrounds]);
        const text = paint(['#fff', ...backgrounds, getComputedStyle(node.querySelector('.owner-name')!).color]);
        const luminance = (rgb: number[]) => {
          const [r, g, b] = rgb.map((value) => { const c = value / 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
          return 0.2126 * r + 0.7152 * g + 0.0722 * b;
        };
        const [light, dark] = [luminance(background), luminance(text)].sort((a, b) => b - a);
        return (light + 0.05) / (dark + 0.05);
      });
      expect(ratio, theme).toBeGreaterThanOrEqual(4.5);
    }
  });

  test('a grouped list counts each group, collapses it across reloads and selects it whole', async ({ page }) => {
    await open(page, 'group=1');
    const groups = page.locator('[data-item-group]');
    await expect(groups.locator('.item-group-name')).toHaveText(['Na tobě', 'Čeká na jiné']);
    await expect(groups.locator('[data-item-group-count]')).toHaveText(['3', '2']);
    const waiting = page.locator('[data-item-group="Čeká na jiné"]');
    await waiting.locator('[data-item-group-toggle]').click();
    await expect(row(page, 't3')).toHaveCount(0);
    await expect(waiting.locator('[data-item-group-toggle]')).toHaveAttribute('aria-expanded', 'false');
    await page.reload();
    await expect(row(page, 't1')).toBeVisible();
    await expect(row(page, 't3')).toHaveCount(0);
    await expect(waiting.locator('[data-item-group-count]')).toHaveText('2');
    await page.locator('[data-item-group="Na tobě"] [data-item-group-select]').click();
    await expect(page.locator('[data-item-row][data-selected]')).toHaveCount(3);
    await expect(bulkBar(page)).toContainText('Vybráno: 3');
  });

  test('a group header opens the page its rows name, only when the document has it', async ({ page }) => {
    await open(page, 'group=1&detail=1');
    const mine = page.locator('[data-item-group="Na tobě"]');
    await expect(mine.locator('[data-item-group-count]')).toHaveText('3');
    // The other group names a page this document lacks: no dead link.
    await expect(page.locator('[data-item-group="Čeká na jiné"] [data-item-group-page]')).toHaveCount(0);
    await mine.locator('[data-item-group-page]').click();
    await expect(page).toHaveURL(/#item$/);
    await expect(row(page, 't1')).toBeHidden();
  });

  test('touch: a long press starts selecting, taps add rows, and a swipe still completes outside a selection', async ({ page, hasTouch }) => {
    test.skip(!hasTouch, 'touch gestures');
    await open(page, 'framework=1');
    // On the title: the source beside it is a link, which keeps the browser's own long press.
    await longPress(row(page, 't1').getByText('Poslat rozpočet Janě'));
    await expect(bulkBar(page)).toContainText('Vybráno: 1');
    // Android also sends a context menu for the same press; it opens nothing over the selection.
    await row(page, 't1').evaluate((node) => node.dispatchEvent(new PointerEvent('contextmenu', { bubbles: true, cancelable: true, pointerType: 'touch' })));
    await page.waitForTimeout(300);
    await expect(page.locator('[data-item-menu]')).toHaveCount(0);
    await row(page, 't2').getByText('Objednat servis auta').tap();
    await expect(bulkBar(page)).toContainText('Vybráno: 2');
    // While selecting, a swipe does nothing.
    await swipe(row(page, 't3'), 200);
    await expect(row(page, 't3')).toBeVisible();
    // At 390 the bar shows at most four actions, each at least 44 px.
    const actions = await bulkBar(page).locator('.bulk-actions button').evaluateAll((nodes) =>
      nodes.map((node) => { const rect = node.getBoundingClientRect(); return Math.min(rect.width, rect.height); }));
    expect(actions.length).toBeLessThanOrEqual(4);
    expect(actions.filter((size) => size < 44)).toEqual([]);
    await bulkBar(page).getByRole('button', { name: 'Zrušit výběr' }).click();
    await swipe(row(page, 't3'), 200);
    await expect(row(page, 't3')).toHaveCount(0);
    await expect.poll(async () => (await runs(page)).at(-1)).toMatchObject({ action: 'complete', inputs: { id: 't3' } });
  });

  test('touch: the row menu moves a row to the top', async ({ page, hasTouch }) => {
    test.skip(!hasTouch, 'touch menu');
    await open(page, 'framework=1');
    await row(page, 't3').getByRole('button', { name: /Další akce/ }).click();
    await page.locator('[data-item-move-top]').click();
    await expect.poll(() => order(page)).toEqual(['t3', 't1', 't2', 't4', 't5']);
    await expect.poll(async () => (await runs(page)).at(-1)).toMatchObject({ action: 'move', inputs: { id: 't3', rank: 0 } });
  });
});

test.describe('moving rows', () => {
  const lane = (page: Page, key: string) => page.evaluate((key) => (window as unknown as { __items: { rows: Map<string, { lane?: string; state: string; holder?: string; plan_day?: string }> } }).__items.rows.get(key), key);
  const groupOf = (page: Page, key: string) => row(page, key).evaluate((node) => node.closest<HTMLElement>('[data-item-group]')?.dataset.itemGroup ?? null);

  /** Drags a row with the mouse onto `target`, in steps so the browser sees the motion. */
  async function drag(page: Page, from: Locator, to: () => Promise<Locator>, release = true) {
    const start = (await from.locator('.item-title').boundingBox())!;
    await page.mouse.move(start.x + 10, start.y + start.height / 2);
    await page.mouse.down();
    await page.mouse.move(start.x + 30, start.y + start.height / 2 + 12, { steps: 4 });
    const box = (await (await to()).boundingBox())!;
    await page.mouse.move(box.x + box.width / 2, box.y + Math.min(box.height / 2, 30), { steps: 10 });
    if (release) await page.mouse.up();
  }

  test('a row dragged onto another group moves there at once, with undo', async ({ page, hasTouch }) => {
    test.skip(hasTouch, 'pointer drag');
    await open(page, 'move=1&delay=600');
    await drag(page, row(page, 't2'), async () => page.locator('[data-item-group="Čeká na jiné"]'));
    // Shown in its new group before the server answers.
    await expect.poll(() => groupOf(page, 't2')).toBe('Čeká na jiné');
    await expect.poll(async () => (await runs(page)).at(0)).toMatchObject({ action: 'set_lane', inputs: { id: 't2', lane: 'Čeká na jiné' } });
    await expect.poll(async () => (await lane(page, 't2'))?.lane).toBe('Čeká na jiné');
    await expect(bar(page)).toContainText('Objednat servis auta');
    await page.locator('[data-item-key="t1"]').focus();
    await page.keyboard.press('z');
    await expect.poll(async () => (await lane(page, 't2'))?.lane).toBe('Na tobě');
    await expect.poll(() => groupOf(page, 't2')).toBe('Na tobě');
  });

  test('while dragging, the bar offers plan days, owners, an empty lane and the other list', async ({ page, hasTouch }) => {
    test.skip(hasTouch, 'pointer drag');
    await open(page, 'move=1');
    await drag(page, row(page, 't1'), async () => page.locator('[data-item-drop="day:2026-12-18"]'), false);
    const targets = page.getByTestId('item-drop-bar').locator('[data-item-drop]');
    // The empty lane first, then plan presets and days, owners, the other list; the shown lane is in the list itself.
    await expect(targets).toHaveText([/^Později$/, /^Dnes/, /^Tento týden$/, /^Později$/, /17/, /18/, /19/, /^Agent A$/, /^Jana$/, /^Další$/]);
    await expect(page.locator('[data-item-drop="day:2026-12-18"]')).toHaveAttribute('data-drop-active', '');
    await expect(page.locator('[data-item-drag-ghost]')).toBeVisible();
    await page.mouse.up();
    await expect.poll(async () => (await runs(page)).at(0)).toMatchObject({ action: 'plan', inputs: { id: 't1', day: '2026-12-18', preset: 'day' } });
    await expect(page.getByTestId('item-drop-bar')).toHaveCount(0);
  });

  test('a drag onto an owner hands the row over, onto the other list moves it there', async ({ page, hasTouch }) => {
    test.skip(hasTouch, 'pointer drag');
    await open(page, 'move=1');
    await drag(page, row(page, 't4'), async () => page.locator('[data-item-drop="owner:Jana"]'));
    await expect.poll(async () => (await runs(page)).at(0)).toMatchObject({ action: 'delegate', inputs: { id: 't4', to: 'Jana' } });
    await drag(page, row(page, 't5'), async () => page.getByTestId('item-drop-bar').locator('[data-item-drop^="list:"]'));
    // It leaves its list and shows in the other one at once, before the run ends.
    await expect(page.locator('[data-item-group] [data-item-key="t5"]')).toHaveCount(0);
    await expect(page.getByRole('listbox', { name: 'Další' }).locator('[data-item-key="t5"]')).toBeVisible();
    await expect.poll(async () => (await runs(page)).at(-1)).toMatchObject({ action: 'set_state', inputs: { id: 't5', state: 'later' } });
    await expect(page.getByRole('listbox', { name: 'Další' }).getByText('Zaplatit fakturu za internet')).toBeVisible();
  });

  test('Escape or a release outside every target cancels the drag', async ({ page, hasTouch }) => {
    test.skip(hasTouch, 'pointer drag');
    await open(page, 'move=1');
    await drag(page, row(page, 't2'), async () => page.locator('[data-item-group="Čeká na jiné"]'), false);
    await page.keyboard.press('Escape');
    await expect(page.locator('[data-item-drag-ghost]')).toHaveCount(0);
    await page.mouse.up();
    await drag(page, row(page, 't2'), async () => page.locator('[data-item-group="Čeká na jiné"]'), false);
    await page.mouse.move(4, 4, { steps: 4 });
    await page.mouse.up();
    await page.waitForTimeout(400);
    expect(await runs(page)).toEqual([]);
    await expect.poll(() => groupOf(page, 't2')).toBe('Na tobě');
    // The release does not open the row.
    await expect(page.getByRole('dialog')).toHaveCount(0);
  });

  test('Move to… in the row menu, the detail and m runs the same actions as a drop', async ({ page, hasTouch }) => {
    await open(page, 'move=1');
    await row(page, 't2').getByRole('button', { name: /Další akce/ }).click();
    await page.locator('[data-item-move-to]').click();
    const menu = page.locator('[data-item-menu]');
    // Two lanes, three plan presets and three days, two owners, the other list, and three places in its lane.
    await expect(menu.locator('[data-move-target]')).toHaveCount(14);
    await menu.locator('[data-move-target="group:Čeká na jiné"]').click();
    await expect.poll(async () => (await runs(page)).at(0)).toMatchObject({ action: 'set_lane', inputs: { id: 't2', lane: 'Čeká na jiné' } });
    await row(page, 't1').getByText('Poslat rozpočet Janě').click();
    await page.getByTestId('item-detail-move').click();
    await page.locator('[data-move-target="owner:Agent"]').click();
    await expect.poll(async () => (await runs(page)).at(-1)).toMatchObject({ action: 'delegate', inputs: { id: 't1', to: 'Agent' } });
    if (hasTouch) return;
    await page.keyboard.press('Escape');
    await row(page, 't4').focus();
    await page.keyboard.press('m');
    await page.locator('[data-move-target="plan:today"]').click();
    await expect.poll(async () => (await runs(page)).at(-1)).toMatchObject({ action: 'plan', inputs: { id: 't4', day: '2026-12-16', preset: 'today' } });
  });

  test('an empty list hidden while empty still takes moved rows', async ({ page }) => {
    await open(page, 'move=1&empty_second=1');
    await expect(page.getByRole('heading', { name: 'Další' })).toBeHidden();
    await row(page, 't2').getByRole('button', { name: /Další akce/ }).click();
    await page.locator('[data-item-move-to]').click();
    const target = page.locator('[data-item-menu] [data-move-target^="list:"]');
    await expect(target).toHaveCount(1);
    await target.click();
    await expect.poll(async () => (await runs(page)).at(0)).toMatchObject({ action: 'set_state', inputs: { id: 't2', state: 'later' } });
  });

  test('touch: a long press lifts the row, moving the finger drags it; a swipe still completes', async ({ page, hasTouch }) => {
    test.skip(!hasTouch, 'touch drag');
    await open(page, 'move=1');
    const from = (await row(page, 't2').boundingBox())!;
    const x = from.x + from.width / 2;
    await page.evaluate(async ({ x, y }) => {
      const node = document.elementFromPoint(x, y)!;
      const send = (target: EventTarget, type: string, clientY: number) => target.dispatchEvent(new PointerEvent(type, {
        bubbles: true, cancelable: true, composed: true, pointerId: 9, pointerType: 'touch', isPrimary: true, clientX: x, clientY,
      }));
      const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
      send(node, 'pointerdown', y);
      await pause(650);
      // Lifted: the menu is open; moving on drags and closes it. A touch pointer stays captured by
      // the row it went down on, so every move is sent there.
      send(node, 'pointermove', y + 20);
      await pause(50);
      const header = document.querySelector('[data-item-group="Čeká na jiné"] .item-group-head')!.getBoundingClientRect();
      const to = header.top + header.height / 2;
      for (let step = 1; step <= 10; step += 1) { window.dispatchEvent(new PointerEvent('pointermove', { pointerId: 9, pointerType: 'touch', clientX: x, clientY: y + 20 + ((to - y - 20) * step) / 10 })); await pause(16); }
      window.dispatchEvent(new PointerEvent('pointerup', { pointerId: 9, pointerType: 'touch', clientX: x, clientY: to }));
    }, { x, y: from.y + from.height / 2 });
    await expect.poll(async () => (await runs(page)).at(0)).toMatchObject({ action: 'set_lane', inputs: { id: 't2', lane: 'Čeká na jiné' } });
    await expect(page.locator('[data-item-menu]')).toHaveCount(0);
    await swipe(row(page, 't1'), 200);
    await expect.poll(async () => (await runs(page)).at(-1)).toMatchObject({ action: 'complete', inputs: { id: 't1' } });
  });

  test('touch: a long press without moving still selects the row in a list with bulk actions', async ({ page, hasTouch }) => {
    test.skip(!hasTouch, 'touch select');
    await open(page, 'move=1');
    await longPress(row(page, 't4'));
    await expect(bulkBar(page)).toContainText('Vybráno: 1');
    await expect(page.locator('[data-item-drag-ghost]')).toHaveCount(0);
    expect(await runs(page)).toEqual([]);
  });

  test('the dismiss × is the last control of a row, at its right edge', async ({ page }) => {
    await open(page, 'framework=1');
    const target = row(page, 't1');
    await target.hover();
    const controls = await target.locator('.item-trail button').evaluateAll((nodes) => nodes.map((node) => {
      const rect = node.getBoundingClientRect();
      return { dismiss: node.hasAttribute('data-item-dismiss'), right: rect.right, size: Math.min(rect.width, rect.height) };
    }));
    expect(controls.at(-1)?.dismiss).toBe(true);
    expect(controls.at(-1)!.size).toBeGreaterThanOrEqual(44);
    const rowBox = (await target.boundingBox())!;
    expect(rowBox.x + rowBox.width - controls.at(-1)!.right).toBeLessThan(8);
  });

  for (const theme of ['light', 'dark'] as const) {
    test(`move captures (${theme})`, async ({ page, hasTouch }, info) => {
      test.skip(!process.env.RICH_ITEMS_CAPTURES, 'set RICH_ITEMS_CAPTURES=<dir> to write captures');
      const dir = `${process.env.RICH_ITEMS_CAPTURES}/${info.project.name}-${theme}`;
      await open(page, `move=1&theme=${theme}`);
      if (!hasTouch) {
        await drag(page, row(page, 't2'), async () => page.locator('[data-item-group="Čeká na jiné"]'), false);
        await page.waitForTimeout(200);
        await page.screenshot({ path: `${dir}-11-drag.png` });
        await page.keyboard.press('Escape');
        await page.mouse.up();
      }
      await row(page, 't2').getByRole('button', { name: /Další akce/ }).click();
      await page.locator('[data-item-move-to]').click();
      await page.waitForTimeout(300);
      await page.screenshot({ path: `${dir}-12-move-to.png` });
    });
  }
});

test.describe('keymap', () => {
  test('an app shortcut runs its slot on the row and ? lists it with the profile keys', async ({ page, hasTouch }) => {
    test.skip(hasTouch, 'keyboard list');
    await open(page, 'framework=1&shortcuts=1');
    await expect(page.locator('.item-keys')).toContainText('b Zahodit');
    await row(page, 't2').focus();
    await page.keyboard.press('b');
    await expect(row(page, 't2')).toHaveCount(0);
    await expect.poll(async () => (await runs(page)).at(-1)).toMatchObject({ action: 'drop', inputs: { id: 't2' } });
    await row(page, 't1').focus();
    await page.keyboard.press('?');
    const sheet = page.getByTestId('shortcut-sheet');
    await expect(sheet.locator('[data-shortcut-row="declared"]')).toHaveText(['Zahodit b']);
    await expect(sheet.locator('[data-shortcut-row="standard"]').filter({ hasText: 'Hotovo' })).toContainText('e');
    if (process.env.RICH_ITEMS_CAPTURES) {
      await page.screenshot({ path: `${process.env.RICH_ITEMS_CAPTURES}/${test.info().project.name}-10-shortcuts.png` });
    }
  });

  test('vim: l opens the detail, h returns to the same row; G and gg jump; V selects a range; u undoes', async ({ page, hasTouch }) => {
    test.skip(hasTouch, 'keyboard list');
    await open(page, 'framework=1&keymap=vim');
    await row(page, 't1').focus();
    await page.keyboard.press('j');
    await page.keyboard.press('j');
    await expect(row(page, 't3')).toBeFocused();
    await page.keyboard.press('l');
    await expect(page.getByTestId('item-detail')).toContainText('Vybrat dodavatele oken');
    // The sheet moves focus into itself on the next frame; `h` acts there.
    await expect.poll(() => page.evaluate(() => !!document.activeElement?.closest('.item-detail-panel'))).toBe(true);
    await page.keyboard.press('h');
    await expect(page.getByTestId('item-detail')).toHaveCount(0);
    await expect(row(page, 't3')).toBeFocused();
    await page.keyboard.press('Shift+G');
    await expect(row(page, 't5')).toBeFocused();
    await page.keyboard.press('g');
    await page.keyboard.press('g');
    await expect(row(page, 't1')).toBeFocused();
    await page.keyboard.press('Shift+V');
    await page.keyboard.press('j');
    await page.keyboard.press('j');
    await expect(page.locator('[data-item-row][data-selected]')).toHaveCount(3);
    await page.keyboard.press('Escape');
    await expect(page.locator('[data-item-row][data-selected]')).toHaveCount(0);
    await row(page, 't1').focus();
    await page.keyboard.press('e');
    await expect(row(page, 't1')).toHaveCount(0);
    await page.locator('[data-rich-block-type="data_table"] [data-item-row]').first().focus();
    await page.keyboard.press('u');
    await expect(row(page, 't1')).toBeVisible();
  });

  test('vim: h closes a group from a row and l opens it from its header', async ({ page, hasTouch }) => {
    test.skip(hasTouch, 'keyboard list');
    await open(page, 'group=1&keymap=vim');
    await row(page, 't1').focus();
    await page.keyboard.press('h');
    const mine = page.locator('[data-item-group="Na tobě"] [data-item-group-toggle]');
    await expect(mine).toBeFocused();
    await expect(mine).toHaveAttribute('aria-expanded', 'false');
    await expect(row(page, 't1')).toHaveCount(0);
    await page.keyboard.press('l');
    await expect(mine).toHaveAttribute('aria-expanded', 'true');
    await expect(row(page, 't1')).toBeVisible();
  });
});

test.describe('item detail', () => {
  test('a wide screen opens the item page with its key; back returns to the same row', async ({ page }) => {
    test.skip((page.viewportSize()?.width ?? 0) < 720, 'the item page is the wide-screen detail');
    await open(page, 'framework=1&detail=1&keymap=vim');
    await row(page, 't1').focus();
    await page.keyboard.press('j');
    await page.keyboard.press('j');
    await expect(row(page, 't3')).toBeFocused();
    await page.keyboard.press('l');
    const steps = page.locator('[data-rich-block-type="data_table"]').filter({ hasText: 'Kroky' });
    await expect(steps).toContainText('t3 · 1');
    await expect(steps).toContainText('t3 · 2');
    await expect(row(page, 't1')).toHaveCount(0);
    // Vim's h on the page goes back, as its ‹ Back link does.
    await page.getByRole('button', { name: '‹ Zpět' }).focus();
    await page.keyboard.press('h');
    await expect(row(page, 't3')).toBeFocused();
    await expect(page.getByTestId('item-detail')).toHaveCount(0);
    // Back also takes the item off the list: its key is no longer in the address.
    await expect.poll(() => decodeURIComponent(page.url())).not.toContain('t3');
  });

  test('back from an item opened in the second of two lists with the same rows focuses that list', async ({ page }) => {
    test.skip((page.viewportSize()?.width ?? 0) < 720, 'the item page is the wide-screen detail');
    await page.clock.setFixedTime(NOW);
    await page.goto('/e2e/fixtures/rich-items/index.html?framework=1&detail=1&mirror=1');
    const mirror = page.getByRole('listbox', { name: 'Zrcadlo' });
    await expect(mirror.locator('[data-item-key="t1"]')).toBeVisible();
    await mirror.locator('[data-item-key="t2"]').focus();
    await page.keyboard.press('Enter');
    await expect(page.locator('[data-rich-block-type="data_table"]').filter({ hasText: 'Kroky' })).toContainText('t2 · 1');
    await page.getByRole('button', { name: '‹ Zpět' }).click();
    await expect(mirror.locator('[data-item-key="t2"]')).toBeFocused();
  });

  test('a phone shows the declared sections for the open item in a full-height detail', async ({ page }) => {
    test.skip((page.viewportSize()?.width ?? 0) >= 720, 'the phone keeps the detail sheet');
    await open(page, 'framework=1&detail=1');
    await row(page, 't3').getByText('Vybrat dodavatele oken').click();
    const detail = page.getByRole('dialog', { name: 'Vybrat dodavatele oken' });
    await expect(detail.getByTestId('item-detail-section')).toContainText('t3 · 2');
    const box = (await detail.boundingBox())!;
    expect(box.height).toBeGreaterThan((page.viewportSize()!.height) * 0.9);
    await page.keyboard.press('Escape');
    // Another item gets its own sections, never the previous item's.
    await row(page, 't2').getByText('Objednat servis auta').click();
    await expect(page.getByTestId('item-detail-section')).toContainText('t2 · 1');
    await expect(page.getByTestId('item-detail-section')).not.toContainText('t3');
    await expect(page.getByTestId('item-detail-page')).toBeVisible();
  });
});

for (const theme of ['light', 'dark'] as const) {
  test(`framework captures (${theme})`, async ({ page }, info) => {
    test.skip(!process.env.RICH_ITEMS_CAPTURES, 'set RICH_ITEMS_CAPTURES=<dir> to write captures');
    const dir = `${process.env.RICH_ITEMS_CAPTURES}/${info.project.name}-${theme}`;
    await open(page, `group=1&theme=${theme}`);
    await page.mouse.move(0, 0);
    await page.screenshot({ path: `${dir}-7-grouped.png`, fullPage: true });
    await page.locator('[data-item-group="Na tobě"] [data-item-group-select]').click();
    await page.mouse.move(0, 0);
    await page.screenshot({ path: `${dir}-8-bulk.png`, fullPage: true });
    await bulkBar(page).getByRole('button', { name: 'Zrušit výběr' }).click();
    await row(page, 't1').locator('[data-owner-chip]').screenshot({ path: `${dir}-9-owner-chip.png` });
  });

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
