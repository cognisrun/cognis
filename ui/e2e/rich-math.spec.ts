/// <reference types="node" />
import { execFileSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';
import { expect, test } from '@playwright/test';

const SAMPLE = [
  String.raw`$$\frac{6}{x+2}+\frac{x+2}{2-x}+\frac{x^2}{x^2-4}=0$$`,
  String.raw`Podmínky: $x \neq \pm 2$, výsledek: $K=\{8\}$`,
].join('\n');

// Build with make build-standalone. A real Python export of a Markdown block without `math`.
const render = String.raw`
import json,sys
from pathlib import Path
from types import SimpleNamespace
from cognis.models.deliverable import normalize_required_rich_payload
from cognis.rendering.offline_deliverables import render_offline_html
payload,_=normalize_required_rich_payload({"language":"cs","blocks":[{"type":"markdown","content":sys.stdin.read()}]})
row=SimpleNamespace(deliverable_id="dlv_math",format="rich",title="Test",content="",rich_payload=payload)
Path(sys.argv[1]).joinpath("single.html").write_text(render_offline_html(row,payload=payload,media_resolver=lambda *_:None))
`;

test('Single HTML typesets the worksheet sample offline', async ({ page }, info) => {
  execFileSync('../.venv/bin/python', ['-c', render, info.outputPath('.')], { input: SAMPLE });
  const requests: string[] = [];
  await page.route(/^https?:/, route => { requests.push(route.request().url()); return route.abort(); });
  await page.goto(pathToFileURL(info.outputPath('single.html')).href);
  const block = page.locator('.rich-markdown').first();
  await expect(block.locator('.math-display mfrac')).toHaveCount(3);
  await expect(block.locator('.math-inline').nth(1).locator('mo')).toHaveText(['=', '{', '}']);
  await expect(block.locator('.math-inline .katex-html').first()).toBeVisible();
  await block.screenshot({ path: info.outputPath('single-math.png') });
  expect(requests).toEqual([]);
});

// A Rich Markdown block without `math` typesets the worksheet sample; long formulas scroll on phones.
test('Rich Markdown typesets formulas by default without external requests', async ({ page }, info) => {
  const origin = new URL(info.project.use.baseURL!).origin;
  const external: string[] = [];
  page.on('request', request => {
    if (!request.url().startsWith(origin) && !request.url().startsWith('data:')) external.push(request.url());
  });
  const content = [
    String.raw`$$\frac{6}{x+2}+\frac{x+2}{2-x}+\frac{x^2}{x^2-4}=0$$`,
    String.raw`Podmínky: $x \neq \pm 2$, výsledek: $K=\{8\}$. Ceny $5 a $10, chybný $\frac{1$,` + ' kód `$x$`.',
    '',
    `$$${Array.from({ length: 24 }, (_, index) => `\\frac{${index + 1}}{x+${index + 1}}`).join('+')}=0$$`,
  ].join('\n');
  await page.addInitScript(payload => Object.assign(window, { __capture: { payload, media: {} } }),
    { title: 'Worksheet', blocks: [{ type: 'markdown', content }, { type: 'markdown', math: false, content: 'Literal $y$' }] });
  await page.goto('/e2e/fixtures/rich-layouts/index.html?surface=embedded');
  const blocks = page.locator('.rich-markdown');
  const block = blocks.first();
  await expect(block.locator('.math-display .katex-display').first()).toBeVisible();
  await expect(block.locator('.math-display')).toHaveCount(2);
  await expect(block.locator('.math-inline')).toHaveCount(2);
  await expect(block.locator('.math-inline').nth(1).locator('mo')).toHaveText(['=', '{', '}']);
  await expect(block.locator('code.math-source')).toHaveText(String.raw`$\frac{1$`);
  await expect(block).toContainText('Ceny $5 a $10');
  await expect(block.locator('code:not(.math-source)')).toHaveText('$x$');
  await expect(blocks.nth(1)).toHaveText('Literal $y$');

  const long = block.locator('.math-display').nth(1);
  const sizes = await long.evaluate(node => ({ scroll: node.scrollWidth, client: node.clientWidth }));
  if (page.viewportSize()!.width < 500) expect(sizes.scroll).toBeGreaterThan(sizes.client);
  expect(await page.evaluate(() => document.scrollingElement!.scrollWidth <= window.innerWidth)).toBe(true);
  await block.screenshot({ path: info.outputPath('rich-math.png') });
  expect(external).toEqual([]);
});
