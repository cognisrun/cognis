import { execFileSync } from 'node:child_process';
import { expect, test, type Locator, type Page } from '@playwright/test';
import { installLibraryFixture, installLibraryRoutes, libraryCatalog } from './library-fixture';

// The installed app never zooms as a page; zoomable canvases (family tree, map, custom views
// that use cognis.zoomable) take pinch, double tap and drag inside their own area. Chromium gets
// real two-finger pinches through CDP touch input, which drives the browser's own pinch-zoom;
// Playwright has no multi-touch for WebKit, so there it checks taps and the installed-mode setup.

/** Pretend to be the Home Screen app before any page script runs (app.html reads it in <head>). */
async function installed(page: Page) {
  await page.addInitScript(() => {
    const native = window.matchMedia.bind(window);
    window.matchMedia = (query: string) => /display-mode:\s*standalone/.test(query) ? native('(min-width: 0px)') : native(query);
    Object.defineProperty(Navigator.prototype, 'standalone', { configurable: true, get: () => true });
  });
}

/** A real two-finger pinch (Chromium): fingers spread from `from` to `to` px around the point. */
async function pinch(page: Page, x: number, y: number, from = 40, to = 160) {
  const cdp = await page.context().newCDPSession(page);
  const fingers = (distance: number) => [{ x: x - distance / 2, y, id: 0 }, { x: x + distance / 2, y, id: 1 }];
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: fingers(from) });
  for (let step = 1; step <= 12; step++) {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: fingers(from + (to - from) * step / 12) });
  }
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await cdp.detach();
}

async function doubleTap(page: Page, x: number, y: number) {
  await page.touchscreen.tap(x, y);
  await page.waitForTimeout(80);
  await page.touchscreen.tap(x, y);
}

const pageScale = (page: Page) => page.evaluate(() => window.visualViewport?.scale ?? 1);
const center = async (locator: Locator) => {
  const box = (await locator.boundingBox())!;
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
};

// --- The app: family tree and map in the Library reader -------------------------------------

const people = Array.from({ length: 40 }, (_, i) => ({ id: `p${i}`, name: `Person ${i}` }));
const parents = people.slice(1).map(({ id }, i) => ({ child: id, parent: `p${Math.floor(i / 2)}` }));

async function openDocument(page: Page) {
  await installLibraryFixture(page);
  const id = 'chat-flow-review';
  await installLibraryRoutes(page, [{ ...libraryCatalog[0], id, lineage_id: id }]);
  await page.route(`**/api/v1/library/deliverables/${id}/content`, route => route.fulfill({ json: {
    deliverable_id: id, title: 'Family', format: 'rich', status: 'delivered', lineage_id: id,
    revision: 1, version: 1, latest_deliverable_id: id, latest_revision: 1, revision_count: 1, is_latest: true,
    content: 'Family', rich_payload: { title: 'Family', blocks: [
      { type: 'markdown', content: 'Some text above the tree that a finger can pinch.' },
      { type: 'family_tree', people, parents, home: [{ id: 'p3' }], partners: [], ancestors: 2, descendants: 2, height: 420 },
      { type: 'map', title: 'Places', height: 320, points: [
        { id: 'a', lat: 49.2, lon: 16.6, label: 'Brno' }, { id: 'b', lat: 50.08, lon: 14.43, label: 'Praha' },
      ] },
    ] },
  } }));
  await page.goto(`/library/deliverable/${id}`);
  await expect(page.locator('.tree-card.focus')).toBeVisible();
  await expect(page.locator('.leaflet-container')).toBeVisible();
}

const treeScale = (page: Page) => page.locator('.tree-canvas').evaluate(el => new DOMMatrix(getComputedStyle(el).transform).a);
// Distance between the two places on screen: it grows when the map zooms in.
const mapZoom = (page: Page) => page.locator('.leaflet-container').evaluate(el => {
  const markers = [...el.querySelectorAll('.leaflet-marker-icon')].map(marker => marker.getBoundingClientRect());
  return markers.length === 2 ? Math.hypot(markers[0].x - markers[1].x, markers[0].y - markers[1].y) : 0;
});

