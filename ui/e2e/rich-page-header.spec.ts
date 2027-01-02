import { execFileSync } from 'node:child_process';
import { devices, expect, test, type Browser, type BrowserContext, type Locator, type Page } from '@playwright/test';
import { installLibraryFixture, installLibraryRoutes, libraryCatalog } from './library-fixture';
import { pagesFixtures, type PagesFixtureName } from './fixtures/rich-pages-fixtures';

const surfaces = ['chat card', 'chat fullscreen', 'library', 'standalone'] as const;
/** The controller's real custom block shell, served the way the controller serves it. */
const customFrame: { html: string; csp: string } = JSON.parse(execFileSync('uv', ['run', '--no-sync', 'python', '-c',
  'import json; from cognis.rendering.custom_frame import CUSTOM_FRAME_CSP as c, CUSTOM_FRAME_HTML as h; print(json.dumps({"html": h, "csp": c}))'],
{ cwd: '..', encoding: 'utf8' }));
test('phone app header: overflow keeps the selected label whole and compact navigation replaces the tabs', async ({ browser, browserName }) => {
  const context = await newContext(browser, browserName, 390);
  try {
    const page = await context.newPage();
    await open(page, 'library', 'orchard');
    const tabs = page.getByRole('tablist', { name: 'Document pages' });
    await expect(tabs).toBeVisible();
    const toolbar = page.getByTestId('document-toolbar');
    await expect(toolbar.locator('summary:visible, button:visible')).toHaveCount(2);
    await toolbar.getByLabel('More document actions').first().click();
    await expect(toolbar.getByRole('button', { name: /Comments|Listen to this document/ }).first()).toBeVisible();
    await page.keyboard.press('Escape');
    expect(await tabs.evaluate(row => row.scrollWidth > row.clientWidth)).toBe(true);
    await tabs.getByRole('tab').first().press('End');
    const last = tabs.getByRole('tab').last();
    await last.press('Enter');
    await expect(last).toHaveAttribute('aria-selected', 'true');
    await expect(last).toBeInViewport({ ratio: 0.99 });
    await page.addStyleTag({ content: '[id*="-pages-panel-"] { min-height: 1800px !important; }' });
    const title = page.getByTestId('document-toolbar-title');
    await scrollSurface(page, 'library', 900);
    await expect(title).toBeInViewport();
    await expect(title).toContainText('Comparison');
    await expect.poll(() => title.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    await expect(tabs).not.toBeInViewport();
    await scrollSurface(page, 'library', 50);
    await expect(title).toBeHidden();
    await expect(last).toBeInViewport({ ratio: 0.99 });
    expect((await page.getByTestId('document-toolbar').boundingBox())!.y +
      (await page.getByTestId('document-toolbar').boundingBox())!.height).toBeLessThanOrEqual((await tabs.boundingBox())!.y);
  } finally { await context.close(); }
});
test('phone app header: the page row scrolls by its arrows and by a swipe, and stays where it was left', async ({ browser, browserName }) => {
  const context = await newContext(browser, browserName, 390);
  try {
    const page = await context.newPage();
    await open(page, 'standalone', 'orchard');
    const tabs = page.getByRole('tablist', { name: 'Document pages' });
    await expect(tabs).toBeVisible();
    const scroll = () => tabs.evaluate(row => row.scrollLeft);
    const box = async () => JSON.stringify(await tabs.boundingBox());
    const atRest = await box();
    await expect(page.getByRole('button', { name: 'Earlier pages' })).toHaveCount(0);

    const width = await tabs.evaluate(row => row.clientWidth);
    await page.getByRole('button', { name: 'More pages' }).click();
    // About a screenful, and it stays there: the row neither snaps back to the selected tab nor shifts sideways.
    await expect.poll(scroll).toBeGreaterThan(width * 0.6);
    const moved = await scroll();
    await page.waitForTimeout(400);
    expect(await scroll()).toBe(moved);
    expect(await box()).toBe(atRest);
    await expect(page.getByRole('button', { name: 'Earlier pages' })).toBeVisible();
    // Every tab stays drawn while the row moves; only the edges fade.
    expect(await tabs.getByRole('tab').evaluateAll(list => list.filter(tab => getComputedStyle(tab).opacity !== '1').length)).toBe(0);
    await page.getByRole('button', { name: 'Earlier pages' }).click();
    await expect.poll(scroll).toBe(0);
    await expect(page.getByRole('button', { name: 'Earlier pages' })).toHaveCount(0);

    if (browserName === 'chromium') {
      // A real touch swipe (the browser's own gesture pipeline): the row scrolls, the page neither zooms nor
      // turns to another page, and the row stays where the finger left it.
      const cdp = await context.newCDPSession(page);
      const rect = (await tabs.boundingBox())!;
      const x = Math.round(rect.x + rect.width / 2), y = Math.round(rect.y + rect.height / 2);
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
      for (let step = 1; step <= 12; step++) {
        await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: x - step * 18, y }] });
        await page.waitForTimeout(16);
      }
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
      await expect.poll(scroll).toBeGreaterThan(100);
      const swiped = await scroll();
      // The fling may carry it further, never back.
      await page.waitForTimeout(1200);
      const settled = await scroll();
      expect(settled).toBeGreaterThanOrEqual(swiped);
      await page.waitForTimeout(400);
      expect(await scroll()).toBe(settled);
      expect(await page.evaluate(() => visualViewport!.scale)).toBe(1);
      await expect(tabs.getByRole('tab').first()).toHaveAttribute('aria-selected', 'true');
    }

    // The selected tab is brought into view, whole.
    await tabs.getByRole('tab').first().press('End');
    const last = tabs.getByRole('tab').last();
    await expect(last).toHaveAttribute('aria-selected', 'true');
    const inside = () => last.evaluate(tab => {
      const row = tab.closest('[role=tablist]')!.getBoundingClientRect();
      const own = tab.getBoundingClientRect();
      return own.left >= row.left - 1 && own.right <= row.right + 1;
    });
    await expect.poll(inside).toBe(true);
    await expect(page.getByRole('button', { name: 'More pages' })).toHaveCount(0);
  } finally { await context.close(); }
});

