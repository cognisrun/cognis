import { expect, test, type Page } from '@playwright/test';

const entry = '/e2e/fixtures/rich-layouts/index.html';
// The dev server compiles the lazy blocks on the first visit.
test.setTimeout(180_000);

test('metric icons replace both heading dots, plain labels keep one', async ({ page }) => {
  await page.addInitScript(() => {
    Object.assign(window, { __capture: { media: {}, payload: {
      type: 'pulse', title: 'Snapshot', blocks: [
        { type: 'dashboard', blocks: [
          { type: 'metric', icon: 'flag', label: 'Launch', value: '14:30' },
          { type: 'metric', icon: 'info', label: 'Hilltop', value: '6–9 °C', description: 'Clear later' },
          { type: 'metric', icon: 'scale', label: 'Mass', value: '28 kg' },
          { type: 'metric', icon: 'check', label: 'Reviews', value: '5 PR' },
        ] },
        { type: 'metric', label: 'Queue', value: 3 },
      ],
    } } });
  });
  const headings = page.locator('.rich-metric-heading');
  for (const family of ['paper', 'classic', 'porcelain']) for (const theme of ['dark', 'light']) {
    await page.goto(`${entry}?family=${family}&theme=${theme}&surface=embedded`);
    await headings.first().waitFor();
    await expect(headings).toHaveCount(5);
    await expect(headings.locator('.rich-icon svg')).toHaveCount(4);
    await page.evaluate(() => document.fonts.ready);
    const markers = await headings.evaluateAll(nodes => nodes.map(node =>
      [...node.children].filter(child => getComputedStyle(child, '::before').content !== 'none').length
    ));
    expect(markers).toEqual([0, 0, 0, 0, 1]);
    await expect(page.locator('.rich-metric-heading > :not(.rich-icon, .rich-metric-label)')).toHaveCount(0);
    const tiles = await headings.locator('.rich-icon').evaluateAll(icons => icons.map(icon => {
      const tile = icon.getBoundingClientRect();
      const label = icon.nextElementSibling!.getBoundingClientRect();
      const neutral = document.createElement('span');
      neutral.style.color = 'var(--rich-tone-neutral-fg)';
      icon.append(neutral);
      const expected = getComputedStyle(neutral).color;
      neutral.remove();
      return {
        offset: Math.abs(tile.top + tile.height / 2 - label.top - label.height / 2),
        gap: label.left - tile.right,
        color: getComputedStyle(icon).color,
        expected,
      };
    }));
    for (const tile of tiles) {
      expect(tile.offset).toBeLessThan(1);
      expect(tile.gap).toBeGreaterThan(3);
      expect(tile.gap).toBeLessThan(12);
      expect(tile.color).toBe(tile.expected);
    }
  }
});

test('checklist distinguishes status from a pending action', async ({ page }) => {
  await page.addInitScript(() => {
    Object.assign(window, { __capture: { media: {}, payload: {
      title: 'Tasks', actions: { update: { label: 'Update', workflow: 'update', inputs: {
        id: { type: 'text', max_length: 100 }, done: { type: 'boolean' },
      } } },
      blocks: [{ type: 'checklist', items: [{ title: 'Ready', done: true }] },
        { type: 'checklist', run: 'update', items: [{ id: 'a', title: 'Review' }] }],
    } } });
  });
  await page.goto(entry);
  const status = page.getByRole('checkbox', { name: 'Ready' });
  await expect(status).toBeDisabled();
  await expect(status).toBeChecked();
  const box = page.getByRole('checkbox', { name: 'Review' });
  await expect(box).toBeEnabled();
  await box.click();
  await expect(box).toBeDisabled();
  await expect(box).not.toBeChecked();
  await expect(page.getByText(/Saving…|Running…/)).toBeVisible();
});