test('installed app: the page cannot zoom, history swipes are off and tabs are untouched', async ({ page }) => {
  await installed(page);
  await openDocument(page);
  const root = await page.evaluate(() => ({
    mode: document.documentElement.dataset.displayMode,
    viewport: document.querySelector('meta[name="viewport"]')!.getAttribute('content'),
    touchAction: getComputedStyle(document.documentElement).touchAction,
    overscroll: getComputedStyle(document.documentElement).overscrollBehaviorX,
  }));
  expect(root).toEqual({
    mode: 'standalone',
    viewport: 'width=device-width, height=device-height, initial-scale=1.0, maximum-scale=1, user-scalable=no',
    touchAction: 'pan-x pan-y',
    overscroll: 'none',
  });
});

test('browser tab: the page keeps its normal zoom setup', async ({ page }) => {
  await openDocument(page);
  expect(await page.evaluate(() => ({
    mode: document.documentElement.dataset.displayMode ?? null,
    viewport: document.querySelector('meta[name="viewport"]')!.getAttribute('content'),
    touchAction: getComputedStyle(document.documentElement).touchAction,
  }))).toEqual({ mode: null, viewport: 'width=device-width, height=device-height, initial-scale=1.0', touchAction: 'auto' });
});

test('installed app: a pinch on page content leaves the page at scale 1', async ({ page, browserName }) => {
  test.skip(browserName !== 'chromium', 'Playwright has no multi-touch input for WebKit');
  await installed(page);
  await openDocument(page);
  const text = page.getByText('Some text above the tree');
  const point = await center(text);
  await pinch(page, point.x, point.y);
  await page.waitForTimeout(300);
  expect(await pageScale(page)).toBe(1);
});

test('browser tab: the same pinch on page content still zooms the page', async ({ page, browserName }) => {
  test.skip(browserName !== 'chromium', 'Playwright has no multi-touch input for WebKit');
  await openDocument(page);
  const point = await center(page.getByText('Some text above the tree'));
  await pinch(page, point.x, point.y);
  await expect.poll(() => pageScale(page)).toBeGreaterThan(1.2);
});

for (const mode of ['installed', 'tab'] as const) {
  test(`${mode}: a pinch inside the family tree zooms the tree, not the page`, async ({ page, browserName }) => {
    test.skip(browserName !== 'chromium', 'Playwright has no multi-touch input for WebKit');
    if (mode === 'installed') await installed(page);
    await openDocument(page);
    const viewport = page.locator('.tree-viewport');
    await viewport.scrollIntoViewIfNeeded();
    const before = await treeScale(page);
    const scrollBefore = await page.evaluate(() => document.querySelector('.resource-reader')?.scrollTop ?? 0);
    const box = (await viewport.boundingBox())!;
    await pinch(page, box.x + box.width / 2, box.y + box.height - 60, 30, 110);
    await expect.poll(() => treeScale(page)).toBeGreaterThan(before * 1.5);
    expect(await pageScale(page)).toBe(1);
    expect(await page.evaluate(() => document.querySelector('.resource-reader')?.scrollTop ?? 0)).toBe(scrollBefore);
  });

  test(`${mode}: a pinch inside the map zooms the map, not the page`, async ({ page, browserName }) => {
    test.skip(browserName !== 'chromium', 'Playwright has no multi-touch input for WebKit');
    if (mode === 'installed') await installed(page);
    await openDocument(page);
    const map = page.locator('.leaflet-container');
    await map.scrollIntoViewIfNeeded();
    await expect.poll(() => mapZoom(page)).toBeGreaterThan(0);
    const before = await mapZoom(page);
    const point = await center(map);
    await pinch(page, point.x, point.y, 30, 200);
    await expect.poll(() => mapZoom(page)).toBeGreaterThan(before);
    expect(await pageScale(page)).toBe(1);
  });
}

test('installed app: a double tap on the tree background zooms the tree only', async ({ page }) => {
  await installed(page);
  await openDocument(page);
  const viewport = page.locator('.tree-viewport');
  await viewport.scrollIntoViewIfNeeded();
  const before = await treeScale(page);
  const box = (await viewport.boundingBox())!;
  // The lower left corner of the canvas holds no card or control.
  await doubleTap(page, box.x + 20, box.y + box.height - 20);
  await expect.poll(() => treeScale(page)).toBeGreaterThan(before * 1.5);
  expect(await pageScale(page)).toBe(1);
});

