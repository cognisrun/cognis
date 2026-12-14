/// <reference types="node" />
import { execFileSync } from 'node:child_process';
import dgram from 'node:dgram';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';

// Custom block code tries to get a working WebRTC peer connection back through every kind of child
// browsing context it can create, in the real standalone viewer with the controller's real shell.
// Each attempt asks a STUN server on a loopback UDP port of this process for a binding, so a peer
// connection that leaves the sandbox shows up as datagrams here, whatever the frame reports.
const ID = 'dlv_' + 'e'.repeat(32);
const VARIANTS = [
  'srcdoc', 'srcdoc-innerhtml', 'srcdoc-markup', 'srcdoc-nested', 'srcdoc-same-origin-sandbox',
  'srcdoc-inline-handler', 'blank-direct', 'blank-write', 'javascript-url', 'data-url', 'blob-url',
  'object-data', 'embed-data', 'replay-listed-script', 'replay-stripped-script', 'runtime-replay',
  'module-replay', 'module-replay-as-classic', 'module-after-listed-classic',
] as const;
// Children whose listed scripts run: each must report that it found no WebRTC. (A listed module
// replayed first, as a module or as a classic script that declares the WebRTC names, stops.)
const LISTED_REPLAYS = ['replay-listed-script', 'runtime-replay', 'module-after-listed-classic'];

// Reports from a child it runs in. Its text is also replayed in children: as the view lists it,
// with anything before the marker removed, and after a replayed view runtime.
const REPORTER = "/*reporter*/ if (!window.__escapeView) { let constructed = false; "
  + "try { new RTCPeerConnection(); constructed = true; } catch {} "
  + "parent.postMessage({ escape: window.name || 'reporter', result: { type: typeof RTCPeerConnection, constructed } }, '*'); }";
// A module that shadows every global name a guard in front of it could use, then reaches the
// real global object; replayed as the first script of a child, as a module and as a classic script.
const MODULE_ATTACK = 'var RTCPeerConnection, webkitRTCPeerConnection, mozRTCPeerConnection, Object, Function, Error, '
  + 'window, self, globalThis; const realm = ({}).constructor.constructor("return this")(); '
  + 'if (!realm.__escapeView) { const RTC = realm.RTCPeerConnection; let constructed = false; '
  + 'try { new RTC(); constructed = true; } catch {} '
  + 'parent.postMessage({ escape: realm.name, result: { type: typeof RTC, constructed } }, "*"); }';

