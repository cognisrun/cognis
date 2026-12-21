import { expect, test, type Page } from '@playwright/test';

// One 1x1 PNG for every tile request; the map must never ask any other origin.
const TILE = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==', 'base64');

async function open(page: Page, search = '') {
  const foreign: string[] = [];
  const tiles: string[] = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (!['http:', 'https:'].includes(url.protocol)) return;
    if (url.origin !== 'http://127.0.0.1:6131') foreign.push(url.origin);
  });
  await page.route('**/map-tiles/**', route => {
    tiles.push(new URL(route.request().url()).pathname);
    return route.fulfill({ status: 200, contentType: 'image/png', body: TILE });
  });
  await page.goto(`/e2e/fixtures/rich-map/index.html${search}`);
  const map = page.locator('[data-rich-block-type="map"]');
  // The first load compiles the dev bundle.
  await expect(search ? map.locator('.leaflet-tile').first() : map.locator('.rich-map-cluster').first())
    .toBeVisible({ timeout: 60_000 });
  return { map, foreign, tiles };
}

const mobile = (page: Page) => (page.viewportSize()?.width ?? 1440) < 768;

test('draws clustered points from document data with tiles only from Cognis', async ({ page }) => {
  const { map, foreign, tiles } = await open(page);
  // 306 located points of 308 rows; two have no coordinates.
  await expect(map.locator('.map-footer')).toContainText('306 points');
  await expect(map.locator('.map-footer')).toContainText('2 places without coordinates');
  // Clusters of the old and new zoom coexist while the fit animates; count once it settles.
  await expect.poll(async () => {
    const counts = await map.locator('.rich-map-cluster').allInnerTexts();
    return counts.reduce((sum, count) => sum + Number(count), 0) + await map.locator('.rich-map-marker').count();
  }).toBe(306);
  await expect.poll(() => tiles.length).toBeGreaterThan(0);
  expect(tiles.every(path => /^\/api\/v1\/deliverables\/dlv_c+\/map-tiles\/\d+\/\d+\/\d+\.png$/.test(path))).toBe(true);
  // The initial view fits the data: the map is zoomed in on central Europe, not the world.
  const zoom = Number(await map.locator('.leaflet-tile').first().evaluate(tile => (tile.getAttribute('src') ?? '').split('/').slice(-3)[0]));
  expect(zoom).toBeGreaterThanOrEqual(5);
  await expect(map.getByRole('link', { name: 'OpenStreetMap' })).toHaveAttribute('href', 'https://www.openstreetmap.org/copyright');
  expect(foreign).toEqual([]);
});

test('search finds a place without diacritics, shows it and its link sets the param', async ({ page }) => {
  const { map } = await open(page);
  await map.getByRole('combobox', { name: 'Search places' }).fill('trebic');
  await map.getByRole('option', { name: /Třebíč/ }).click();
  const details = mobile(page) ? page.getByRole('dialog', { name: 'Třebíč' }) : map.getByRole('dialog', { name: 'Třebíč' });
  await expect(details).toBeVisible();
  await expect(details).toContainText('Lived here 1920–1950');
  await expect(map.locator('.rich-map-marker.active')).toBeVisible();
  await details.getByRole('button', { name: 'Open person' }).click();
  await expect.poll(() => page.evaluate(() => (window as unknown as { __mapParams: Record<string, unknown> }).__mapParams.person)).toBe('T1');
});

test('a category filter hides its points', async ({ page }) => {
  const { map } = await open(page);
  await map.getByRole('button', { name: /Marriage/ }).click();
  await expect(map.getByRole('button', { name: /Marriage/ })).toHaveAttribute('aria-pressed', 'false');
  const total = async () => {
    const counts = await map.locator('.rich-map-cluster').allInnerTexts();
    return counts.reduce((sum, count) => sum + Number(count), 0) + await map.locator('.rich-map-marker').count();
  };
  // 100 of the 306 located points are marriages.
  await expect.poll(total).toBe(206);
});