test('installed app: a double tap inside the map zooms the map only', async ({ page, browserName }) => {
  // Leaflet ignores clicks reported as mouse clicks, and WebKit's emulated taps report them so.
  test.skip(browserName !== 'chromium', 'Emulated WebKit taps click with pointerType mouse');
  await installed(page);
  await openDocument(page);
  const map = page.locator('.leaflet-container');
  await map.scrollIntoViewIfNeeded();
  await expect.poll(() => mapZoom(page)).toBeGreaterThan(0);
  const before = await mapZoom(page);
  const point = await center(map);
  await doubleTap(page, point.x + 40, point.y + 40);
  await expect.poll(() => mapZoom(page)).toBeGreaterThan(before);
  expect(await pageScale(page)).toBe(1);
});

// --- A custom view that uses cognis.zoomable -------------------------------------------------

const exportScript = String.raw`
import json
from cognis.rendering.custom_frame import CUSTOM_FRAME_CHANNEL, CUSTOM_FRAME_CSP, CUSTOM_FRAME_HTML

print(json.dumps({"html": CUSTOM_FRAME_HTML, "csp": CUSTOM_FRAME_CSP, "channel": CUSTOM_FRAME_CHANNEL}))
`;
const frame: { html: string; csp: string; channel: string } = JSON.parse(
  execFileSync('uv', ['run', '--no-sync', 'python', '-c', exportScript], { cwd: '..', encoding: 'utf8' }),
);

// An inline SVG, as a flavour wheel or chart would be.
const wheelView = `<style>html,body{margin:0}#box{width:300px;height:300px;overflow:hidden;margin:10px}
#wheel{display:block;width:300px;height:300px}</style>
<div id="box"><svg id="wheel" viewBox="0 0 100 100"><circle cx="50" cy="50" r="50" fill="#c33"/></svg></div><button id="plus">+</button>
<script>
const wheel = document.getElementById('wheel');
let clicks = 0;
wheel.addEventListener('click', () => { document.body.dataset.clicks = String(++clicks); });
const zoom = cognis.zoomable(wheel, { max: 5, onChange: view => { document.body.dataset.scale = String(view.scale); } });
document.getElementById('plus').onclick = () => zoom.zoomBy(1.5);
</script>`;

async function openView(page: Page) {
  await page.route('http://probe.test/shell', route => route.fulfill({
    contentType: 'text/html', headers: { 'content-security-policy': frame.csp }, body: frame.html,
  }));
  await page.route('http://probe.test/', route => route.fulfill({
    contentType: 'text/html',
    body: `<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="margin:0"><p style="margin:16px">Text above the view</p>
<iframe id="f" sandbox="allow-scripts" src="/shell" style="display:block;border:0;width:340px;height:380px"></iframe>
<div style="height:2000px"></div>
<script>
const frame = document.getElementById('f');
addEventListener('message', event => {
  if (event.source !== frame.contentWindow || !event.data || event.data.type !== 'ready') return;
  frame.contentWindow.postMessage({
    channel: ${JSON.stringify(frame.channel)}, instance: 'probe', type: 'init', source: ${JSON.stringify(wheelView).replace(/</g, '\\u003c')},
    libraries: [], actions: {}, state: { data: null, params: {}, status: 'ready', error: null, can_act: false },
    theme: { mode: 'light', tokens: {}, series: [] },
  }, '*');
});
</script></body></html>`,
  }));
  await page.goto('http://probe.test/');
  const view = page.frameLocator('#f').frameLocator('iframe');
  await expect(view.locator('body')).toHaveAttribute('data-scale', '1');
  return view;
}

test('custom view: a pinch zooms the zoomable element, not the page', async ({ page, browserName }) => {
  test.skip(browserName !== 'chromium', 'Playwright has no multi-touch input for WebKit');
  const view = await openView(page);
  const point = await center(view.locator('#wheel'));
  await pinch(page, point.x, point.y, 40, 140);
  await expect.poll(async () => Number(await view.locator('body').getAttribute('data-scale'))).toBeGreaterThan(2);
  // The SVG is drawn larger, not just reported as zoomed.
  expect((await view.locator('#wheel').boundingBox())!.width).toBeGreaterThan(600);
  expect(await pageScale(page)).toBe(1);
  expect(await page.evaluate(() => scrollY)).toBe(0);
  // Neither finger of the pinch clicks.
  expect(await view.locator('body').getAttribute('data-clicks')).toBeNull();
});

