import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import { installLibraryFixture, installLibraryRoutes, libraryCatalog } from './library-fixture';

// The Journal garden, as shipped, in the app's library reader at phone width. The garden filter is a
// list-valued param (`garden_hide`, default []). The app pages hold the document in reactive state,
// and `postMessage` cannot clone a reactive proxy, so the view got no data and stayed empty. The block
// source and the param come from the shipped dashboard; only the data is synthetic, served by a
// stand-in for the evaluator that honours the param.
test.use({ viewport: { width: 390, height: 844 } });

const dashboard = JSON.parse(readFileSync(
  path.join('..', 'cognis', 'system_skills', 'journal', 'dashboard', 'dashboard.rich.json'), 'utf8',
));
const garden = dashboard.pages.flatMap((page: { blocks: { type: string }[] }) => page.blocks)
  .find((block: { type: string }) => block.type === 'custom') as { source: string; height: number };
// The package resolves ${t:...} and ${q:...} when it installs; show the keys instead.
const source = garden.source.replace(/\$\{[tq]:([a-z_]+)\}/g, '$1');
const HIDE = ['flowers', 'weeds', 'decision', 'deadline', 'commitment', 'reminder', 'waiting_for', 'prep',
  'fresh', 'growing', 'overgrown', 'dried', 'overdue'];

const payload = {
  type: 'report', title: 'Journal garden', timezone: 'UTC',
  data_sources: { journal: { artifact: 'art_' + 'b'.repeat(32) } },
  params: { garden_hide: { type: 'enum', multiple: true, default: [], options: HIDE } },
  blocks: [{
    type: 'custom', title: 'Garden', height: garden.height, fallback: 'A garden.', source, params: ['garden_hide'],
    data: { plants: { bind: '{{ data.journal.plants }}' }, legend: { bind: '{{ data.journal.legend }}' } },
  }],
};

const plant = (id: string, type: 'flower' | 'weed', age: number) => ({
  id, type, gkind: 'commitment', title: id, at: type === 'flower' ? '2026-12-10 09:00' : '', day: '2026-12-10', age, over: null,
});
const plants = [plant('i1', 'flower', 0), plant('i2', 'weed', 2), plant('i3', 'weed', 9)];
const shownFor = (hidden: string[]) => plants.filter(row => !hidden.includes(row.type === 'flower' ? 'flowers' : 'weeds'));
const legendFor = (hidden: string[]) => [
  { grp: 'master', key: 'flowers', n: shownFor(hidden).filter(row => row.type === 'flower').length },
  { grp: 'master', key: 'weeds', n: shownFor(hidden).filter(row => row.type === 'weed').length },
];

/** The controller's real custom block shell, served the way the controller serves it. */
const customFrame: { html: string; csp: string } = JSON.parse(execFileSync('uv', ['run', '--no-sync', 'python', '-c',
  'import json; from cognis.rendering.custom_frame import CUSTOM_FRAME_CSP as c, CUSTOM_FRAME_HTML as h; print(json.dumps({"html": h, "csp": c}))'],
{ cwd: '..', encoding: 'utf8' }));

test('the garden draws its plants and follows a list param chosen in the view', async ({ page }) => {
  const id = 'chat-flow-review';
  const problems: string[] = [];
  page.on('console', message => { if (['warning', 'error'].includes(message.type())) problems.push(message.text()); });
  page.on('pageerror', error => problems.push(error.message));
  await installLibraryFixture(page);
  await installLibraryRoutes(page, [{ ...libraryCatalog[0], id, lineage_id: id }]);
  await page.route(`**/api/v1/library/deliverables/${id}/content`, route => route.fulfill({ json: {
    deliverable_id: id, title: 'Journal garden', format: 'rich', status: 'delivered', lineage_id: id,
    revision: 1, version: 1, latest_deliverable_id: id, latest_revision: 1, revision_count: 1, is_latest: true,
    content: 'Journal garden', rich_payload: payload,
  } }));
  await page.route('**/api/v1/deliverables/custom-frame', route => route.fulfill({
    contentType: 'text/html', headers: { 'content-security-policy': customFrame.csp }, body: customFrame.html,
  }));
  await page.route('**/data?*', route => {
    const hidden: string[] = JSON.parse(new URL(route.request().url()).searchParams.get('params') ?? '{}').garden_hide ?? [];
    return route.fulfill({ json: {
      deliverable_id: id, source_vector: {}, params: { garden_hide: hidden }, default_params: { garden_hide: [] },
      options: { garden_hide: HIDE }, invalid_params: [],
      blocks: { '$.blocks[0]': {
        status: 'fresh', fields: { data: { plants: shownFor(hidden), legend: legendFor(hidden) } }, error: null, source_time: null,
      } },
      evaluated_at: '2026-12-10T00:00:00Z', evaluator_version: 'rich-data-2',
    } });
  });
  await page.goto(`/library/deliverable/${id}`);
  const view = page.frameLocator('iframe[data-testid="rich-custom-frame"]').frameLocator('iframe');

  // The first data reaches the view: one flower and two weeds are planted, and the legend counts them.
  await expect(view.locator('#scene .sway:not(.weed)')).toHaveCount(1, { timeout: 30_000 });
  await expect(view.locator('#scene .sway.weed')).toHaveCount(2);
  await expect(view.locator('#sum')).toHaveText(/: 3$/);
  await expect(view.locator('button[data-hide="weeds"] .num')).toHaveText('2');

  // Hiding the weeds sends a list to the host, which sends the filtered garden back.
  await view.locator('button[data-hide="weeds"]').click();
  await expect(view.locator('#scene .sway.weed')).toHaveCount(0);
  await expect(view.locator('#scene .sway:not(.weed)')).toHaveCount(1);
  await expect(view.locator('#sum')).toHaveText(/: 1$/);
  await expect(view.locator('button[data-hide="weeds"]')).toHaveAttribute('aria-pressed', 'false');
  expect(problems.filter(text => /clone|DataCloneError/i.test(text))).toEqual([]);
});
