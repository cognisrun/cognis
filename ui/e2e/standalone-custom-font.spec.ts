import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';

// The real standalone viewer with the real frame shell: a custom view gets the document's Archivo
// from the app's own font file (sent over the bridge as a data: font), never from the network.
const ID = 'dlv_' + 'e'.repeat(32);
const payload = {
  type: 'report', title: 'Planner',
  blocks: [{
    type: 'custom', title: 'Planner', height: 120, fallback: 'A planner.',
    source: '<p id="sample" style="margin:12px;font-size:28px">Příliš žluťoučký kůň úpěl ďábelské ódy</p>',
  }],
};

const renderScript = String.raw`
import json, os
from types import SimpleNamespace
from cognis.models.deliverable import normalize_required_rich_payload
from cognis.rendering.custom_frame import CUSTOM_FRAME_CSP, CUSTOM_FRAME_HTML
from cognis.rendering.deliverables import render_standalone_shell
payload, _ = normalize_required_rich_payload(json.loads(os.environ["PAYLOAD"]))
base = "/api/v1/deliverables/" + os.environ["REVISION"]
row = SimpleNamespace(deliverable_id=os.environ["REVISION"], title="Planner", format="rich", rich_payload=payload, content="Planner")
print(json.dumps({
  "shell": render_standalone_shell(row, media_base=base + "/media", standalone_url=base + "/view", pdf_url=base + "/download.pdf"),
  "frame": CUSTOM_FRAME_HTML, "csp": CUSTOM_FRAME_CSP,
}))
`;
const rendered: { shell: string; frame: string; csp: string } = JSON.parse(execFileSync(
  'uv', ['run', '--no-sync', 'python', '-c', renderScript],
  { cwd: '..', encoding: 'utf8', env: { ...process.env, PAYLOAD: JSON.stringify(payload), REVISION: ID } },
));

test('a custom view renders in Archivo from the local font file and loads nothing else', async ({ page }) => {
  const requested: string[] = [];
  await page.route('https://publication.test/**', route => {
    const url = new URL(route.request().url());
    requested.push(url.pathname);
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
        evaluated_at: '2026-12-13T00:00:00Z', evaluator_version: 'rich-data-1',
      } });
    }
    if (url.pathname.endsWith('/view')) return route.fulfill({ body: rendered.shell, contentType: 'text/html' });
    return route.fulfill({ status: 404, body: '' });
  });
  const external: string[] = [];
  page.on('request', request => { if (!request.url().startsWith('https://publication.test/') && !request.url().startsWith('data:') && !request.url().startsWith('blob:')) external.push(request.url()); });

  await page.goto(`https://publication.test/api/v1/deliverables/${ID}/view`);
  const view = page.frameLocator('[data-testid="rich-custom-frame"]').frameLocator('iframe');
  const sample = view.locator('#sample');
  await expect(sample).toBeVisible({ timeout: 30_000 });

  // The fonts message follows init; wait for the view to have a loaded Archivo face.
  await expect.poll(() => sample.evaluate(async () => {
    await document.fonts.ready;
    return [...document.fonts].filter(face => face.family.replace(/["']/g, '') === 'Archivo' && face.status === 'loaded').length;
  }), { timeout: 30_000 }).toBeGreaterThan(0);

  const measured = await sample.evaluate(element => {
    const text = element.textContent ?? '';
    const context = document.createElement('canvas').getContext('2d')!;
    const width = (family: string) => { context.font = `28px ${family}`; return context.measureText(text).width; };
    return {
      family: getComputedStyle(element).fontFamily,
      archivo: width('Archivo, serif'),
      fallback: width('serif'),
      monospace: width('monospace'),
    };
  });
  // The text is set in Archivo (the viewer's --cognis-font-sans), and Archivo is a real face, not the fallback.
  expect(measured.family).toMatch(/archivo/i);
  expect(Math.abs(measured.archivo - measured.fallback)).toBeGreaterThan(2);
  expect(Math.abs(measured.archivo - measured.monospace)).toBeGreaterThan(2);
  expect(external).toEqual([]);
});