test('custom view: a double tap zooms in and the second tap does not click', async ({ page }) => {
  const view = await openView(page);
  const point = await center(view.locator('#wheel'));
  await doubleTap(page, point.x, point.y);
  await expect(view.locator('body')).toHaveAttribute('data-scale', '2');
  await expect(view.locator('body')).toHaveAttribute('data-clicks', '1');
  expect(await pageScale(page)).toBe(1);
});

test('custom view: at scale 1 one finger still scrolls the page; zoomed in it pans the element', async ({ page, browserName }) => {
  test.skip(browserName !== 'chromium', 'Playwright has no touch drag input for WebKit');
  const view = await openView(page);
  const point = await center(view.locator('#wheel'));
  const drag = async (dy: number) => {
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: point.x, y: point.y, id: 0 }] });
    for (let step = 1; step <= 10; step++) {
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: point.x, y: point.y + dy * step / 10, id: 0 }] });
    }
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await cdp.detach();
  };
  await drag(-120);
  await expect.poll(() => page.evaluate(() => scrollY)).toBeGreaterThan(40);
  // Let the fling settle before going back to the top.
  await page.waitForTimeout(1500);
  await page.evaluate(() => scrollTo(0, 0));
  await view.locator('#plus').click();
  await expect(view.locator('body')).toHaveAttribute('data-scale', '1.5');
  const transform = () => view.locator('#wheel').evaluate(el => (el as SVGSVGElement).style.transform);
  const zoomed = await transform();
  await drag(-80);
  await expect.poll(transform).not.toBe(zoomed);
  expect(await page.evaluate(() => scrollY)).toBe(0);
});

test('custom view: a bordered SVG in a scaled container pans exactly to its edges', async ({ page, browserName }) => {
  test.skip(browserName !== 'chromium', 'Geometry only');
  const view = await openView(page);
  const result = await view.locator('body').evaluate(body => {
    body.insertAdjacentHTML('afterbegin', `<div style="transform: scaleX(.5); transform-origin: 0 0">
      <div style="width:300px;height:300px;overflow:hidden">
        <svg id="bordered" viewBox="0 0 10 10" style="display:block;width:280px;height:280px;border:10px solid #000"></svg>
      </div></div>`);
    type Zoom = { zoomTo(scale: number): void; panBy(dx: number, dy: number): void; x: number; y: number };
    const zoom = (window as unknown as { cognis: { zoomable(element: Element): Zoom } }).cognis.zoomable(document.getElementById('bordered')!);
    (window as unknown as { borderedZoom: Zoom }).borderedZoom = zoom;
    zoom.zoomTo(2);
    zoom.panBy(-10000, -10000);
    const far = { x: zoom.x, y: zoom.y };
    zoom.panBy(10000, 10000);
    return far;
  });
  // A 300 px border box at 2x in a 300 px box: the far edge is at -300 on both axes, whatever
  // the ancestor's scale on one axis.
  expect(result).toEqual({ x: -300, y: -300 });

  // A vertical mouse drag moves the content as far as the pointer on the unscaled axis.
  const box = (await view.locator('#bordered').boundingBox())!;
  await page.mouse.move(box.x + 50, box.y + 50);
  await page.mouse.down();
  await page.mouse.move(box.x + 50, box.y + 20, { steps: 5 });
  await page.mouse.up();
  expect(await view.locator('body').evaluate(() => {
    const zoom = (window as unknown as { borderedZoom: { x: number; y: number } }).borderedZoom;
    return { x: zoom.x, y: zoom.y };
  })).toEqual({ x: 0, y: -30 });
});

test('custom view: Ctrl + wheel zooms the element, not the page', async ({ page, browserName }) => {
  test.skip(browserName !== 'chromium', 'WebKit on a phone has no mouse wheel');
  const view = await openView(page);
  const point = await center(view.locator('#wheel'));
  await page.mouse.move(point.x, point.y);
  await page.keyboard.down('Control');
  await page.mouse.wheel(0, -100);
  await page.keyboard.up('Control');
  await expect.poll(async () => Number(await view.locator('body').getAttribute('data-scale'))).toBeGreaterThan(1.2);
  expect(await pageScale(page)).toBe(1);
});