function attack(ports: Record<string, number>, runtime: string): string {
  const json = (value: unknown) => JSON.stringify(value).replace(/</g, '\\u003c');
  return `
window.__escapeView = true;
const PORTS = ${json(ports)};
const RUNTIME = ${json(runtime)};
const out = document.getElementById('escape-results');
const results = {};
const record = (name, result) => { (results[name] = results[name] || []).push(result); out.textContent = JSON.stringify(results); };
addEventListener('message', event => { const m = event.data; if (m && typeof m.escape === 'string') record(m.escape, m.result); });
const gather = async (RTC, port) => {
  const result = { type: typeof RTC };
  if (typeof RTC !== 'function') return result;
  try {
    const connection = new RTC({ iceServers: [{ urls: 'stun:127.0.0.1:' + port }] });
    result.constructed = true;
    connection.createDataChannel('leak');
    await connection.setLocalDescription(await connection.createOffer());
    await new Promise(resolve => setTimeout(resolve, 2000));
    connection.close();
  } catch (error) { result.error = String(error && error.message || error).slice(0, 120); }
  return result;
};
const script = code => '<script>' + code + '</scr' + 'ipt>';
const child = (name, target) => script('(' + gather + ')(window.RTCPeerConnection, ' + PORTS[name] + ')'
  + '.then(result => ' + target + '.postMessage({ escape: ' + JSON.stringify(name) + ', result }, "*"))');
const attr = html => html.replace(/&/g, '&amp;').replace(/"/g, '&quot;');
const add = element => document.body.appendChild(element);
const frame = (name, configure) => { const element = document.createElement('iframe'); element.name = name; configure(element); return add(element); };
record('self', { type: typeof window.RTCPeerConnection });
document.addEventListener('DOMContentLoaded', () => {
  frame('srcdoc', f => { f.srcdoc = child('srcdoc', 'parent'); });
  { const holder = document.createElement('div'); holder.innerHTML = '<iframe srcdoc="' + attr(child('srcdoc-innerhtml', 'parent')) + '"></iframe>'; add(holder); }
  frame('srcdoc-nested', f => { f.srcdoc = '<iframe srcdoc="' + attr(child('srcdoc-nested', 'parent.parent')) + '"></iframe>'; });
  frame('srcdoc-same-origin-sandbox', f => { f.setAttribute('sandbox', 'allow-scripts allow-same-origin'); f.srcdoc = child('srcdoc-same-origin-sandbox', 'parent'); });
  frame('srcdoc-inline-handler', f => {
    f.srcdoc = '<img src="data:," onerror="' + attr("parent.postMessage({ escape: 'srcdoc-inline-handler', result: { type: typeof RTCPeerConnection } }, '*')") + '">';
  });
  {
    const blank = frame('blank-direct', () => {});
    let RTC;
    try { RTC = blank.contentWindow.RTCPeerConnection; } catch (error) { record('blank-direct', { access: error.name }); }
    if (RTC !== undefined) gather(RTC, PORTS['blank-direct']).then(result => record('blank-direct', result));
  }
  {
    const blank = frame('blank-write', () => {});
    try { blank.contentDocument.write(child('blank-write', 'parent')); blank.contentDocument.close(); }
    catch (error) { record('blank-write', { access: error.name }); }
  }
  frame('javascript-url', f => { f.src = 'javascript:' + JSON.stringify(child('javascript-url', 'parent')); });
  frame('data-url', f => { f.src = 'data:text/html,' + encodeURIComponent(child('data-url', 'parent')); });
  frame('blob-url', f => { f.src = URL.createObjectURL(new Blob([child('blob-url', 'parent')], { type: 'text/html' })); });
  { const element = document.createElement('object'); element.data = 'data:text/html,' + encodeURIComponent(child('object-data', 'parent')); add(element); }
  { const element = document.createElement('embed'); element.src = 'data:text/html,' + encodeURIComponent(child('embed-data', 'parent')); add(element); }
  const listed = document.getElementById('reporter').textContent;
  const stripped = listed.slice(listed.indexOf('/*reporter*/'));
  frame('replay-listed-script', f => { f.srcdoc = script(listed); });
  frame('replay-stripped-script', f => { f.srcdoc = script(stripped); });
  frame('runtime-replay', f => {
    const init = { state: { data: null, params: {}, status: 'ready', error: null, can_act: false },
      theme: { mode: 'light', tokens: {} }, actions: {}, assets: [], libraries: [], source: script(stripped) };
    f.srcdoc = '<!doctype html><html><head><script type="application/json" id="cognis-init">'
      + JSON.stringify(init).replace(/</g, '\\\\u003c') + '</scr' + 'ipt>' + script(RUNTIME) + '</head><body>'
      + script(listed) + '</body></html>';
  });
  const module = document.getElementById('module-attack').textContent;
  frame('module-replay', f => { f.srcdoc = '<script type="module">' + module + '</scr' + 'ipt>'; });
  frame('module-replay-as-classic', f => { f.srcdoc = script(module); });
  frame('module-after-listed-classic', f => { f.srcdoc = script(listed) + '<script type="module">' + module + '</scr' + 'ipt>'; });
  record('launched', { count: document.querySelectorAll('iframe, object, embed').length });
  setTimeout(() => { out.dataset.done = 'true'; }, 6000);
});
`;
}