test('add mode opens the add form prefilled with the clicked position', async ({ page }) => {
  const { map } = await open(page);
  const canvas = map.locator('.map-canvas');
  // Outside add mode a click on the map opens nothing.
  const box = (await canvas.boundingBox())!;
  await page.mouse.click(box.x + 30, box.y + box.height - 30);
  await expect(page.getByRole('dialog', { name: 'Add place' })).toHaveCount(0);
  await map.getByRole('button', { name: 'Add place' }).click();
  await expect(map.getByRole('status').filter({ hasText: 'Click the map' })).toBeVisible();
  await page.mouse.click(box.x + 30, box.y + box.height - 30);
  const form = page.getByRole('dialog', { name: 'Add place' });
  await expect(form).toBeVisible();
  const lat = Number(await form.getByLabel('Lat').inputValue());
  const lon = Number(await form.getByLabel('Lon').inputValue());
  expect(lat).toBeGreaterThan(40); expect(lat).toBeLessThan(55);
  expect(lon).toBeGreaterThan(5); expect(lon).toBeLessThan(25);
  expect(String(lat).split('.')[1]?.length ?? 0).toBeLessThanOrEqual(6);
  await form.getByLabel('Label').fill('New cottage');
  await form.getByRole('button', { name: 'Add place' }).click();
  await expect(form).toHaveCount(0);
  await expect.poll(() => page.evaluate(() => (window as unknown as { __mapRuns: { action: string; inputs: Record<string, unknown> }[] }).__mapRuns))
    .toEqual([{ action: 'add_place', inputs: { lat, lon, label: 'New cottage' } }]);
  await expect(map.locator('.map-footer')).toContainText('307 points');
});

test('moving a point prefills the move form and cancelling restores it', async ({ page }) => {
  const { map } = await open(page);
  await map.getByRole('combobox', { name: 'Search places' }).fill('trebic');
  await map.getByRole('option', { name: /Třebíč/ }).click();
  const details = mobile(page) ? page.getByRole('dialog', { name: 'Třebíč' }) : map.getByRole('dialog', { name: 'Třebíč' });
  await details.getByRole('button', { name: 'Move' }).click();
  const pin = map.getByRole('button', { name: 'Move: Třebíč' });
  await expect(pin).toBeVisible();
  const before = (await pin.boundingBox())!;
  if (mobile(page)) {
    // Phones place the point with a tap.
    await page.touchscreen.tap(before.x + 80, before.y + 60);
  } else {
    await page.mouse.move(before.x + before.width / 2, before.y + before.height / 2);
    await page.mouse.down();
    await page.mouse.move(before.x + 80, before.y + 60, { steps: 8 });
    await page.mouse.up();
  }
  const form = page.getByRole('dialog', { name: 'Move place' });
  await expect(form).toBeVisible();
  await expect(form.getByLabel('Id')).toHaveValue('trebic');
  const lat = Number(await form.getByLabel('Lat').inputValue());
  const lon = Number(await form.getByLabel('Lon').inputValue());
  expect(lat).toBeLessThan(49.215);
  expect(lon).toBeGreaterThan(15.882);
  await form.getByRole('button', { name: 'Close' }).click();
  await expect(form).toHaveCount(0);
  await expect(map.getByRole('button', { name: 'Move: Třebíč' })).toHaveCount(0);
  expect(await page.evaluate(() => (window as unknown as { __mapRuns: unknown[] }).__mapRuns)).toEqual([]);
});