test('family trees fit two generations and keep the available height for larger trees', async ({ page, viewport }) => {
  await page.addInitScript(() => {
    const people = Array.from({ length: 60 }, (_, i) => ({ id: `p${i}`, name: `Person ${i}` }));
    const parents = ['p2', 'p3'].flatMap(child => ['p0', 'p1'].map(parent => ({ child, parent })));
    const tree = { type: 'family_tree', focus_param: 'focus', people: people.slice(0, 4), parents };
    const large = { ...tree, people, height: 400,
      parents: [...parents, ...people.slice(4).map(({ id }) => ({ child: id, parent: 'p2' }))] };
    Object.assign(window, { __capture: { media: {}, payload: {
      title: 'Family', params: { focus: { type: 'text', default: '' } }, blocks: [tree, large],
    } } });
  });
  await page.goto(entry);
  const trees = page.locator('.tree-viewport');
  await expect(trees.first().locator('[data-person]')).toHaveCount(4, { timeout: 150_000 });
  await expect(trees.last().locator('[data-person]')).toHaveCount(60);
  await expect(trees.last()).toHaveCSS('height', viewport!.width < 640 ? '440px' : '400px');
  await expect.poll(() => trees.first().evaluate(tree => {
    const cards = Array.from(tree.querySelectorAll('[data-person]'), card => card.getBoundingClientRect());
    const box = tree.getBoundingClientRect();
    const above = Math.min(...cards.map(c => c.top)) - box.top - 64;
    const below = box.bottom - 8 - Math.max(...cards.map(c => c.bottom));
    return { padding: Math.round(above + below), offset: Math.round(Math.abs(above - below)) };
  })).toEqual({ padding: 34, offset: 0 }); // Two 16px margins and the viewport border.
});

async function open(page: Page, search = '') {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(`${entry}${search}`);
  await expect(page.locator('[data-rich-block-type="data_table"]').first()).toBeVisible({ timeout: 150_000 });
  return errors;
}

const sidewaysOverflow = (page: Page) => page.evaluate(() =>
  document.documentElement.scrollWidth - document.documentElement.clientWidth);

test.describe('phone', () => {
  test.skip(({ viewport }) => (viewport?.width ?? 0) > 640, 'phone layout only');

  test('a table with an image column shows picture cards, runs a card action and does not scroll sideways', async ({ page }) => {
    const errors = await open(page);
    const cards = page.locator('[data-rich-table-layout="cards"] li.card');
    await expect(cards).toHaveCount(2);
    await expect(page.locator('[data-rich-block-type="data_table"]').filter({ hasText: 'Your cars' }).locator('table')).toHaveCount(0);
    await expect(cards.first().locator('img')).toBeVisible();
    await expect(cards.first().locator('.badge')).toContainText('Due soon');
    const box = await cards.first().boundingBox();
    expect(box!.width).toBeGreaterThan(300);
    expect(box!.x + box!.width).toBeLessThanOrEqual(390);
    expect(await sidewaysOverflow(page)).toBe(0);

    // The keyed action is a direct run button with a visible label; it submits the row's key.
    await cards.first().getByRole('button', { name: /Rate car/ }).click();
    await expect.poll(() => page.evaluate(() => (window as unknown as { __runs: { action: string; inputs: unknown }[] }).__runs)).toEqual(
      [expect.objectContaining({ action: 'rate', inputs: { car: 'wagon' } })]);
    // The mapped action opens its form from the same card.
    await cards.nth(1).getByLabel('Add service · hatch').click();
    await expect(page.getByRole('dialog', { name: 'Add service · hatch' })).toBeVisible();

    expect(errors).toEqual([]);
  });

  test('layout table keeps the table on a phone', async ({ page }) => {
    await open(page, '?layout=table');
    await expect(page.locator('[data-rich-block-type="data_table"]').first().locator('table')).toBeVisible();
    await expect(page.locator('[data-rich-table-layout="cards"]')).toHaveCount(0);
  });

  test('the focus callout, list rows and empty state fit the screen', async ({ page }) => {
    await open(page);
    const focus = page.locator('.rich-callout-focus');
    await expect(focus).toContainText('inspection in 7 weeks');
    await expect(focus.getByRole('button', { name: 'Add service' })).toBeVisible();
    const rows = page.locator('[data-rich-table-layout="list"] li.row');
    await expect(rows).toHaveCount(2);
    await expect(rows.first().locator('.when')).toHaveText('31 Jan 2027');
    const empty = page.locator('.rich-empty-state');
    await expect(empty).toContainText('No sold cars');
    await expect(empty.getByRole('button', { name: 'Add a car' })).toBeVisible();
    for (const block of [focus, rows.first(), empty]) {
      const box = await block.boundingBox();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(390);
    }
    expect(await sidewaysOverflow(page)).toBe(0);
  });
});