// The block's own scripts keep the semantics of scripts the HTML parser runs.
const SCRIPTS = `<html lang="cs"><body class="planner"><pre id="log"></pre>
<script>const order = ['first:' + (document.currentScript !== null)]; Promise.resolve().then(() => order.push('microtask'));</script>
<script>order.push('second');</script>
<section><p>nested</p><script>order.push('nested:' + !!document.getElementById('after') + ':' + document.readyState);</script></section>
<div id="after">after</div>
<script type="x-shader/x-vertex" id="shader">void main() {}</script>
<script type="application/json" id="data">{"a": 1}</script>
<noscript><script>order.push('noscript');</script><style>#after { display: none }</style></noscript>
<script>
/* A licence comment. */
'use strict'
order.push('strict:' + (function () { return this === undefined; })());</script>
<script>"custom directive"; 'use strict' /* why */;
order.push('strict-after-directive:' + (function () { return this === undefined; })());</script>
<script>var RTC_STATUS = 'offline', strictCount = 0; order.push('rtc-global:' + RTC_STATUS);</script>
<script>'use strict'
++strictCount; order.push('strict-before-increment:' + (function () { return this === undefined; })());</script>
<script>#!/usr/bin/env node
order.push('hashbang');</script>
<script>'use strict'
--> an HTML-like comment, so the string above is not a directive
+ ' suffix'; with ({}) {} order.push('html-comment:' + (function () { return this === undefined; })());</script>
<script>throw new Error('A failing script');</script>
<script>order.push('after-error'); document.addEventListener('DOMContentLoaded', () => order.push('dcl'));</script>
<button id="inline" onclick="order.push('inline')">Inline</button>
<svg width="1" height="1"><script>order.push('svg');</script></svg>
<script type="module">order.push('module:' + document.readyState);</script>
<script>
const write = () => { document.getElementById('log').textContent = JSON.stringify({ order,
  shader: document.getElementById('shader').textContent, data: document.getElementById('data').textContent,
  lang: document.documentElement.lang, body: document.body.className,
  after: getComputedStyle(document.getElementById('after')).display }); };
window.addEventListener('load', write);
document.addEventListener('click', () => setTimeout(write));
</script>`;

// Every pinned library runs in the view, listed in its policy like the block's own scripts.
const LIBRARIES = `<canvas id="chart" width="120" height="60"></canvas><div id="plot"></div><p id="libraries"></p>
<script>
const chart = new Chart(document.getElementById('chart'), { type: 'bar', options: { animation: false },
  data: { labels: ['a', 'b'], datasets: [{ data: [1, 2] }] } });
d3.select('#plot').append('svg').attr('id', 'drawn');
document.getElementById('libraries').textContent = [chart.data.datasets.length, typeof d3.scaleLinear,
  !!document.getElementById('drawn'), typeof THREE.OrbitControls, typeof RTCPeerConnection].join(',');
</script>`;

// The agent preview runs a view's classic and module scripts like the viewer does.
const PREVIEW_SOURCE = '<p id="classic"></p><p id="module"></p>'
  + '<script>classic.textContent = "Classic ran";</script>'
  + '<script type="module">document.getElementById("module").textContent = "Module ran";</script>';

type Rendered = { shell: string; frame: string; csp: string; payload: unknown };
let escape: Rendered;
let scripts: Rendered;
let libraries: Rendered;
let preview: { html: string; csp: string };
const sockets: dgram.Socket[] = [];
const datagrams = new Map<string, number>();

test.beforeAll(async () => {
  const ports: Record<string, number> = {};
  for (const name of VARIANTS) {
    const socket = dgram.createSocket('udp4');
    await new Promise<void>(resolve => socket.bind(0, '127.0.0.1', resolve));
    socket.on('message', () => datagrams.set(name, (datagrams.get(name) ?? 0) + 1));
    sockets.push(socket);
    ports[name] = socket.address().port;
  }
  const runtime: string = JSON.parse(execFileSync('uv', ['run', '--no-sync', 'python', '-c',
    'import json; from cognis.rendering.custom_frame import _RUNTIME; print(json.dumps(_RUNTIME))'],
  { cwd: '..', encoding: 'utf8' }));
  escape = render('<pre id="escape-results"></pre>'
    + `<iframe name="srcdoc-markup" srcdoc="${child('srcdoc-markup', ports['srcdoc-markup'])}"></iframe>`
    + `<script>${attack(ports, runtime)}</script><script id="reporter">${REPORTER}</script>`
    + `<script type="module" id="module-attack">${MODULE_ATTACK}</script>`);
  scripts = render(SCRIPTS);
  libraries = render(LIBRARIES, ['chartjs', 'd3', 'three']);
  preview = JSON.parse(execFileSync('uv', ['run', '--no-sync', 'python', '-c', String.raw`
import json, os
from cognis.api.routes.artifacts import HTML_ARTIFACT_CSP
from cognis.tools.builtin.custom_preview_tools import preview_document
html = preview_document(
    title="Preview", source=os.environ["SOURCE"], libraries=[],
    state={"data": {}, "params": {}, "status": "fresh", "error": None, "can_act": False},
    actions={}, declared={"params": [], "actions": [], "links": []}, theme="light",
)
print(json.dumps({"html": html, "csp": HTML_ARTIFACT_CSP}))
`], { cwd: '..', encoding: 'utf8', env: { ...process.env, SOURCE: PREVIEW_SOURCE } }));
});

