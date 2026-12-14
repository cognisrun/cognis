/// <reference types="node" />
import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { expect, test, type FrameLocator, type Page } from '@playwright/test';

const ID = 'dlv_' + '3'.repeat(32);
const source = `<canvas aria-label="Red cube"></canvas><script>
  const canvas = document.querySelector('canvas');
  const renderer = new THREE.WebGLRenderer({ canvas });
  renderer.setSize(96, 96);
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 100);
  camera.position.set(2, 1.5, 3);
  const controls = new THREE.OrbitControls(camera, canvas);
  canvas.dataset.controls = typeof controls.update;
  scene.add(new THREE.Mesh(new THREE.BoxGeometry(), new THREE.MeshBasicMaterial({ color: 0xff0000 })));
  renderer.render(scene, camera);
  const gl = renderer.getContext();
  const pixel = new Uint8Array(4);
  gl.readPixels(48, 48, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
  canvas.dataset.centerPixel = pixel.join(',');
</script>`;
const payload = {
  type: 'report', title: 'Three.js scene',
  blocks: [{
    type: 'custom', title: 'Red cube', libraries: ['three'], height: 120, fallback: 'A red cube.', source,
  }],
};
const undeclared = {
  ...payload, blocks: [{ ...payload.blocks[0], libraries: [], source: '<p>No library needed.</p>' }],
};

const renderScript = String.raw`
import json, os
from types import SimpleNamespace
from cognis.api.routes.artifacts import HTML_ARTIFACT_CSP
from cognis.models.deliverable import normalize_required_rich_payload
from cognis.rendering.custom_frame import CUSTOM_FRAME_CSP, CUSTOM_FRAME_HTML
from cognis.rendering.deliverables import render_standalone_shell
from cognis.tools.builtin.custom_preview_tools import _read_libraries, preview_document
payload, _ = normalize_required_rich_payload(json.loads(os.environ["PAYLOAD"]))
block = payload["blocks"][0]
base = "/api/v1/deliverables/" + os.environ["REVISION"]
def shell(data):
    row = SimpleNamespace(deliverable_id=os.environ["REVISION"], title=data["title"],
                          format="rich", rich_payload=data, content=data["blocks"][0]["fallback"])
    return render_standalone_shell(row, media_base=base + "/media", standalone_url=base + "/view",
                                   pdf_url=base + "/download.pdf")

preview = preview_document(
    title=block["title"], source=block["source"], libraries=_read_libraries(block["libraries"]),
    state={"data": {}, "params": {}, "status": "fresh", "error": None, "can_act": False},
    actions={}, declared={"params": [], "actions": [], "links": []}, theme="light",
)
plain, _ = normalize_required_rich_payload(json.loads(os.environ["UNDECLARED_PAYLOAD"]))
print(json.dumps({
    "shell": shell(payload), "undeclaredShell": shell(plain),
    "frame": CUSTOM_FRAME_HTML, "frameCsp": CUSTOM_FRAME_CSP,
    "preview": preview, "previewCsp": HTML_ARTIFACT_CSP,
}))
`;

let rendered: { shell: string; undeclaredShell: string; frame: string; frameCsp: string; preview: string; previewCsp: string };
test.beforeAll(() => {
  rendered = JSON.parse(execFileSync('uv', ['run', '--no-sync', 'python', '-c', renderScript], {
    cwd: '..', encoding: 'utf8', maxBuffer: 4 * 1024 * 1024,
    env: { ...process.env, PAYLOAD: JSON.stringify(payload), UNDECLARED_PAYLOAD: JSON.stringify(undeclared), REVISION: ID },
  }));
});

async function expectCube(frame: FrameLocator) {
  const canvas = frame.getByLabel('Red cube');
  await expect(canvas).toBeVisible();
  await expect(canvas).toHaveAttribute('data-controls', 'function');
  await expect(canvas).toHaveAttribute('data-center-pixel', '255,0,0,255');
}

async function openHosted(page: Page, mode: 'declared' | 'undeclared' | 'tampered') {
  const libraryRequests: string[] = [];
  const document = mode === 'undeclared' ? undeclared : payload;
  await page.route('https://publication.test/**', route => {
    const url = new URL(route.request().url());
    const asset = url.pathname.split('/standalone-assets/')[1];
    if (asset) {
      if (asset.startsWith('assets/three.global.min-')) {
        libraryRequests.push(asset);
        if (mode === 'tampered') return route.fulfill({ body: 'window.THREE = {};', contentType: 'text/plain' });
      }
      return route.fulfill({ path: path.join('standalone-build', asset) });
    }
    if (url.pathname.endsWith('/custom-frame')) {
      return route.fulfill({ body: rendered.frame, contentType: 'text/html', headers: { 'content-security-policy': rendered.frameCsp } });
    }
    if (url.pathname.endsWith('/events')) return route.fulfill({ body: '', contentType: 'text/event-stream' });
    if (url.pathname.endsWith('/definition')) return route.fulfill({ json: { deliverable_id: ID, rich_payload: document } });
    if (url.pathname.endsWith('/data')) {
      return route.fulfill({ json: {
        deliverable_id: ID, source_vector: {}, params: {}, options: {}, invalid_params: [], blocks: {},
        evaluated_at: '2026-12-10T00:00:00Z', evaluator_version: 'rich-data-1',
      } });
    }
    if (url.pathname.endsWith('/view')) {
      return route.fulfill({
        body: mode === 'undeclared' ? rendered.undeclaredShell : rendered.shell, contentType: 'text/html',
      });
    }
    return route.fulfill({ status: 404, body: '' });
  });
  await page.goto(`https://publication.test/api/v1/deliverables/${ID}/view`);
  const frame = page.frameLocator('[data-testid="rich-custom-frame"]').frameLocator('iframe');
  return { frame, libraryRequests };
}

test('a hosted custom block renders with its declared three.js library', async ({ page }) => {
  const { frame, libraryRequests } = await openHosted(page, 'declared');
  await expectCube(frame);
  expect(libraryRequests).not.toEqual([]);
});

test('a hosted custom block does not fetch an undeclared library', async ({ page }) => {
  const { frame, libraryRequests } = await openHosted(page, 'undeclared');
  await expect(frame.getByText('No library needed.')).toBeVisible();
  expect(libraryRequests).toEqual([]);
});

test('a hosted custom block falls back when the three.js bytes do not match the pin', async ({ page }) => {
  const { libraryRequests } = await openHosted(page, 'tampered');
  await expect.poll(() => libraryRequests.length).toBeGreaterThan(0);
  const fallback = page.locator('[data-custom-state="fallback"]');
  await expect(fallback.getByText('A red cube.')).toBeVisible();
  await expect(fallback.getByRole('status')).toHaveText(/fetch|load failed|could not be loaded|integrity/i);
  await expect(page.getByTestId('rich-custom-frame')).toHaveCount(0);
});

test('a standalone preview renders the cube without loading a library URL', async ({ page }) => {
  await page.route('**/*', route => {
    if (route.request().url() !== 'https://artifacts.test/preview') return route.abort();
    return route.fulfill({
      body: rendered.preview, contentType: 'text/html', headers: { 'content-security-policy': rendered.previewCsp },
    });
  });
  await page.goto('https://artifacts.test/preview');
  await expectCube(page.frameLocator('#view'));
});