test('details use a bottom sheet on phones and a card on wide screens', async ({ page }) => {
  const { map } = await open(page);
  await map.getByRole('combobox', { name: 'Search places' }).fill('Place 12');
  await map.getByRole('option', { name: /^Place 12\b/ }).first().click();
  if (mobile(page)) {
    await expect(page.getByRole('dialog', { name: 'Place 12' })).toBeVisible();
    await expect(map.locator('.map-details-card')).toHaveCount(0);
  } else {
    const card = map.locator('.map-details-card');
    await expect(card).toBeVisible();
    // Escape closes a form opened from the card first, then the card.
    await card.getByRole('button', { name: 'Edit' }).click();
    const form = page.getByRole('dialog', { name: 'Edit place' });
    await expect(form).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(form).toHaveCount(0);
    await expect(card).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(card).toHaveCount(0);
  }
});

// The two-page app fixture: select_param, rich popup, page links and weights.
async function openApp(page: Page, params?: Record<string, unknown>, slow = 0) {
  await page.route('**/map-tiles/**', route => route.fulfill({ status: 200, contentType: 'image/png', body: TILE }));
  const search = (params ? `&params=${encodeURIComponent(JSON.stringify(params))}` : '') + (slow ? `&slow=${slow}` : '');
  await page.goto(`/e2e/fixtures/rich-map/index.html?app=1${search}#places`);
  const map = page.locator('[data-rich-block-type="map"]');
  await expect(map.locator('.rich-map-marker').first()).toBeVisible({ timeout: 60_000 });
  return map;
}
const params = (page: Page) => page.evaluate(() => (window as unknown as { __mapParams: Record<string, unknown> }).__mapParams);
const popupOf = (page: Page, map: ReturnType<Page['locator']>, name: string) =>
  mobile(page) ? page.getByRole('dialog', { name }) : map.getByRole('dialog', { name });
const marker = (map: ReturnType<Page['locator']>, name: string) => map.getByRole('button', { name, exact: true });

test('a marker opens the rich popup and a person row opens the person page in one step', async ({ page }) => {
  const map = await openApp(page);
  await marker(map, 'Praha').click();
  const popup = popupOf(page, map, 'Praha');
  await expect(popup).toBeVisible();
  await expect(popup).toContainText('Hlavní město');
  await expect(popup.locator('dl')).toContainText('Events');
  await expect(popup.locator('dl')).toContainText('12');
  await expect(popup.getByRole('region', { name: 'People' })).toBeVisible();
  const external = popup.getByRole('link', { name: 'Open in maps' });
  await expect(external).toHaveAttribute('href', 'https://www.openstreetmap.org/?mlat=50.087&mlon=14.421');
  await expect(external).toHaveAttribute('target', '_blank');
  await expect.poll(async () => (await params(page)).place).toBe('praha');
  const entries = await page.evaluate(() => history.length);
  await popup.getByRole('button', { name: 'Marie Nováková, 1905–1980' }).click();
  await expect(page.getByText('Person page')).toBeVisible();
  await expect.poll(async () => (await params(page)).person).toBe('P2');
  expect(new URL(page.url()).hash).toBe('#person');
  // The page and the param are one history entry; the sheet or card is gone with the map page.
  expect(await page.evaluate(() => history.length)).toBe(entries + 1);
  await expect(page.getByRole('dialog', { name: 'Praha' })).toHaveCount(0);
  // Back returns to the map with the place still selected and shown.
  await page.goBack();
  await expect(popupOf(page, map, 'Praha')).toBeVisible();
  await expect(map.locator('.rich-map-marker.active')).toHaveCount(1);
  expect((await params(page)).place).toBe('praha');
});

test('a long popup value wraps below its label at full width and is cut at 400 characters', async ({ page }) => {
  const map = await openApp(page, { place: 'praha' });
  const popup = popupOf(page, map, 'Praha');
  await expect(popup).toBeVisible();
  const row = popup.locator('dl > div', { hasText: 'Notes' });
  const label = (await row.locator('dt').boundingBox())!;
  const value = (await row.locator('dd').boundingBox())!;
  const whole = (await row.boundingBox())!;
  expect(value.y).toBeGreaterThanOrEqual(label.y + label.height - 1);
  expect(value.width).toBeGreaterThan(whole.width * 0.95);
  const text = (await row.locator('dd').textContent())!;
  expect(Array.from(text)).toHaveLength(400);
  expect(text.endsWith('…')).toBe(true);
  // A short value stays beside its label.
  const events = popup.locator('dl > div', { hasText: 'Events' });
  const [eventsLabel, eventsValue] = [await events.locator('dt').boundingBox(), await events.locator('dd').boundingBox()];
  expect(Math.abs(eventsLabel!.y - eventsValue!.y)).toBeLessThan(4);
});