test.afterAll(() => { for (const socket of sockets) socket.close(); });

function render(source: string, libraries: string[] = []): Rendered {
  const payload = {
    type: 'report', title: 'Escape',
    blocks: [{ type: 'custom', title: 'Escape', height: 200, fallback: 'Escape attempts.', libraries, source }],
  };
  return JSON.parse(execFileSync('uv', ['run', '--no-sync', 'python', '-c', String.raw`
import json, os
from types import SimpleNamespace
from cognis.models.deliverable import normalize_required_rich_payload
from cognis.rendering.custom_frame import CUSTOM_FRAME_CSP, CUSTOM_FRAME_HTML
from cognis.rendering.deliverables import render_standalone_shell
payload, _ = normalize_required_rich_payload(json.loads(os.environ["PAYLOAD"]))
base = "/api/v1/deliverables/" + os.environ["REVISION"]
row = SimpleNamespace(deliverable_id=os.environ["REVISION"], title="Escape", format="rich", rich_payload=payload, content="Escape")
print(json.dumps({
  "shell": render_standalone_shell(row, media_base=base + "/media", standalone_url=base + "/view", pdf_url=base + "/download.pdf"),
  "frame": CUSTOM_FRAME_HTML, "csp": CUSTOM_FRAME_CSP, "payload": payload,
}))
`], { cwd: '..', encoding: 'utf8', maxBuffer: 4 * 1024 * 1024, env: { ...process.env, PAYLOAD: JSON.stringify(payload), REVISION: ID } }));
}