test('phone reader: the status bar samples the app colour from a fixed strip that paints nothing, and the theme colour again once it closes', async ({ browser, browserName }, info) => {
  const context = await newContext(browser, browserName, 390);
  try {
    const page = await context.newPage();
    await open(page, 'chat card', 'orchard');
    const view = page.getByTestId('rich-deliverable-full-view');
    const strip = page.locator('[data-status-bar-colour]');
    // WebKit colours the status bar of a Home Screen app from a fixed, full-width element more than 10px tall
    // at the top edge, by its background-color (LocalFrameView::fixedContainerEdges).
    const state = () => strip.evaluate(node => {
      const style = getComputedStyle(node);
      const rect = node.getBoundingClientRect();
      const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')!.content;
      const hex = (rgb: string) => '#' + rgb.match(/\d+/g)!.slice(0, 3).map(n => Number(n).toString(16).padStart(2, '0')).join('');
      node.style.pointerEvents = 'auto';
      const topmost = document.elementFromPoint(innerWidth / 2, 4) === node;
      node.style.pointerEvents = '';
      return { position: style.position, top: rect.top, height: rect.height, wide: rect.width >= innerWidth * 0.9,
        colour: hex(style.backgroundColor), meta: meta.toLowerCase(), topmost };
    });
    const colours = async () => { const { colour, meta } = await state(); return { colour, meta }; };
    const fullscreen = page.getByRole('button', { name: 'Open fullscreen' });
    await expect(fullscreen).toBeVisible();
    const theme = await colours();
    expect(theme.colour, 'the strip carries the theme colour').toBe(theme.meta);
    await fullscreen.click();
    await expect(view.locator('.rich-app-band')).toBeVisible();
    await expect.poll(async () => { const now = await state(); return now.colour === now.meta && now.colour !== theme.colour; }).toBe(true);
    const rest = await state();
    expect(rest).toMatchObject({ position: 'fixed', top: 0, wide: true, topmost: true });
    expect(rest.height).toBeGreaterThan(10);
    // It paints nothing: the band looks the same with and without it.
    const clip = { x: 0, y: 0, width: 390, height: 16 };
    const withStrip = await page.screenshot({ clip });
    await strip.evaluate(node => { node.style.display = 'none'; });
    const without = await page.screenshot({ clip });
    await strip.evaluate(node => { node.style.display = ''; });
    expect(withStrip.equals(without)).toBe(true);
    await page.screenshot({ path: info.outputPath(`status-strip-rest-${browserName}.png`) });
    // Scrolled into the compact row, the strip follows the colour at the top edge.
    await view.locator('[id*="-pages-panel-"]').first().evaluate(panel => panel.append(Object.assign(document.createElement('div'), { style: 'height: 2400px' })));
    await scrollSurface(page, 'chat fullscreen', 900);
    await expect(view.locator('[data-floating]')).toBeVisible();
    await expect.poll(async () => { const now = await state(); return now.colour === now.meta; }).toBe(true);
    await page.keyboard.press('Escape');
    await expect(view).toBeHidden();
    // The strip stays for the whole session, or iOS would not sample the theme colour again.
    await expect.poll(colours).toEqual(theme);
  } finally { await context.close(); }
});

