import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { expect, test, type FrameLocator } from '@playwright/test';

// A custom view loads a WOFF2 asset as a FontFace from its blob: URL, under the real sandbox
// policies: the live viewer's frame shell and the raw custom view preview page.
const ID = 'dlv_' + 'e'.repeat(32);
const FONT = 'art_' + 'f'.repeat(32);
const GONE = 'art_' + '0'.repeat(32);
const fontBytes = readFileSync(path.join('..', 'cognis', 'rendering', 'assets', 'publication', 'archivo.woff2'));
const source = `<p id="t" style="font-family:KBrand">Brand</p><script>
(async () => {
  const url = await cognis.asset('brand');
  const face = await new FontFace('KBrand', 'url("' + url + '") format("woff2")', { weight: '400 900' }).load();
  document.fonts.add(face);
  document.body.dataset.font = face.status + ' ' + document.fonts.check('16px KBrand');
})();
// Left unhandled on purpose: the host must hear about both.
cognis.asset('missing');
cognis.asset('gone');
</script>`;
const payload = {
  type: 'report', title: 'Brand',
  blocks: [{ type: 'custom', title: 'Brand', height: 120, fallback: 'Brand text.', source, assets: { brand: FONT, gone: GONE } }],
};

const renderScript = String.raw`
import base64, json, os, sys
from types import SimpleNamespace
from cognis.api.routes.artifacts import HTML_ARTIFACT_CSP
from cognis.core.rich_custom import CUSTOM_ASSET_HEADERS
from cognis.models.deliverable import normalize_required_rich_payload
from cognis.rendering.custom_frame import CUSTOM_FRAME_CSP, CUSTOM_FRAME_HTML
from cognis.rendering.deliverables import render_standalone_shell
from cognis.tools.builtin.custom_preview_tools import preview_document
payload, _ = normalize_required_rich_payload(json.loads(os.environ["PAYLOAD"]))
base = "/api/v1/deliverables/" + os.environ["REVISION"]
row = SimpleNamespace(deliverable_id=os.environ["REVISION"], title="Brand", format="rich", rich_payload=payload, content="Brand")
font = base64.b64encode(open(os.environ["FONT"], "rb").read()).decode()
preview = preview_document(
    title="Brand", source=payload["blocks"][0]["source"], libraries=[],
    state={"data": {}, "params": {}, "status": "fresh", "error": None, "can_act": False},
    actions={}, declared={"params": [], "actions": [], "links": []}, theme="dark",
    assets={"brand": 0, "gone": 1},
    asset_data=["data:font/woff2;base64," + font, "The asset is unavailable: not found."],
)
print(json.dumps({
  "shell": render_standalone_shell(row, media_base=base + "/media", standalone_url=base + "/view", pdf_url=base + "/download.pdf"),
  "frame": CUSTOM_FRAME_HTML, "frameCsp": CUSTOM_FRAME_CSP,
  "preview": preview, "previewCsp": HTML_ARTIFACT_CSP, "assetHeaders": CUSTOM_ASSET_HEADERS,
}))
`;
const rendered: {
  shell: string; frame: string; frameCsp: string; preview: string; previewCsp: string; assetHeaders: Record<string, string>;
} = JSON.parse(execFileSync('uv', ['run', '--no-sync', 'python', '-c', renderScript], {
  cwd: '..', encoding: 'utf8',
  env: { ...process.env, PAYLOAD: JSON.stringify(payload), REVISION: ID, FONT: path.resolve('..', 'cognis', 'rendering', 'assets', 'publication', 'archivo.woff2') },
}));

async function fontLoaded(view: FrameLocator) {
  await expect(view.locator('body')).toHaveAttribute('data-font', 'loaded true', { timeout: 30_000 });
}

test('the live viewer loads a WOFF2 asset as a FontFace and reports unhandled view failures', async ({ page }) => {
  const warnings: string[] = [];
  page.on('console', message => { if (message.type() === 'warning') warnings.push(message.text()); });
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
      return route.fulfill({ body: rendered.frame, contentType: 'text/html', headers: { 'content-security-policy': rendered.frameCsp } });
    }
    if (url.pathname.endsWith(`/custom-assets/${FONT}`)) {
      return route.fulfill({ body: fontBytes, contentType: 'font/woff2', headers: rendered.assetHeaders });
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
  await fontLoaded(page.frameLocator('[data-testid="rich-custom-frame"]').frameLocator('iframe'));
  await expect.poll(() => warnings.join('\n')).toContain('Unhandled rejection: Asset missing is not declared for this view.');
  await expect.poll(() => warnings.join('\n')).toContain('Unhandled rejection: Asset gone is unavailable.');
});

test('the raw custom view preview loads a WOFF2 asset as a FontFace and lists view errors', async ({ page }) => {
  await page.route('https://artifacts.test/**', route => route.fulfill({
    body: rendered.preview, contentType: 'text/html', headers: { 'content-security-policy': rendered.previewCsp },
  }));
  await page.goto('https://artifacts.test/api/v1/artifacts/preview/view?raw=1');
  await fontLoaded(page.frameLocator('#view'));
  await expect.poll(() => page.evaluate(() => (window as unknown as { __cognisPreview: { errors: string[] } }).__cognisPreview.errors))
    .toEqual(expect.arrayContaining([
      'Unhandled rejection: Asset missing is not declared for this view.',
      'Unhandled rejection: The asset is unavailable: not found.',
    ]));
});