test('select_param round trip: a tap sets the param, a value set elsewhere selects and centres', async ({ page }) => {
  const map = await openApp(page);
  await marker(map, 'Brno').click();
  await expect.poll(async () => (await params(page)).place).toBe('brno');
  const choice = page.locator('summary[aria-label^="Place:"]');
  await expect(choice).toHaveAttribute('aria-label', 'Place: brno');
  await expect(popupOf(page, map, 'Brno')).toBeVisible();
  // An empty list shows the authored empty text.
  await expect(popupOf(page, map, 'Brno')).toContainText('Nobody here yet');
  // The phone sheet is modal: closing it clears the selection, the card on wide screens stays.
  if (mobile(page)) {
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog', { name: 'Brno' })).toHaveCount(0);
    await expect.poll(async () => (await params(page)).place).toBe('');
  }
  const previous = mobile(page) ? '' : 'brno';
  // Choosing in the select (outside the map) highlights and centres that place. Phones fold
  // the filters away.
  if (mobile(page)) await page.locator('summary', { hasText: 'Filters' }).click();
  await choice.click();
  await page.getByRole('menuitemradio', { name: 'ostrava' }).click();
  await expect(popupOf(page, map, 'Ostrava')).toBeVisible();
  // The view pans to it (animated): its marker ends in the middle of the map.
  await expect.poll(async () => {
    const frame = (await map.locator('.leaflet-container').boundingBox())!;
    const pin = (await marker(map, 'Ostrava').boundingBox())!;
    return [Math.round(pin.x + pin.width / 2 - frame.x - frame.width / 2), Math.round(pin.y + pin.height / 2 - frame.y - frame.height / 2)]
      .every(offset => Math.abs(offset) <= 3);
  }).toBe(true);
  await expect(marker(map, 'Ostrava').locator('.rich-map-marker')).toHaveClass(/active/);
  // Back restores the previous selection (the param keeps history).
  await page.goBack();
  await expect.poll(async () => (await params(page)).place).toBe(previous);
  await expect(marker(map, 'Ostrava').locator('.rich-map-marker')).not.toHaveClass(/active/);
  if (previous) await expect(marker(map, 'Brno').locator('.rich-map-marker')).toHaveClass(/active/);
});

test('a deep link opens the selected place', async ({ page }) => {
  const map = await openApp(page, { place: 'cheb' });
  const popup = popupOf(page, map, 'Cheb');
  await expect(popup).toBeVisible();
  await expect(popup.getByRole('button', { name: 'Josef Dvořák, 1920–1950' })).toBeVisible();
});

test('weighted markers grow with their weight and clusters sum it', async ({ page }) => {
  const map = await openApp(page);
  const size = async (name: string) => (await marker(map, name).locator('.rich-map-marker').boundingBox())!.width;
  const [praha, ostrava, cheb] = [await size('Praha'), await size('Ostrava'), await size('Cheb')];
  // The area above a 20 px marker grows with the weight, up to 44 px for the heaviest point (12).
  expect(praha).toBeCloseTo(44, 0);
  expect(ostrava).toBeCloseTo(34, 0); // sqrt(400 + 1536 * 6/12)
  expect(cheb).toBeCloseTo(23, 0); // sqrt(400 + 1536 * 1/12)
  // The two places at one spot cluster with their summed weight 3 + 4, not their count.
  await expect(map.locator('.rich-map-cluster', { hasText: /^7$/ })).toBeVisible();
  await expect(map.locator('.rich-map-cluster', { hasText: /^2$/ })).toHaveCount(0);
});

