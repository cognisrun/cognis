import { readFileSync } from 'node:fs';
import { resolve, basename } from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { selectViewerTheme } from './viewer-theme';

const build = resolve('standalone-build');
const manifest = JSON.parse(readFileSync(resolve(build, '.vite/manifest.json'), 'utf8'));
const entry = manifest['src/standalone.ts'];
async function openCanvas(page: Page, width: number, fixture: { id: string; [key: string]: unknown }) {
    await page.setViewportSize({ width, height: 900 });
    await page.route('**/api/v1/deliverables/standalone-assets/assets/*', async route => {
      const file = basename(new URL(route.request().url()).pathname);
      await route.fulfill({
        body: readFileSync(resolve(build, 'assets', file)),
        contentType: file.endsWith('.css') ? 'text/css' : file.endsWith('.woff2') ? 'font/woff2' : 'text/javascript',
      });
    });
    await page.route('**/rich-canvas-smoke', route => route.fulfill({
      contentType: 'text/html',
      body: `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
        ${entry.css.map((css: string) => `<link rel="stylesheet" href="/api/v1/deliverables/standalone-assets/${css}">`).join('')}
        </head><body><div id="cognis-deliverable-root"></div>
        <template id="cognis-deliverable-payload">${JSON.stringify({ ...fixture, instanceId: fixture.id }).replaceAll('<', '\\u003c')}</template>
        <script type="module" src="/api/v1/deliverables/standalone-assets/${entry.file}"></script></body></html>`,
    }));
    await page.goto('http://localhost/rich-canvas-smoke');
}

for (const width of [390, 1024, 1440]) {
  test(`standalone app band fits a scrolling page at ${width}`, async ({ page }, info) => {
    await page.emulateMedia({ colorScheme: 'dark' });
    await openCanvas(page, width, {
      id: 'field-notes', title: 'Field notes', content: '',
      payload: { type: 'dashboard', pages: [
        { id: 'today', title: 'Today', blocks: Array.from({ length: 20 }, (_, i) => ({
          type: 'markdown', content: `## Station ${i + 1}\n\nObservations from the ridge. Light winds, clear skies and good visibility across the valley.`,
        })) },
        { id: 'map', title: 'Map', blocks: [{ type: 'markdown', content: 'Locations' }] },
      ] },
    });
    await page.addStyleTag({ content: `html { overflow-y: scroll; scrollbar-gutter: stable }
      html::-webkit-scrollbar { display: block; width: 16px; height: 16px }
      html::-webkit-scrollbar-thumb { background: gray }` });
    const band = page.locator('.rich-app-band');
    await expect(band).toHaveCSS('isolation', 'isolate');
    await page.evaluate(() => document.fonts.ready);
    for (const top of [0, 900]) {
      await page.evaluate(y => window.scrollTo(0, y), top);
      await expect.poll(() => page.evaluate(() => scrollY)).toBe(top);
      const sizes = await band.evaluate(node => {
        const ancestors = [];
        for (let el: Element | null = node; el; el = el.parentElement) {
          ancestors.push([el.classList[0] || el.tagName, el.scrollWidth, el.clientWidth, getComputedStyle(el).overflowX]);
        }
        const root = document.scrollingElement!;
        return { ancestors, before: getComputedStyle(node, '::before').width, height: root.scrollHeight,
          scroll: root.scrollWidth, client: root.clientWidth };
      });
      console.log(JSON.stringify(sizes));
      expect(sizes.height).toBeGreaterThan(1800);
      expect(sizes.scroll).toBeLessThanOrEqual(sizes.client);
      if (!top) await page.screenshot({ path: info.outputPath(`band-${width}.png`) });
    }
  });
}

