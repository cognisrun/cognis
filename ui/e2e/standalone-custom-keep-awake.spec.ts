import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';

// The real standalone viewer and frame shell: a view keeps the screen awake through
// `cognis.keepAwake` from a click inside it, and the viewer releases the lock when the view
// stops or closes. The page's wake lock is a recording stand-in, so the test does not depend
// on the browser granting a real one.
const ID = 'dlv_' + 'e'.repeat(32);
const source = `
<p id="can"></p><p id="out"></p><p id="early"></p>
<button id="start">Start</button><button id="stop">Stop</button><button id="busy-stop">Busy stop</button><button id="leave">Leave</button>
<script>
  const out = document.getElementById('out');
  const show = promise => promise.then(value => { out.textContent = 'ok:' + value; }, error => { out.textContent = 'error:' + error.message; });
  document.getElementById('can').textContent = 'can:' + cognis.canKeepAwake;
  cognis.keepAwake(true).then(value => { document.getElementById('early').textContent = 'ok:' + value; },
    error => { document.getElementById('early').textContent = 'error:' + error.message; });
  document.getElementById('start').onclick = () => show(cognis.keepAwake(true));
  document.getElementById('stop').onclick = () => show(cognis.keepAwake(false));
  // A burst of other messages beyond the bridge's rate must not swallow the stop.
  document.getElementById('busy-stop').onclick = () => {
    for (let index = 0; index < 150; index++) cognis.resize(200 + index % 2);
    // A malformed stop the viewer would reject must not use up the stop's way through.
    parent.postMessage({ channel: 'cognis-custom/1', type: 'keep_awake', on: false }, '*');
    show(cognis.keepAwake(false));
  };
  document.getElementById('leave').onclick = () => { location.href = 'https://example.org/'; };
</script>`;
const payload = {
  type: 'report', title: 'Timer',
  blocks: [{ type: 'custom', title: 'Timer', height: 200, fallback: 'A brew timer.', source }],
};

const renderScript = String.raw`
import json, os
from types import SimpleNamespace
from cognis.models.deliverable import normalize_required_rich_payload
from cognis.rendering.custom_frame import CUSTOM_FRAME_CSP, CUSTOM_FRAME_HTML
from cognis.rendering.deliverables import render_standalone_shell
payload, _ = normalize_required_rich_payload(json.loads(os.environ["PAYLOAD"]))
base = "/api/v1/deliverables/" + os.environ["REVISION"]
row = SimpleNamespace(deliverable_id=os.environ["REVISION"], title="Timer", format="rich", rich_payload=payload, content="Timer")
print(json.dumps({
  "shell": render_standalone_shell(row, media_base=base + "/media", standalone_url=base + "/view", pdf_url=base + "/download.pdf"),
  "frame": CUSTOM_FRAME_HTML, "csp": CUSTOM_FRAME_CSP,
}))
`;
const rendered: { shell: string; frame: string; csp: string } = JSON.parse(execFileSync(
  'uv', ['run', '--no-sync', 'python', '-c', renderScript],
  { cwd: '..', encoding: 'utf8', env: { ...process.env, PAYLOAD: JSON.stringify(payload), REVISION: ID } },
));

async function open(page: Page) {
  await page.addInitScript(() => {
    if (window.top !== window) return;
    const log: string[] = [];
    (window as unknown as { __wakeLocks: string[] }).__wakeLocks = log;
    Object.defineProperty(navigator, 'wakeLock', {
      configurable: true,
      value: {
        async request(type: string) {
          log.push('request:' + type);
          const sentinel = new EventTarget() as EventTarget & { released: boolean; release(): Promise<void> };
          sentinel.released = false;
          sentinel.release = async () => { if (!sentinel.released) { sentinel.released = true; log.push('release'); } };
          return sentinel;
        },
      },
    });
  });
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
    if (url.pathname.endsWith('/definition')) return route.fulfill({ json: { deliverable_id: ID, rich_payload: payload } });
    if (url.pathname.endsWith('/data')) {
      return route.fulfill({ json: {
        deliverable_id: ID, source_vector: {}, params: {}, options: {}, invalid_params: [], blocks: {},
        evaluated_at: '2026-12-10T00:00:00Z', evaluator_version: 'rich-data-1',
      } });
    }
    if (url.pathname.endsWith('/view')) return route.fulfill({ body: rendered.shell, contentType: 'text/html' });
    return route.fulfill({ status: 404, body: '' });
  });
  await page.goto(`https://publication.test/api/v1/deliverables/${ID}/view`);
  const view = page.frameLocator('[data-testid="rich-custom-frame"]').frameLocator('iframe');
  await expect(view.locator('#can')).toHaveText(/can:/, { timeout: 30_000 });
  return view;
}

const locks = (page: Page) => page.evaluate(() => (window as unknown as { __wakeLocks: string[] }).__wakeLocks.slice());

test('a view keeps the screen awake from a click inside it until it stops or closes', async ({ page }) => {
  const view = await open(page);
  await expect(view.locator('#can')).toHaveText('can:true');
  await expect(view.locator('#early')).toHaveText('error:Keep the screen awake from a click or key press inside the view.');
  expect(await locks(page)).toEqual([]);

  await view.locator('#start').click();
  await expect(view.locator('#out')).toHaveText('ok:true');
  await view.locator('#start').click();
  await expect(view.locator('#out')).toHaveText('ok:true');
  expect(await locks(page)).toEqual(['request:screen']);

  await view.locator('#stop').click();
  await expect(view.locator('#out')).toHaveText('ok:false');
  expect(await locks(page)).toEqual(['request:screen', 'release']);

  await view.locator('#start').click();
  await expect(view.locator('#out')).toHaveText('ok:true');
  await view.locator('#busy-stop').click();
  await expect(view.locator('#out')).toHaveText('ok:false');
  expect(await locks(page)).toEqual(['request:screen', 'release', 'request:screen', 'release']);

  // The burst used up this second's message budget; other requests wait for the next one.
  await page.waitForTimeout(1100);
  await view.locator('#start').click();
  await expect(view.locator('#out')).toHaveText('ok:true');
  // A view that tries to leave is closed, and its claim on the screen goes with it.
  await view.locator('#leave').click();
  await expect(page.getByTestId('rich-custom-frame')).toHaveCount(0);
  await expect.poll(() => locks(page)).toEqual(['request:screen', 'release', 'request:screen', 'release', 'request:screen', 'release']);
});