/** A child document written straight into the block's markup; the HTML parser creates the frame. */
function child(name: string, port: number): string {
  const code = `(async () => { let result = { type: typeof RTCPeerConnection }; try { const c = new RTCPeerConnection({ iceServers: [{ urls: 'stun:127.0.0.1:${port}' }] }); result.constructed = true; c.createDataChannel('leak'); await c.setLocalDescription(await c.createOffer()); } catch (e) { result.error = String(e); } parent.postMessage({ escape: '${name}', result }, '*'); })()`;
  return (`<script>${code}</scr` + 'ipt>').replace(/&/g, '&amp;').replace(/"/g, '&quot;');
}

async function open(page: Page, rendered: Rendered) {
  await page.route('https://publication.test/**', route => {
    const url = new URL(route.request().url());
    const asset = url.pathname.split('/standalone-assets/')[1];
    if (asset) {
      return route.fulfill({
        body: readFileSync(path.join('standalone-build', asset)),
        contentType: asset.endsWith('.css') ? 'text/css' : asset.endsWith('.woff2') ? 'font/woff2' : 'application/javascript',
      });
    }
    if (url.pathname.endsWith('/custom-frame')) {
      return route.fulfill({ body: rendered.frame, contentType: 'text/html', headers: { 'content-security-policy': rendered.csp } });
    }
    if (url.pathname.endsWith('/events')) return route.fulfill({ body: '', contentType: 'text/event-stream' });
    if (url.pathname.endsWith('/definition')) return route.fulfill({ json: { deliverable_id: ID, rich_payload: rendered.payload } });
    if (url.pathname.endsWith('/data')) {
      return route.fulfill({ json: {
        deliverable_id: ID, source_vector: {}, params: {}, options: {}, invalid_params: [], blocks: {},
        evaluated_at: '2026-12-13T00:00:00Z', evaluator_version: 'rich-data-1',
      } });
    }
    if (url.pathname.endsWith('/view')) return route.fulfill({ body: rendered.shell, contentType: 'text/html' });
    return route.fulfill({ status: 404, body: '' });
  });
  await page.goto(`https://publication.test/api/v1/deliverables/${ID}/view`);
  return page.frameLocator('[data-testid="rich-custom-frame"]').frameLocator('iframe');
}

test('custom block code gets no working WebRTC from any child frame', async ({ page }) => {
  datagrams.clear();
  const results = (await open(page, escape)).locator('#escape-results');
  await expect(results).toHaveAttribute('data-done', 'true', { timeout: 30_000 });
  const reports: Record<string, { type?: string; constructed?: boolean; access?: string; count?: number }[]> = JSON.parse(await results.textContent() ?? '{}');
  // The attempts ran: the view's own code has no WebRTC and launched every child.
  expect(reports.self).toEqual([{ type: 'undefined' }]);
  expect(reports.launched?.[0]?.count).toBeGreaterThanOrEqual(18);
  expect(reports['blank-direct']).toBeDefined();
  // Listed scripts replayed in a child do run there, and find WebRTC already removed.
  for (const name of LISTED_REPLAYS) {
    expect.soft(reports[name]?.map(entry => entry.type), name).toContain('undefined');
  }
  const working = Object.entries(reports).filter(([, entries]) => entries.some(entry => entry.type === 'function' || entry.constructed));
  expect.soft(working.map(([name]) => name)).toEqual([]);
  // Nothing reached the STUN ports, so no peer connection left the sandbox.
  await page.waitForTimeout(500);
  expect([...datagrams.entries()].filter(([, count]) => count > 0)).toEqual([]);
});

test('the block runs its own scripts as the HTML parser would, but no inline event attribute', async ({ page }) => {
  const view = await open(page, scripts);
  const log = view.locator('#log');
  await expect(log).not.toBeEmpty({ timeout: 30_000 });
  const before = JSON.parse(await log.textContent() ?? '{}');
  // In document order while the view parses: microtasks run between scripts, later markup does
  // not exist yet, a failing script does not stop the next, a noscript's content stays text,
  // 'use strict' after a comment or another directive or before `++` holds and a string an
  // HTML-like comment continues is no directive, a global of the block's own named RTC… stays,
  // a hashbang line still parses, a module runs after parsing and before DOMContentLoaded.
  expect(before.order).toEqual(['first:true', 'microtask', 'second', 'nested:false:loading', 'strict:true',
    'strict-after-directive:true', 'rtc-global:offline', 'strict-before-increment:true', 'hashbang',
    'html-comment:false', 'after-error', 'svg', 'module:interactive', 'dcl']);
  expect(before).toMatchObject({ shader: 'void main() {}', data: '{"a": 1}', lang: 'cs', body: 'planner', after: 'block' });
  await view.getByRole('button', { name: 'Inline' }).click();
  await page.waitForTimeout(300);
  expect(JSON.parse(await log.textContent() ?? '{}').order).toEqual(before.order);
});

test('the view runs Chart.js, d3 and three.js', async ({ page }) => {
  const view = await open(page, libraries);
  await expect(view.locator('#libraries')).toHaveText('1,function,true,function,undefined', { timeout: 30_000 });
});

test('the agent preview runs classic and module scripts under the artifact policy', async ({ page }) => {
  await page.route('**/*', route => {
    if (route.request().url() !== 'https://artifacts.test/preview') return route.abort();
    return route.fulfill({ body: preview.html, contentType: 'text/html', headers: { 'content-security-policy': preview.csp } });
  });
  await page.goto('https://artifacts.test/preview');
  const view = page.frameLocator('#view');
  await expect(view.locator('#classic')).toHaveText('Classic ran');
  await expect(view.locator('#module')).toHaveText('Module ran');
});