test('the phone sheet closes when a popup link changes the page', async ({ page }) => {
  test.skip(!mobile(page), 'The sheet is the phone presentation.');
  const map = await openApp(page);
  await marker(map, 'Praha').click();
  const sheet = page.getByRole('dialog', { name: 'Praha' });
  await expect(sheet).toBeVisible();
  await sheet.getByRole('button', { name: 'Jan Novák, 1900–1970' }).click();
  await expect(sheet).toHaveCount(0);
  await expect(page.getByText('Person page')).toBeVisible();
  // Nothing modal is left over the page: its content takes a tap.
  await page.getByText('Person page').click();
  await expect(page.locator('[role="dialog"]')).toHaveCount(0);
});

test('a popup action that selects another place moves the selection', async ({ page }) => {
  // The data reloads slowly after the param changes, so the place arrives after the action.
  const map = await openApp(page, undefined, 800);
  await marker(map, 'Praha').click();
  await popupOf(page, map, 'Praha').getByRole('button', { name: 'Nearby place' }).click();
  await expect.poll(async () => (await params(page)).place).toBe('brno');
  await expect(marker(map, 'Brno').locator('.rich-map-marker')).toHaveClass(/active/);
  if (mobile(page)) {
    // The sheet closed for the action stays closed over the newly selected place, also once
    // the reloaded rows are in.
    await page.waitForTimeout(1200);
    await expect(marker(map, 'Brno').locator('.rich-map-marker')).toHaveClass(/active/);
    await expect(page.locator('[role="dialog"]')).toHaveCount(0);
  } else {
    await expect(popupOf(page, map, 'Brno')).toBeVisible();
  }
});

test('the phone sheet closes when its external link opens', async ({ page, context }) => {
  test.skip(!mobile(page), 'The sheet is the phone presentation.');
  await context.route('https://www.openstreetmap.org/**', route => route.fulfill({ status: 200, body: 'map site' }));
  const map = await openApp(page);
  await marker(map, 'Praha').click();
  const sheet = page.getByRole('dialog', { name: 'Praha' });
  const opened = context.waitForEvent('page');
  await sheet.getByRole('link', { name: 'Open in maps' }).click();
  await (await opened).close();
  await expect(sheet).toHaveCount(0);
});

test('clearing the selection elsewhere removes the highlight', async ({ page }) => {
  test.skip(mobile(page), 'The desktop card stays open while the filter changes.');
  const map = await openApp(page);
  await marker(map, 'Brno').click();
  await expect(marker(map, 'Brno').locator('.rich-map-marker')).toHaveClass(/active/);
  await page.locator('summary[aria-label^="Place:"]').click();
  await page.getByRole('menuitemradio').first().click();
  await expect.poll(async () => (await params(page)).place).toBe('');
  await expect(map.locator('.rich-map-marker.active')).toHaveCount(0);
  await expect(map.getByRole('dialog', { name: 'Brno' })).toHaveCount(0);
});

test('an empty map shows the world and takes its first point', async ({ page }) => {
  const { map } = await open(page, '?empty=1');
  await expect(map.locator('.map-footer')).toContainText('0 points');
  await map.getByRole('button', { name: 'Add place' }).click();
  const box = (await map.locator('.map-canvas').boundingBox())!;
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  const form = page.getByRole('dialog', { name: 'Add place' });
  await expect(form).toBeVisible();
  expect(Number.isFinite(Number(await form.getByLabel('Lat').inputValue()))).toBe(true);
  await form.getByRole('button', { name: 'Add place' }).click();
  await expect(map.locator('.map-footer')).toContainText('1 point');
  await expect(map.locator('.rich-map-marker')).toHaveCount(1);
});
