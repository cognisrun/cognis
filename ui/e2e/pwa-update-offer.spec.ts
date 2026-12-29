import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http';
import { existsSync, readFileSync, statSync } from 'node:fs';
import type { AddressInfo } from 'node:net';
import { extname, join, normalize } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, test, type Page } from '@playwright/test';
import { installLibraryRoutes, libraryCatalog } from './library-fixture';
import { ENTRY_ID, installStoreMock } from './store-mock';
import { installTaskCockpitFixture } from './task-cockpit-fixture';
import { longReport } from './fixtures/rich-pages-fixtures';
import { newWorkspaceWindow, serializeWorkspaceWindows } from '../src/lib/dashboard/workspace';

// The real service worker, unlike pwa-update-boundary: an app that stays in use while a build is deployed
// offers the update after a while, and a tap applies it with a window and a draft open. The deploy is the
// same build under another version, which is what the worker and the page compare. The server answers the
// API with the shared fixtures itself: WebKit does not intercept the requests of a page a worker controls.
test.use({ serviceWorkers: 'allow' });
test.setTimeout(120_000);

const BUILD = fileURLToPath(new URL('../build/', import.meta.url));
const OWNER = 'owner@cognis.test';
const DRAFT = 'Half-written reply that stays.';
const TYPES: Record<string, string> = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml', '.webmanifest': 'application/manifest+json', '.woff2': 'font/woff2', '.png': 'image/png' };

let server: Server;
let origin = '';
let deployed: 'old' | 'new' = 'old';

type Match = string | RegExp | ((url: URL) => boolean);
type Handler = (route: unknown, request: unknown) => unknown;
let routes: { match: Match; handler: Handler }[] = [];
const glob = (pattern: string) => new RegExp(`^${pattern.replace(/[.+^${}()|[\]\\?]/g, '\\$&').replace(/\*\*/g, '\0').replace(/\*/g, '[^/]*').replace(/\0/g, '.*')}$`);
const matches = (match: Match, url: string) => (typeof match === 'function' ? match(new URL(url)) : (typeof match === 'string' ? glob(match) : match).test(url));
/** The page as the fixtures use it, with its routes kept for the server. */
const served = (page: Page) => new Proxy(page, { get: (target, key) => {
  if (key === 'route') return async (match: Match, handler: Handler) => { routes.unshift({ match, handler }); };
  const value = Reflect.get(target, key, target);
  return typeof value === 'function' ? value.bind(target) : value;
} });

async function answer(message: IncomingMessage, response: ServerResponse): Promise<void> {
  const chunks: Buffer[] = [];
  for await (const chunk of message) chunks.push(chunk as Buffer);
  const body = Buffer.concat(chunks).toString();
  const url = `${origin}${message.url}`;
  const request = { url: () => url, method: () => message.method, headers: () => message.headers, postData: () => body || null, postDataJSON: () => (body ? JSON.parse(body) : null) };
  let done = false;
  for (const { match, handler } of [...routes]) {
    if (!matches(match, url)) continue;
    const fulfill = async (reply: { json?: unknown; body?: string | Buffer; status?: number; headers?: Record<string, string>; contentType?: string }) => {
      done = true;
      response.writeHead(reply.status ?? 200, { 'content-type': reply.contentType ?? 'application/json', ...reply.headers });
      response.end(reply.json === undefined ? reply.body : JSON.stringify(reply.json));
    };
    const pass = async () => undefined;
    await handler({ request: () => request, fulfill, fallback: pass, continue: pass, abort: async () => { done = true; response.destroy(); } }, request);
    if (done) return;
  }
  response.writeHead(404, { 'content-type': 'application/json' }).end('{}');
}

test.beforeEach(async () => {
  deployed = 'old';
  routes = [];
  const built: string = JSON.parse(readFileSync(join(BUILD, '_app/version.json'), 'utf8')).version;
  const next = String(Number(built) + 1);
  server = createServer((request, response) => {
    const path = decodeURIComponent(new URL(request.url!, 'http://x').pathname);
    if (path.startsWith('/api/')) { void answer(request, response); return; }
    let file = normalize(join(BUILD, path));
    if (!file.startsWith(normalize(BUILD)) || !existsSync(file) || statSync(file).isDirectory()) {
      if (extname(path)) { response.writeHead(404).end(); return; }
      file = join(BUILD, 'index.html');
    }
    const type = TYPES[extname(file)] ?? 'application/octet-stream';
    let body: Buffer | string = readFileSync(file);
    if (deployed === 'new' && /javascript|json|html/.test(type)) body = body.toString().replaceAll(built, next);
    response.writeHead(200, { 'content-type': type, 'cache-control': 'no-cache' }).end(body);
  });
  await new Promise<void>((resolve) => { server.listen(0, '127.0.0.1', resolve); });
  origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
});
test.afterEach(async () => { server.closeAllConnections(); await new Promise((resolve) => { server.close(resolve); }); });

async function install(real: Page) {
  const page = served(real);
  await installTaskCockpitFixture(page, { dashboardWorkspaceWindows: true, dashboardConversation: true });
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { email: OWNER, name: 'Owner', role: 'user' } }));
  await page.routeWebSocket('**/api/ws', (socket) => {
    socket.send(JSON.stringify({ type: 'authenticated' }));
    socket.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') socket.send(JSON.stringify({ type: 'pong' })); });
  });
  await installStoreMock(page, { entry: true });
  await installLibraryRoutes(page, [...libraryCatalog, { ...libraryCatalog[0], id: ENTRY_ID, title: 'Journal', format: 'rich', lineage_id: ENTRY_ID, revision: 1 }]);
  await page.route(`**/api/v1/library/deliverables/${ENTRY_ID}/content`, (route) => route.fulfill({ json: {
    deliverable_id: ENTRY_ID, title: 'Journal', format: 'rich', status: 'delivered', lineage_id: ENTRY_ID, revision: 1, version: 1,
    latest_deliverable_id: ENTRY_ID, latest_revision: 1, revision_count: 1, is_latest: true, content: 'Journal', rich_payload: { version: 1, ...longReport },
  } }));
}