for (const width of [1280, 1440, 1920]) {
  test(`app band with contents open at ${width}: one full-width band above contents and page`, async ({ browser, browserName }, info) => {
    test.setTimeout(120_000);
    const context = await newContext(browser, browserName, width);
    try {
      const page = await context.newPage();
      for (const surface of ['standalone', 'library', 'chat fullscreen'] as const) {
        await open(page, surface, 'long');
        const scope = scopeOf(page, surface);
        const band = scope.locator('.rich-app-band').first();
        await expect(band).toBeVisible();
        const toc = scope.locator('aside.rich-toc');
        if (!await toc.isVisible()) await scope.getByRole('button', { name: 'Open table of contents' }).first().click();
        await expect(toc).toBeVisible();
        const geometry = await band.evaluate(node => {
          const host = node.closest<HTMLElement>('[data-app-band]')!;
          const paint = getComputedStyle(node, '::before');
          const rect = node.getBoundingClientRect();
          const left = rect.left + parseFloat(paint.left);
          let scroller: HTMLElement | null = host;
          while (scroller && !(scroller.scrollWidth > scroller.clientWidth + 1)) scroller = scroller.parentElement;
          // The reader's own edges: the window, or the library pane beside its list.
          const reader = host.getBoundingClientRect();
          return { left: left - reader.left - host.clientLeft, right: left + parseFloat(paint.width), bottom: rect.bottom,
            viewport: reader.left + host.clientLeft + host.clientWidth, window: document.documentElement.clientWidth,
            overflowing: scroller?.className ?? null, page: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            tile: paint.backgroundSize };
        });
        expect(geometry.overflowing, surface).toBeNull();
        expect(geometry.page, surface).toBeLessThanOrEqual(0);
        // One gradient across the whole reader, not a repeated tile starting at the band's own edge.
        expect(geometry.left, surface).toBeLessThanOrEqual(0);
        expect(geometry.right, surface).toBeGreaterThanOrEqual(geometry.viewport - 1);
        if (surface !== 'library') expect(geometry.viewport, surface).toBeGreaterThanOrEqual(geometry.window - 16);
        expect((await toc.boundingBox())!.y, surface).toBeGreaterThanOrEqual(geometry.bottom);
        await page.screenshot({ path: info.outputPath(`toc-${surface.replace(' ', '-')}-${width}-${browserName}.png`) });
      }
    } finally { await context.close(); }
  });
}

type Surface = typeof surfaces[number];

async function openLive(page: Page, body: object, choices: () => string[], blocks = {}, media_manifest = {}, mockMedia?: () => Promise<unknown>,
  respond: (item: string) => object = () => ({}), hash = '') {
  await installLibraryFixture(page);
  const id = 'chat-flow-review';
  await installLibraryRoutes(page, [{ ...libraryCatalog[0], id, lineage_id: id }]);
  await page.route(`**/api/v1/library/deliverables/${id}/content`, route => route.fulfill({ json: {
    deliverable_id: id, title: 'Inventory', format: 'rich', status: 'delivered', lineage_id: id,
    revision: 1, version: 1, latest_deliverable_id: id, latest_revision: 1, revision_count: 1, is_latest: true,
    content: 'Inventory', rich_payload: {
      type: 'dashboard', title: 'Inventory', timezone: 'UTC',
      data_sources: { src: { artifact: 'art_' + 'a'.repeat(32) } },
      params: { item: { type: 'enum', history: true, default: 'Mint', options: { query: 'SELECT id AS value FROM src' } } },
      ...body,
    },
  } }));
  await page.route('**/data?*', route => {
    const item = JSON.parse(new URL(route.request().url()).searchParams.get('params') ?? '{}').item ?? 'Mint';
    return route.fulfill({ json: {
      deliverable_id: id, source_vector: {}, params: { item }, options: { item: choices() },
      invalid_params: choices().includes(item) ? [] : ['item'], blocks, media_manifest,
      evaluated_at: '2026-01-01T00:00:00Z', evaluator_version: 'rich-data-2', ...respond(item),
    } });
  });
  await mockMedia?.();
  await page.goto(`/library/deliverable/${id}${hash}`);
}