for (const scenario of ['design-document-composed', 'design-document-legacy', 'compact-alert-dashboard', 'daily-pulse-v2']) {
const fixture = JSON.parse(readFileSync(resolve(`src/lib/rich-scenarios/scenarios/${scenario}.json`), 'utf8'));
for (const width of [390, 1440]) {
  test(`real standalone ${scenario} continuous canvas and styling at ${width}`, async ({ page }) => {
    await openCanvas(page, width, fixture);
    const viewer = page.getByTestId('rich-deliverable');
    const chrome = page.getByTestId('document-toolbar');
    for (const theme of ['light', 'dark'] as const) {
      await page.evaluate(() => window.scrollTo(0, 0));
      await selectViewerTheme(viewer, theme);
      await expect(viewer).toHaveAttribute('data-viewer-theme', theme);
      const box = await viewer.boundingBox();
      expect(box!.x).toBe(0);
      expect(box!.y).toBe(0);
      expect(box!.width).toBe(width);
      expect(box!.height).toBeGreaterThanOrEqual(900);
      await expect(viewer).toHaveCSS('border-radius', '0px');
      await expect(page.locator('html')).toHaveCSS('background-color', await viewer.evaluate(el => getComputedStyle(el).backgroundColor));
      await expect(page.locator('html')).toHaveCSS('color-scheme', theme);
      expect(await viewer.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
      const body = await viewer.locator('.rich-body').boundingBox();
      if (width === 390) {
        expect(body!.x).toBe(16);
        expect(body!.width).toBe(358);
      }
      for (const heading of await viewer.locator('h1,h2,h3,h4').all()) {
        expect(await heading.evaluate(el => getComputedStyle(el).fontFamily)).toContain('Archivo');
      }
      for (const hero of await viewer.locator('.rich-hero:not(.has-media)').all()) {
        await expect(hero).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
        await expect(hero).toHaveCSS('border-top-width', '0px');
      }
      if (scenario === 'compact-alert-dashboard') {
        await expect(viewer.locator('.rich-lede')).toContainText('Invented exercise after two simulator resets');
        await expect(viewer.locator('.rich-section-header h3').first()).toHaveCSS('text-transform', 'none');
        for (const metric of await viewer.locator('.rich-metric').all()) {
          expect((await metric.boundingBox())!.height).toBeLessThan(130);
          await expect(metric).toHaveCSS('box-shadow', 'none');
        }
        if (width === 390) {
          const metrics = await viewer.locator('.rich-metric').all();
          expect((await metrics[0].boundingBox())!.y).toBe((await metrics[1].boundingBox())!.y);
        }
      }
      await page.evaluate(() => document.fonts.ready);
      await page.screenshot({ path: `/tmp/rich-${scenario}-${theme}-${width}.png`, fullPage: true });
      await page.evaluate(() => window.scrollTo(0, 600));
      // Phones tuck the floating toolbar away while reading down; wider screens keep it on screen.
      if (width === 390) await expect(chrome).toHaveAttribute('data-hidden', 'true');
      else await expect.poll(async () => (await chrome.boundingBox())!.y).toBeGreaterThanOrEqual(0);
    }
  });
}
}

test('full view fills viewport and its floating toolbar stays on screen without changing embedded frame', async ({ page }) => {
  await page.goto('/rich-deliverable-fixture?scenario=design-document-composed&surface=embedded');
  const embedded = page.getByTestId('rich-deliverable');
  const border = await embedded.evaluate(el => getComputedStyle(el).borderTopWidth);
  await embedded.getByRole('button', { name: 'Open full view' }).click();
  const full = page.getByTestId('rich-deliverable-full-view');
  const panel = full.locator('.rich-full-panel');
  expect((await panel.boundingBox())!.width).toBe(page.viewportSize()!.width);
  await full.evaluate(el => { el.scrollTop = 600; });
  await expect.poll(async () => (await full.getByTestId('document-toolbar').boundingBox())!.y).toBeGreaterThanOrEqual(0);
  await page.keyboard.press('Escape');
  await expect(full).toHaveCount(0);
  await expect(embedded).toHaveCSS('border-top-width', border);
});