const controllerVersion = (page: Page) => page.evaluate(() => new Promise<string | null>((resolve) => {
  const worker = navigator.serviceWorker.controller;
  if (!worker) { resolve(null); return; }
  const channel = new MessageChannel();
  channel.port1.onmessage = (event) => resolve(event.data.version);
  worker.postMessage({ type: 'GET_VERSION' }, [channel.port2]);
}));
const composer = (page: Page) => page.getByRole('textbox', { name: 'Chat message', exact: true });

test('a deployed build is offered while the app stays in use; a tap applies it and keeps the window and the draft', async ({ page }, info) => {
  const phone = info.project.name.includes('phone');
  await page.clock.install();
  await install(page);
  // The first visit installs the worker; it controls the page from the next load on.
  await page.goto(`${origin}/chat/conv-task-chat`);
  await page.evaluate(() => navigator.serviceWorker.ready.then(() => undefined));
  await page.reload();
  await expect.poll(() => controllerVersion(page)).not.toBeNull();
  const before = await controllerVersion(page);

  await composer(page).fill(DRAFT);
  await expect.poll(() => page.evaluate((text) => Object.keys(localStorage).some((key) => key.includes('cognis-chat-draft:') && localStorage.getItem(key)?.includes(text)), DRAFT)).toBe(true);
  if (phone) {
    // Opened from the dashboard, as a person does: the dock stays under the document.
    await page.goto(`${origin}/`);
    await expect(page.getByTestId('phone-dock-bar')).toBeVisible();
    await page.evaluate((href) => { const link = document.createElement('a'); link.href = href; document.body.append(link); link.click(); link.remove(); }, `/d/${ENTRY_ID}`);
    await expect(page).toHaveURL(new RegExp(`/d/${ENTRY_ID}`));
    await expect(page.getByTestId('phone-dock-bar')).toBeVisible();
    await expect(page.getByTestId('rich-deliverable-full-view')).toBeVisible();
  } else {
    const journal = newWorkspaceWindow({ kind: 'deliverable', entityId: ENTRY_ID, title: 'Journal', canonicalHref: `/d/${ENTRY_ID}` }, { x: 40, y: 60, width: 620, height: 480 }, 2, 2);
    await page.evaluate(([key, value]) => localStorage.setItem(key, value), [`cognis.dashboard.workspace.v1:${encodeURIComponent(OWNER)}`, serializeWorkspaceWindows([{ ...journal, minimized: false }])] as const);
    await page.goto(`${origin}/`);
    await expect(page.getByTestId(`workspace-window-deliverable:${ENTRY_ID}`)).toBeVisible();
  }
  const place = page.url();
  // In use: the boundary of the page load is over.
  await page.getByText('Readable report text').first().click();

  deployed = 'new';
  await page.evaluate(async () => { await (await navigator.serviceWorker.getRegistration())!.update(); });
  await expect.poll(() => page.evaluate(async () => Boolean((await navigator.serviceWorker.getRegistration())?.waiting)), { timeout: 30_000 }).toBe(true);
  const offer = page.getByTestId('update-offer');
  await expect(offer).toHaveCount(0);

  // Ten more minutes of work: an interaction every minute, so the page never idles into the update by itself.
  for (let minute = 0; minute < 11; minute += 1) {
    await page.clock.fastForward(60_000);
    await page.evaluate(() => window.dispatchEvent(new Event('pointerdown')));
  }
  await expect(offer).toBeVisible();
  expect(await controllerVersion(page)).toBe(before);
  const button = offer.getByRole('button', { name: 'Reload' });
  if (phone) expect((await button.boundingBox())!.height).toBeGreaterThan(43.9);
  if (!phone) await expect(page.getByTestId(`workspace-window-deliverable:${ENTRY_ID}`)).toBeInViewport();
  const box = (await offer.locator('.capsule').boundingBox())!;
  if (phone) await expect.poll(async () => { const at = (await offer.locator('.capsule').boundingBox())!; return at.y + at.height <= (await page.getByTestId('phone-dock-bar').boundingBox())!.y; }).toBe(true);
  expect(box.y).toBeGreaterThan(300);
  // The jump of the clock dropped the live connection for a moment.
  // The skipped minutes look like a lost connection for a moment; the picture waits for it, the test does not depend on it.
  await page.getByText(/not responding/).waitFor({ state: 'hidden', timeout: 30_000 }).catch(() => undefined);
  await page.screenshot({ path: info.outputPath('offer.png') });

  await page.evaluate(() => { (window as unknown as { __old: boolean }).__old = true; });
  if (phone) await button.tap(); else await button.click();
  await expect.poll(() => page.evaluate(() => (window as unknown as { __old?: boolean }).__old ?? false).catch(() => true), { timeout: 30_000 }).toBe(false);
  await expect.poll(() => controllerVersion(page).catch(() => null)).not.toBeNull();
  expect(await controllerVersion(page)).not.toBe(before);
  expect(page.url()).toBe(place);
  if (phone) await expect(page.getByTestId('rich-deliverable-full-view')).toBeVisible();
  else await expect(page.getByTestId(`workspace-window-deliverable:${ENTRY_ID}`)).toBeVisible();
  await page.screenshot({ path: info.outputPath('after.png') });
  await page.goto(`${origin}/chat/conv-task-chat`);
  await expect(composer(page)).toHaveValue(DRAFT);
  await expect(offer).toHaveCount(0);
});