/** WCAG contrast of two CSS colours, normalised through a canvas so any colour syntax works. */
const contrast = (page: Page, foreground: string, background: string) => page.evaluate(([fg, bg]) => {
  const rgb = (css: string) => {
    const context = document.createElement('canvas').getContext('2d')!;
    context.fillStyle = css;
    context.fillRect(0, 0, 1, 1);
    return Array.from(context.getImageData(0, 0, 1, 1).data.slice(0, 3));
  };
  const luminance = ([r, g, b]: number[]) => [r, g, b].map(v => (v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
    .reduce((sum, v, index) => sum + v * [0.2126, 0.7152, 0.0722][index], 0);
  const [a, b] = [luminance(rgb(fg)), luminance(rgb(bg))];
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}, [foreground, background]);

test.describe('page tabs and metric strip', () => {
  test('the selected page tab is outlined with at least 3:1 against the page in every light and dark theme', async ({ page }) => {
    for (const family of ['classic', 'porcelain', 'paper']) {
      for (const theme of ['light', 'dark']) {
        await open(page, `?pages=1&family=${family}&theme=${theme}&surface=embedded`);
        const selected = page.getByRole('tab', { selected: true });
        const style = await selected.evaluate(tab => {
          let element: HTMLElement | null = tab.parentElement;
          let backdrop = 'rgb(255, 255, 255)';
          for (; element; element = element.parentElement) {
            const colour = getComputedStyle(element).backgroundColor;
            if (!/rgba\(.*,\s*0\)|transparent/.test(colour)) { backdrop = colour; break; }
          }
          const css = getComputedStyle(tab);
          return { width: css.borderTopWidth, colour: css.borderTopColor, backdrop };
        });
        expect(style.width, `${family} ${theme}`).toBe('1px');
        expect(await contrast(page, style.colour, style.backdrop), `${family} ${theme}`).toBeGreaterThanOrEqual(3);
      }
    }
  });
});

test.describe('page tabs on a phone', () => {
  test.skip(({ viewport }) => (viewport?.width ?? 0) > 640, 'phone layout only');

  /** How far a tab sits inside the row's edges; a negative side is clipped (a pixel of rounding is allowed). */
  const roomAround = async (page: Page, name: string) => {
    const row = (await page.locator('.rich-page-navigation .tabs-scroll').boundingBox())!;
    const tab = (await page.getByRole('tab', { name }).boundingBox())!;
    return { left: tab.x - row.x, right: row.x + row.width - (tab.x + tab.width) };
  };

  test('the row scrolls to the selected tab on load and on selection, and fades where more tabs wait', async ({ page }) => {
    // The Garden page holds no table, so wait for the tabs instead of the usual first data table.
    await page.goto(`${entry}?pages=1#garden`);
    await expect(page.getByRole('tablist', { name: 'Document pages' })).toBeVisible({ timeout: 150_000 });
    const strip = page.locator('.rich-page-navigation .tabs-scroll');
    await expect(page.getByRole('tab', { name: 'Garden', selected: true })).toBeVisible();
    await expect(strip).toHaveAttribute('data-more-before', 'true');
    await expect(strip).toHaveAttribute('data-more-after', 'false');
    expect(Math.min(...Object.values(await roomAround(page, 'Garden')))).toBeGreaterThanOrEqual(-1);

    await page.getByRole('tab', { name: 'For you' }).click();
    await expect(strip).toHaveAttribute('data-more-before', 'false');
    await expect(strip).toHaveAttribute('data-more-after', 'true');
    expect(Math.min(...Object.values(await roomAround(page, 'For you')))).toBeGreaterThanOrEqual(-1);

    await page.getByRole('tab', { name: 'Checks' }).click();
    // A middle tab keeps its next neighbour showing, not just its own edge.
    const checks = await roomAround(page, 'Checks');
    expect(checks.left).toBeGreaterThanOrEqual(-1);
    expect(checks.right).toBeGreaterThanOrEqual(16);
  });
});

test.describe('desktop', () => {
  test.skip(({ viewport }) => (viewport?.width ?? 0) < 1000, 'desktop layout only');

  test('an icon metric keeps its label next to the icon', async ({ page }) => {
    await open(page, '?metrics=1');
    const headings = page.locator('.rich-metric-heading');
    await expect(headings).toHaveCount(3);
    for (let index = 0; index < 3; index++) {
      const gap = await headings.nth(index).evaluate(heading => {
        const icon = heading.querySelector('.rich-icon')!.getBoundingClientRect();
        const label = heading.querySelector(':scope > span:not(.rich-icon)')!.getBoundingClientRect();
        return label.left - icon.right;
      });
      expect(gap).toBeLessThan(16);
    }
  });

  test('keeps the table on a desktop and shows cards only when asked', async ({ page }) => {
    await open(page);
    await expect(page.locator('[data-rich-block-type="data_table"]').first().locator('table')).toBeVisible();
    await expect(page.locator('[data-rich-table-layout="cards"]')).toHaveCount(0);
    await page.goto(`${entry}?layout=cards`);
    await expect(page.locator('[data-rich-table-layout="cards"] li.card')).toHaveCount(2);
  });
});