for (const width of [320, 390, 768, 1440]) {
  test(`tree dock and navigation at ${width}`, async ({ browser, browserName }, info) => {
    const context = await newContext(browser, browserName, width);
    try {
      const page = await context.newPage();
      const people = Array.from({ length: 900 }, (_, i) => ({ id: `p${i}`, name: `Person ${i}` }));
      const parents = people.slice(1).map(({ id }, i) => ({ child: id, parent: `p${Math.floor(i / 2)}` }));
      await openLive(page, { title: 'Family tree', actions: { add: { label: 'Add person', inputs: {} } }, pages: [
        { id: 'tree', title: 'Family tree', layout: 'board', blocks: [
          { type: 'family_tree', people, parents, home: [{ id: 'p12' }], partners: [], ancestors: 4, descendants: 3 },
          { type: 'metric', title: 'People', value: 900 },
          { type: 'metric', title: 'Places', value: 48 },
          { type: 'actions', items: [{ run: 'add', label: 'Přidat osobu', icon: 'plus' }] },
        ] },
        ...['Directory', 'Photo albums', 'Locations', 'Documents', 'Timeline'].map((title, i) =>
          ({ id: `list${i}`, title, blocks: [{ type: 'markdown', content: title }] })),
      ] }, () => ['Mint']);
      await expect(page.locator('.tree-card.focus')).toBeVisible();
      const dock = page.locator('.board-overlays');
      await expect(dock.getByText('Přidat osobu')).toBeVisible();
      await page.screenshot({ path: info.outputPath(`board-${width}.png`) });
      const nav = (await page.locator('.rich-page-navigation').boundingBox())!;
      const tools = (await page.getByTestId('document-toolbar').boundingBox())!;
      expect.soft(nav.x + nav.width).toBeLessThanOrEqual(tools.x);
      const box = (await dock.boundingBox())!;
      const canvas = (await page.locator('.tree-viewport').boundingBox())!;
      expect.soft(box.x - canvas.x).toBeLessThan(17);
      expect.soft(box.height).toBeLessThanOrEqual(64);
      const reader = (await page.locator('.resource-reader').boundingBox())!;
      expect.soft(box.y + box.height).toBeCloseTo(Math.min(reader.y + reader.height, page.viewportSize()!.height), 0);
      if (width < 768) expect.soft(box.width).toBeCloseTo(canvas.width, 0);
      expect.soft(canvas.y + canvas.height).toBeLessThanOrEqual(box.y + 1);
      await expect(dock.getByRole('button', { name: 'Přidat osobu' })).toBeInViewport({ ratio: .99 });
      for (const chip of await dock.locator('.rich-metric').all()) {
        expect(await chip.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      }
    } finally { await context.close(); }
  });

  test(`hero gallery at ${width}`, async ({ browser, browserName }, info) => {
    const context = await newContext(browser, browserName, width);
    try {
      const page = await context.newPage();
      const key = 'b'.repeat(32);
      const items = [{ title: 'Mountain pass', image: `art_${key}` }];
      const mockMedia = () => page.route(`**/*media_${key}*`, route => route.fulfill({ contentType: 'image/svg+xml',
        body: `<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="800">
          <path fill="#f3c995" d="M0 0h1600v800H0z"/><circle fill="#fff2c4" cx="950" cy="320" r="118"/>
          <path fill="#bb6854" d="M0 560L550 200 960 530 1320 290 1600 520V800H0"/>
          <path fill="#264550" d="M0 340L750 640 1600 400V800H0"/></svg>` }));
      await openLive(page, { pages: [
        { id: 'view', title: 'Landscape', blocks: [{ type: 'gallery', size: 'hero', items: { query: 'SELECT * FROM src' } }] },
        { id: 'list', title: 'List', blocks: [{ type: 'markdown', content: 'Overview' }] },
      ] }, () => ['Mint'], { '$.pages[0].blocks[0]': { status: 'fresh', fields: { items } } },
      { [`media_${key}`]: { artifact_ref: items[0].image, mime_type: 'image/jpeg' } }, mockMedia);
      const image = page.locator('.qg img');
      await expect(image).toBeVisible();
      await image.evaluate(el => (el as HTMLImageElement).decode());
      await page.screenshot({ path: info.outputPath(`hero-${width}.png`) });
      const box = (await image.boundingBox())!;
      expect(box.width).toBeGreaterThan((await page.locator('.qg').boundingBox())!.width - 5);
      expect(box.height).toBeCloseTo(Math.min(480, box.width / 2), 0);
      await expect(image).toHaveCSS('object-fit', 'cover');
    } finally { await context.close(); }
  });
}

for (const width of [390, 1440]) {
  test(`board page at ${width}`, async ({ browser, browserName }) => {
    const context = await newContext(browser, browserName, width);
    try {
      const page = await context.newPage();
      await openLive(page, { pages: [
        { id: 'board', title: 'Board', layout: 'board', blocks: [
          { type: 'family_tree', people: [], relationships: [] },
          { type: 'markdown', content: '12 records' },
        ] },
        { id: 'list', title: 'List', blocks: [{ type: 'markdown', content: 'Overview' }] },
      ] }, () => ['Mint']);
      const canvas = page.locator('.tree-viewport');
      await expect(canvas).toBeVisible();
      for (const height of [844, 650]) {
        await page.setViewportSize({ width, height });
        await expect.poll(async () => canvas.evaluate(el => {
          const box = el.getBoundingClientRect();
          const header = document.querySelector('.rich-app-band')!.getBoundingClientRect();
          const host = el.closest('[data-app-band]')!.getBoundingClientRect();
          return { left: box.left - host.left, right: box.right - host.right, top: box.top - header.bottom,
            bottom: box.bottom - document.querySelector('.board-overlays')!.getBoundingClientRect().top,
            edge: document.querySelector('.board-overlays')!.getBoundingClientRect().bottom - innerHeight,
            extra: Math.max(0, header.height - 70) };
        })).toEqual({ left: expect.closeTo(0, 0), right: expect.closeTo(0, 0), top: expect.closeTo(0, 0),
          bottom: expect.closeTo(0, 0), edge: expect.closeTo(0, 0), extra: 0 });
        const overlay = (await page.getByText('12 records').boundingBox())!;
        expect(overlay.y + overlay.height).toBeLessThan(height);
        expect(overlay.y).toBeGreaterThan((await canvas.boundingBox())!.y);
      }
    } finally { await context.close(); }
  });

  test(`directional transitions at ${width}`, async ({ browser, browserName }) => {
    const context = await newContext(browser, browserName, width);
    try {
      const page = await context.newPage();
      await page.emulateMedia({ reducedMotion: 'no-preference' });
      await page.addInitScript(() => {
        const animate = Element.prototype.animate;
        Element.prototype.animate = function (frames, timing) {
          const animation = animate.call(this, frames, timing);
          if (this.id.includes('-pages-panel-') && animation.effect instanceof KeyframeEffect) {
            const start = animation.effect.getKeyframes()[0];
            document.body.dataset.motion = JSON.stringify([start.transform, animation.effect.getTiming().duration]);
          }
          return animation;
        };
      });
      await openLive(page, { pages: [
        { id: 'list', title: 'List', blocks: [{ type: 'markdown', content: 'Overview' }] },
        { id: 'pick', title: 'Pick', blocks: [{ type: 'select', param: 'item' },
          { type: 'markdown', content: 'Rose chosen', when: { param: 'item', equals: 'Rose' } }] },
      ] }, () => ['Mint', 'Rose']);
      const body = page.locator('body');
      await expect(page.getByText('Overview', { exact: true })).toBeVisible();
      expect(await body.getAttribute('data-motion')).toBeNull();
      await pageTab(body, 'Pick').click();
      await expect(body).toHaveAttribute('data-motion', /translateX\(\d+px\)/);
      if (width === 390) await page.locator('summary').filter({ hasText: 'Filters' }).click();
      await page.getByRole('button', { name: 'Rose' }).click();
      await expect(page.getByText('Rose chosen')).toBeVisible();
      await page.goBack();
      await expect(body).toHaveAttribute('data-motion', /translateX\(-\d+px\).*2[0-4]\d/);
      await page.goForward();
      await expect(body).toHaveAttribute('data-motion', /translateX\(\d+px\).*2[0-4]\d/);
      await page.emulateMedia({ reducedMotion: 'reduce' });
      await body.evaluate(node => node.removeAttribute('data-motion'));
      await page.goBack();
      await expect(page.getByText('Rose chosen')).toHaveCount(0);
      expect(await body.getAttribute('data-motion')).toBeNull();
    } finally { await context.close(); }
  });

  test(`gallery navigation at ${width}`, async ({ browser, browserName }) => {
    const context = await newContext(browser, browserName, width);
    try {
      const page = await context.newPage();
      const items = Array.from({ length: 32 }, (_, i) => ({ id: 'Rose', title: `Flower ${i}`, image: null,
        badges: [{ label: 'Due', tone: 'warning' }, { label: 'Booked', tone: 'info' }] }));
      await openLive(page, { pages: [
        { id: 'browse', title: 'Browse', blocks: [{ type: 'gallery', items: { query: 'SELECT * FROM src' },
          image_purpose: 'picture', link: { page: 'detail', param: 'item', value: 'id' } }] },
        { id: 'detail', title: 'Detail', blocks: [{ type: 'markdown', content: 'Selected flower' }] },
      ] }, () => ['Mint', 'Rose'], { '$.pages[0].blocks[0]': { status: 'fresh', fields: { items } } });
      const card = page.getByRole('button', { name: /Flower 30/ });
      await card.scrollIntoViewIfNeeded();
      await expect(card.getByText('Booked')).toBeVisible();
      const y = (await card.boundingBox())!.y;
      await card.click();
      await expect(page.getByText('Selected flower')).toBeVisible();
      expect(JSON.parse(new URL(page.url()).searchParams.get('params')!).item).toBe('Rose');
      await page.goBack();
      await expect(card).toBeInViewport();
      await expect.poll(async () => Math.abs((await card.boundingBox())!.y - y)).toBeLessThan(3);
      await page.goForward();
      await expect(page.getByText('Selected flower')).toBeVisible();
    } finally { await context.close(); }
  });

  test(`custom view on a linked page shows its data after the reload at ${width}`, async ({ browser, browserName }) => {
    const context = await newContext(browser, browserName, width);
    try {
      const page = await context.newPage();
      const shell = () => page.route('**/api/v1/deliverables/custom-frame', route => route.fulfill({
        contentType: 'text/html', headers: { 'content-security-policy': customFrame.csp }, body: customFrame.html,
      }));
      await openLive(page, { pages: [
        { id: 'browse', title: 'Browse', blocks: [{ type: 'gallery', items: { query: 'SELECT * FROM src' },
          image_purpose: 'picture', link: { page: 'detail', param: 'item', value: 'id' } }] },
        { id: 'detail', title: 'Detail', blocks: [{ type: 'custom', title: 'Picker', height: 120, params: ['item'],
          data: { items: { query: 'SELECT id FROM src' } },
          source: '<p id="out">Waiting</p><script>cognis.on("data", d => { document.getElementById("out").textContent = "Items: " + d.items.map(r => r.id).join(", "); });</script>' }] },
      ] }, () => ['Mint', 'Rose'], {
        '$.pages[0].blocks[0]': { status: 'fresh', fields: { items: [{ id: 'Mint', title: 'Mint card', image: null }] } },
        '$.pages[1].blocks[0]': { status: 'fresh', fields: { data: { items: [{ id: 'Mint' }, { id: 'Rose' }] } } },
      }, {}, shell);
      const view = page.frameLocator('iframe[data-testid="rich-custom-frame"]').frameLocator('iframe').locator('#out');
      const body = page.locator('body');
      await pageTab(body, 'Detail').click();
      await expect(view).toHaveText('Items: Mint, Rose');
      await pageTab(body, 'Browse').click();
      // The reload the card starts returns the same data; it arrives after the view mounted.
      await page.route('**/data?*', async route => { await new Promise(resolve => setTimeout(resolve, 1500)); await route.fallback(); });
      await page.getByRole('button', { name: /Mint card/ }).click();
      await expect(view).toHaveText('Items: Mint, Rose');
    } finally { await context.close(); }
  });

  test(`repeated page tabs at ${width}`, async ({ browser, browserName }) => {
    const context = await newContext(browser, browserName, width);
    try {
      const page = await context.newPage();
      let items = ['Mint', 'Rose'];
      const definition = { pages: [
        { id: 'browse', title: 'Browse', blocks: [{ type: 'gallery', items: { query: 'SELECT * FROM src' },
          image_purpose: 'picture', link: { page: 'detail', param: 'item', value: 'id' } }] },
        { id: 'detail', title: 'Detail', repeat: { query: 'SELECT id AS value, name AS label FROM src', param: 'item' },
          blocks: [{ type: 'select', param: 'item' }, { type: 'markdown', content: { bind: '{{ data.x }}' } }] },
      ] };
      const respond = (item: string) => ({
        page_tabs: { detail: items.map(value => ({ value, label: `${value} tab` })) },
        blocks: {
          '$.pages[0].blocks[0]': { status: 'fresh', fields: { items: [{ id: 'Mint', title: 'Mint card', image: null }] } },
          '$.pages[1].blocks[1]': { status: 'fresh', fields: { content: `Stock of ${item}` } },
        },
      });
      const body = page.locator('body');
      const tabs = body.locator('.rich-page-navigation [role=tab]');
      const shows = async (tab: string, text?: string) => {
        await expect(pageTab(body, tab)).toHaveAttribute('aria-selected', 'true');
        if (text) await expect(page.getByText(text, { exact: true })).toBeVisible();
      };
      const choose = async (name: string) => {
        if (width === 390) await page.locator('summary').filter({ hasText: 'Filters' }).click();
        await page.getByRole('button', { name, exact: true }).click();
      };
      await openLive(page, definition, () => items, {}, {}, undefined, respond);
      await expect(tabs).toHaveText(['Browse', 'Mint tab', 'Rose tab']);
      await shows('Browse');

      // A tab selects its row's value; Back and Forward step between tabs with their values.
      await pageTab(body, 'Rose tab').click();
      await shows('Rose tab', 'Stock of Rose');
      expect(new URL(page.url()).hash).toBe('#detail-Rose');
      await pageTab(body, 'Mint tab').click();
      await shows('Mint tab', 'Stock of Mint');
      await page.goBack();
      await shows('Rose tab', 'Stock of Rose');
      await page.goBack();
      await shows('Browse');
      await page.goForward();
      await shows('Rose tab', 'Stock of Rose');

      // A card that opens the repeated page lands on its own tab.
      await pageTab(body, 'Browse').click();
      await page.getByRole('button', { name: /Mint card/ }).click();
      await shows('Mint tab', 'Stock of Mint');
      await page.goBack();
      await shows('Browse');
      await page.goForward();
      await shows('Mint tab', 'Stock of Mint');

      // Choosing another value on the page moves the tab with it.
      await choose('Rose');
      await shows('Rose tab', 'Stock of Rose');
      expect(new URL(page.url()).hash).toBe('#detail-Rose');
      await page.goBack();
      await shows('Mint tab', 'Stock of Mint');

      // A link to a tab opens it with its value, in an open viewer and in a new one.
      await page.goto(`/library/deliverable/chat-flow-review#detail-Rose`);
      await shows('Rose tab', 'Stock of Rose');
      const linked = await context.newPage();
      await openLive(linked, definition, () => items, {}, {}, undefined, respond, '#detail-Rose');
      await expect(pageTab(linked.locator('body'), 'Rose tab')).toHaveAttribute('aria-selected', 'true');
      await expect(linked.getByText('Stock of Rose', { exact: true })).toBeVisible();
      await linked.close();

      // A tab whose row is gone falls back to the first page.
      items = ['Mint'];
      await page.reload();
      await expect(tabs).toHaveText(['Browse', 'Mint tab']);
      await shows('Browse');
    } finally { await context.close(); }
  });

  test(`query history at ${width}`, async ({ browser, browserName }) => {
    const context = await newContext(browser, browserName, width);
    try {
      const page = await context.newPage();
      let items = ['Rose', 'Mint', 'Iris'];
      await openLive(page, { blocks: [{ type: 'select', param: 'item' }] }, () => items);
      if (width === 390) await page.locator('summary').filter({ hasText: 'Filters' }).click();
      const choice = (name: string) => page.getByRole('button', { name, exact: true });
      await choice('Iris').click();
      await page.goBack();
      await expect(choice('Mint')).toHaveAttribute('aria-pressed', 'true');
      await page.goForward();
      await expect(choice('Iris')).toHaveAttribute('aria-pressed', 'true');
      await choice('Rose').click();
      items = ['Rose', 'Mint'];
      await page.goBack();
      await expect(choice('Mint')).toHaveAttribute('aria-pressed', 'true');
      await expect(choice('Iris')).toHaveCount(0);
    } finally { await context.close(); }
  });
}

/** A desktop window, or a phone: an iPhone profile in WebKit, a touch viewport in Chromium. */
async function newContext(browser: Browser, browserName: string, width: number): Promise<BrowserContext> {
  if (width >= 600) return browser.newContext({ viewport: { width, height: 900 }, reducedMotion: 'reduce' });
  const phone = browserName === 'webkit'
    ? { ...devices['iPhone 13'], viewport: { width, height: 844 } }
    : { viewport: { width, height: 844 }, isMobile: true, hasTouch: true };
  return browser.newContext({ ...phone, reducedMotion: 'reduce' });
}

async function open(page: Page, surface: Surface, fixture: PagesFixtureName) {
  if (surface === 'standalone') {
    await page.goto(`/rich-deliverable-fixture?fixture=${fixture}&surface=standalone&capture=viewer`);
    return;
  }
  if (surface === 'library') {
    await installLibraryFixture(page);
    await installLibraryRoutes(page, [{ ...libraryCatalog[0], id: 'chat-flow-review', lineage_id: 'chat-flow-review' }]);
    const payload = pagesFixtures[fixture];
    await page.route('**/api/v1/library/deliverables/chat-flow-review/content', route => route.fulfill({ json: {
      deliverable_id: 'chat-flow-review', title: payload.title, format: 'rich', status: 'delivered', lineage_id: 'chat-flow-review',
      revision: 1, version: 1, latest_deliverable_id: 'chat-flow-review', latest_revision: 1, revision_count: 1, is_latest: true,
      content: payload.title, rich_payload: payload,
    } }));
    await page.goto('/library/deliverable/chat-flow-review');
    return;
  }
  await page.goto(`/chat-deliverable-fixture?fixture=${fixture}&narrow`);
  if (surface === 'chat fullscreen') await page.getByRole('button', { name: 'Open fullscreen' }).click();
}

/** The part of the page that holds the document under test. */
function scopeOf(page: Page, surface: Surface): Locator {
  return surface === 'chat fullscreen' ? page.getByTestId('rich-deliverable-full-view')
    : surface === 'chat card' ? page.getByTestId('rich-deliverable').first() : page.locator('body');
}

const pageTab = (scope: Locator, name: string) =>
  scope.getByRole('tablist', { name: 'Document pages' }).getByRole('tab', { name, exact: true });

/** Nearest ancestor background that paints, i.e. the surface behind the page bar. */
async function surfaceBehind(bar: Locator) {
  return bar.evaluate(node => {
    const bg = (element: Element) => getComputedStyle(element).backgroundColor;
    let parent = node.parentElement;
    while (parent && /rgba\(.*, 0\)|transparent/.test(bg(parent))) parent = parent.parentElement;
    return { bar: bg(node), behind: parent ? bg(parent) : bg(document.body) };
  });
}

/** Scroll position of the surface that scrolls the document. */
async function scrollSurface(page: Page, surface: Surface, top: number) {
  await page.evaluate(({ surface, top }) => {
    const target = surface === 'chat fullscreen' ? document.querySelector<HTMLElement>('[data-testid="rich-deliverable-full-view"]')!
      : (() => {
        let element = document.querySelector<HTMLElement>('.rich-page-navigation')!.parentElement;
        while (element && !(/(auto|scroll)/.test(getComputedStyle(element).overflowY) && element.scrollHeight > element.clientHeight)) element = element.parentElement;
        return element;
      })();
    if (target) target.scrollTop = top;
    else window.scrollTo(0, top);
  }, { surface, top });
}

for (const width of [1440, 390]) {
  test.describe(`${width}px`, () => {
    for (const fixture of ['orchard', 'coffee'] as const) {
      for (const surface of surfaces) {
        test(`${fixture} on ${surface}: one header above a flat, sticky page bar`, async ({ browser, browserName }, info) => {
          const context = await newContext(browser, browserName, width);
          const page = await context.newPage();
          const errors: string[] = [];
          page.on('pageerror', error => { if (!/ResizeObserver loop/.test(error.message)) errors.push(error.message); });
          try {
            await open(page, surface, fixture);
            const scope = scopeOf(page, surface);
            const bar = scope.locator('.rich-page-navigation').first();
            await expect(bar).toBeVisible();
            const header = scope.getByTestId('rich-document-header');
            await expect(header).toHaveCount(1);
            const headerText = await header.innerText();
            // Document search covers the header like the rest of the document.
            await expect(header.locator('xpath=ancestor::*[@data-find-scope]')).toHaveCount(1);
            const tabs: string[] = pagesFixtures[fixture].pages.map(entry => entry.title);

            for (const title of tabs) {
              await pageTab(scope, title).click();
              await expect(pageTab(scope, title)).toHaveAttribute('aria-selected', 'true');
              // The same header, once, above the page bar.
              await expect(header).toHaveCount(1);
              expect(await header.innerText()).toBe(headerText);
              const [headerBox, barBox] = [await header.boundingBox(), await bar.boundingBox()];
              expect(headerBox!.y + headerBox!.height).toBeLessThanOrEqual(barBox!.y + 1);
            }
            // The first page does not repeat the header inside its content.
            await pageTab(scope, tabs[0]).click();
            const heading = (pagesFixtures[fixture].pages[0].blocks[0] as { title: string }).title;
            await expect(scope.getByText(heading, { exact: true })).toHaveCount(1);

            // Only inline cards and exports retain a flat bar. Interactive readers group the segments.
            const paint = await surfaceBehind(bar);
            if (surface === 'chat fullscreen' || surface === 'library') {
              expect(paint.bar).not.toBe(paint.behind);
            } else expect(paint.bar).toBe(paint.behind);

            // Content below the page bar, never above it.
            const content = scope.locator('[id*="-pages-panel-"]').first();
            expect((await content.boundingBox())!.y).toBeGreaterThanOrEqual((await bar.boundingBox())!.y + (await bar.boundingBox())!.height - 1);

            // The comment count is not wedged between header and page bar.
            const chip = scope.getByRole('button', { name: /\d+ (open|comments?)/i });
            if (await chip.count()) {
              expect((await chip.first().boundingBox())!.y).not.toBeGreaterThan((await header.boundingBox())!.y + (await header.boundingBox())!.height);
            }

            // Scrolled past the header, the bar stays in view.
            await pageTab(scope, tabs[tabs.length - 1]).click();
            // A short page cannot scroll past the header, so give it room to.
            await scope.locator('[id*="-pages-panel-"]').first().evaluate(panel => {
              panel.append(Object.assign(document.createElement('div'), { style: 'height: 2400px' }));
            });
            await scrollSurface(page, surface, 900);
            const stuck = await bar.boundingBox();
            expect(stuck!.y).toBeGreaterThanOrEqual(-1);
            expect(stuck!.y).toBeLessThan(140);
            expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
            await page.screenshot({ path: info.outputPath(`${fixture}-${surface.replace(' ', '-')}-${width}-scrolled.png`) });
            await scrollSurface(page, surface, 0);
            await pageTab(scope, tabs[0]).click();
            await page.screenshot({ path: info.outputPath(`${fixture}-${surface.replace(' ', '-')}-${width}.png`) });
            expect(errors).toEqual([]);
          } finally { await context.close(); }
        });
      }
    }

    for (const surface of surfaces) {
      test(`mermaid on ${surface}: fits the width and opens a zoomable viewer`, async ({ browser, browserName }, info) => {
        const context = await newContext(browser, browserName, width);
        const page = await context.newPage();
        try {
          await open(page, surface, 'orchard');
          const scope = scopeOf(page, surface);
          await pageTab(scope, '1. Shared press day').click();
          const diagram = scope.locator('.rich-mermaid').first();
          await expect(diagram.locator('svg')).toBeVisible({ timeout: 20_000 });
          const fit = await diagram.evaluate(node => {
            const svg = node.querySelector('svg')!.getBoundingClientRect();
            const box = node.getBoundingClientRect();
            const view = node.querySelector('svg')!.viewBox.baseVal;
            return { svgRight: svg.right, boxRight: box.right, overflow: node.scrollWidth - node.clientWidth,
              ratio: svg.width / svg.height, natural: view.width / view.height };
          });
          expect(fit.svgRight).toBeLessThanOrEqual(fit.boxRight + 1);
          expect(fit.overflow).toBeLessThanOrEqual(1);
          expect(Math.abs(fit.ratio - fit.natural) / fit.natural).toBeLessThan(0.02);
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
          await diagram.scrollIntoViewIfNeeded();
          await page.screenshot({ path: info.outputPath(`mermaid-${surface.replace(' ', '-')}-${width}.png`) });

          const enlarge = diagram.getByRole('button', { name: 'Enlarge diagram' });
          // Touch taps on a phone; the keyboard on a desktop, including inside the fullscreen view.
          if (width < 600) await enlarge.tap(); else { await enlarge.focus(); await page.keyboard.press('Enter'); }
          const viewer = page.getByRole('dialog', { name: 'Fruit path' });
          await expect(viewer).toBeVisible();
          const image = viewer.locator('.svg-image');
          await expect(image.locator('svg text, svg foreignObject').first()).toBeAttached();
          const canvas = viewer.locator('.image-canvas');
          const fitted = (await image.boundingBox())!.width;
          expect(fitted).toBeLessThanOrEqual((await canvas.boundingBox())!.width + 1);
          await viewer.getByRole('button', { name: 'Zoom in' }).first().click();
          await expect.poll(async () => (await image.boundingBox())!.width).toBeGreaterThan(fitted * 1.5);
          // Zoomed past the screen, the canvas pans.
          expect(await canvas.evaluate(node => node.scrollWidth > node.clientWidth + 1)).toBe(true);
          await page.screenshot({ path: info.outputPath(`mermaid-zoomed-${surface.replace(' ', '-')}-${width}.png`) });
          await page.keyboard.press('Escape');
          await expect(viewer).toBeHidden();
        } finally { await context.close(); }
      });
    }
  });
}
