import { expect, test, type Locator, type Page } from '@playwright/test';

const entry = '/e2e/fixtures/rich-layouts/index.html';
// The dev server compiles the lazy blocks on the first visit.
test.setTimeout(180_000);

async function open(page: Page, search: string) {
  await page.goto(`${entry}${search}`);
  await expect(page.locator('[data-rich-block-type="data_table"]').first()).toBeVisible({ timeout: 150_000 });
  await expect(page.locator('.rich-actions-block .action-launcher button').first()).toBeVisible();
}

/**
 * A control smaller than 44 x 44 px, and where taps 21 px from its centre (up, down, left, right) and 15 px
 * diagonally land when they miss it: covered by a neighbour or outside.
 */
async function missedTaps(control: Locator): Promise<string[]> {
  await control.evaluate(element => element.scrollIntoView({ block: 'center', inline: 'center' }));
  return control.evaluate(element => {
    const box = element.getBoundingClientRect();
    const x = box.left + box.width / 2, y = box.top + box.height / 2;
    const probes: [string, number, number][] = [
      ['up', x, y - 21], ['down', x, y + 21], ['left', x - 21, y], ['right', x + 21, y],
      // Hit testing follows border-radius, so diagonals stay inside a 44 px circle (15 * sqrt(2) < 22).
      ['up-left', x - 15, y - 15], ['up-right', x + 15, y - 15], ['down-left', x - 15, y + 15], ['down-right', x + 15, y + 15],
    ];
    const small = box.width < 44 || box.height < 44 ? [`size ${box.width.toFixed(1)}x${box.height.toFixed(1)}`] : [];
    return [...small, ...probes.flatMap(([side, px, py]) => {
      const hit = document.elementFromPoint(px, py);
      return hit && element.contains(hit) ? [] : [`${side}: ${hit ? hit.outerHTML.slice(0, 80) : 'nothing'}`];
    })];
  });
}

// A row action that opens a form is a button on a phone and a <summary> from 640 px (ActionControl).
const controls = (page: Page): [string, Locator][] => [
  ['page tab', page.locator('.rich-page-navigation [role="tab"]')],
  ['authored tab', page.locator('[data-rich-block-type="tabs"] [role="tab"]')],
  ['action button', page.locator('.rich-actions-block .action-launcher button')],
  ['callout launcher', page.locator('.rich-callout-focus .action-launcher button')],
  ['empty-state launcher', page.locator('.rich-empty-state .action-launcher button')],
  ['card sort chip', page.locator('.card-sort .table-sort')],
  ['card row action', page.locator('[data-rich-table-layout="cards"] .row-actions :is(button, summary)')],
  ['column sort', page.locator('th .table-sort')],
  ['table row action', page.locator('td.row-action-cell :is(button, summary)')],
  ['row link', page.locator('td .cell-link:not(.truncate)')],
  ['clipped row link', page.locator('td .cell-link.truncate')],
];

async function everyControlMisses(page: Page): Promise<string[]> {
  // The narrowest tab the fixture has: a one-letter label.
  await expect(page.locator('[data-rich-block-type="tabs"] [role="tab"]').filter({ hasText: /^\s*Q\s*$/ })).toHaveCount(1);
  const misses: string[] = [];
  for (const [name, locator] of controls(page)) {
    const count = await locator.count();
    expect(count, `${name} is in the fixture`).toBeGreaterThan(0);
    for (let index = 0; index < count; index += 1) {
      for (const miss of await missedTaps(locator.nth(index))) misses.push(`${name} #${index} ${miss}`);
    }
  }
  // The 44 px floor keeps the clip: a long shop name still ends in an ellipsis.
  // It also stays inside its own cell (beside a detail toggle too), so it never covers the next column.
  for (const clipped of await page.locator('td .cell-link.truncate').all()) {
    const fit = await clipped.evaluate(link => {
      const own = link.getBoundingClientRect(), cell = link.closest('td')!.getBoundingClientRect();
      return { text: link.textContent, ellipsis: getComputedStyle(link).textOverflow === 'ellipsis' && link.scrollWidth > link.clientWidth, inside: own.right <= cell.right + 0.5 };
    });
    expect(fit, `clipped link ${fit.text}`).toEqual({ text: fit.text, ellipsis: true, inside: true });
  }
  return misses;
}

test.describe('phone', () => {
  test.skip(({ viewport }) => (viewport?.width ?? 0) > 640, 'phone layout only');

  // `embedded` is the in-app viewer and the Library reader; `standalone` the published page.
  for (const surface of ['embedded', 'standalone']) {
    test(`every native control takes a tap within 44 px of its centre (${surface})`, async ({ page }) => {
      await open(page, `?targets=1&pages=1&surface=${surface}`);
      expect(await everyControlMisses(page)).toEqual([]);
    });
  }

  test('the pinned row actions leave most of a narrow table visible', async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 700 });
    await open(page, '?targets=1&pages=1&layout=table');
    const services = page.locator('[data-rich-block-type="data_table"]').filter({ hasText: 'Service log' });
    const cell = services.locator('tbody td.row-action-cell').first();
    // The service log has four actions per row; they load after the table.
    const actions = cell.locator(':is(button, summary)');
    await expect(actions).toHaveCount(4);
    const misses: string[] = [];
    for (let index = 0; index < 4; index += 1) {
      for (const miss of await missedTaps(actions.nth(index))) misses.push(`row action #${index} ${miss}`);
    }
    expect(misses).toEqual([]);
    // The column is pinned over the table's own scrolling area: it may cover at most half of it.
    const share = await cell.evaluate(element => element.getBoundingClientRect().width / element.closest('.scroll')!.clientWidth);
    expect(share).toBeLessThanOrEqual(0.5);
  });
});

test.describe('touch screen from 640 px', () => {
  test.skip(() => test.info().project.name !== 'chromium-1440', 'one wide touch run');
  test.use({ viewport: { width: 800, height: 1000 }, hasTouch: true });

  test('every native control, also a card summary, takes a tap within 44 px of its centre', async ({ page }) => {
    await open(page, '?targets=1&pages=1&layout=cards');
    expect(await page.evaluate(() => matchMedia('(pointer: coarse)').matches), 'a coarse pointer').toBe(true);
    await expect(page.locator('[data-rich-table-layout="cards"] .row-action-menu > summary').first()).toBeVisible();
    expect(await everyControlMisses(page)).toEqual([]);
  });
});

test.describe('desktop', () => {
  test.skip(({ viewport }) => (viewport?.width ?? 0) <= 640, 'desktop layout only');

  test('a mouse keeps the dense controls', async ({ page }) => {
    await open(page, '?targets=1&pages=1&layout=table');
    const height = async (locator: Locator) => (await locator.first().boundingBox())!.height;
    expect(await height(page.locator('td.row-action-cell button'))).toBeLessThanOrEqual(24);
    expect(await height(page.locator('.rich-actions-block .action-launcher button'))).toBeLessThanOrEqual(32);
    expect(await height(page.locator('.rich-page-navigation [role="tab"]'))).toBeLessThanOrEqual(40);
  });
});
