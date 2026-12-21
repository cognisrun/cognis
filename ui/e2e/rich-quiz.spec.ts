/// <reference types="node" />
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { expect, test, type Page } from '@playwright/test';
import axe from 'axe-core';

const quiz = JSON.parse(readFileSync(resolve('../tests/fixtures/rich_quiz.json'), 'utf8'));
const reader = { ...quiz, questions: quiz.questions.map(({ solution, ...q }: { solution: unknown }) =>
  ({ ...q, solution64: Buffer.from(JSON.stringify(solution)).toString('base64') })) };

async function accessibility(page: Page) {
  await page.addScriptTag({ content: axe.source });
  const failures = await page.evaluate(async () => {
    const report = await (window as unknown as { axe: typeof axe }).axe.run('.practice');
    return report.violations.filter(v => ['serious','critical'].includes(v.impact ?? ''))
      .map(v => [v.id, v.nodes.map(n => n.target)]);
  });
  expect(failures).toEqual([]);
}

test('only explicit checks reveal; keyboard, print cancellation, score and reset', async ({ page }) => {
  await page.addInitScript(payload => Object.assign(window, { __capture: { payload, media: {} } }),
    { title: 'Review', blocks: [reader] });
  await page.goto('/e2e/fixtures/rich-layouts/index.html?surface=embedded');
  const section = page.locator('.practice').first();
  await expect(section).toBeVisible();
  expect(await section.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await accessibility(page);
  const checks = section.getByRole('button', { name: 'Check', exact: true });
  await checks.first().click();
  expect(await page.content()).not.toContain('Four splits into pairs');
  await section.getByLabel('Three').press('Space');
  await checks.first().press('Enter');
  await expect(section).toContainText('Four splits into pairs');
  await expect(section).toContainText('Score so far: 0 / 1');
  await section.getByLabel('Two').check();
  await section.getByLabel('Five').check();
  await checks.nth(1).click();
  const numeric = section.getByRole('textbox').first();
  await numeric.fill('0.34x');
  await checks.nth(2).click();
  expect(await page.content()).not.toContain('The threes repeat');
  await numeric.fill('0.34');
  await checks.nth(2).click();
  expect(await page.content()).not.toContain('Praha');
  await page.evaluate(() => window.dispatchEvent(new Event('beforeprint')));
  await expect(page.locator('.quiz-sheet').first()).toContainText('Praha');
  await page.evaluate(() => window.dispatchEvent(new Event('afterprint')));
  expect(await page.content()).not.toContain('Praha');
  await section.getByRole('textbox').last().fill('PRAHA');
  await checks.nth(3).click();
  const up = section.getByRole('button', { name: 'Move up: Six' });
  await up.press('Enter');
  await expect(up).toBeFocused();
  await checks.last().click();
  await expect(section).toContainText('Final score: 4 / 5');
  await accessibility(page);
  await section.getByText('Try again').click();
  await expect(section.locator('legend').first()).toBeFocused();
  await expect(numeric).toHaveValue('');
  expect(await page.content()).not.toContain('Praha');
});

// Build with make build-standalone. Use real Python exports, including the Live catalog.
const render = String.raw`
import json,sys
from pathlib import Path
from types import SimpleNamespace
from cognis.core.rich_evaluation import evaluate_job,export_catalog
from cognis.models.deliverable import normalize_required_rich_payload
from cognis.rendering.offline_deliverables import render_live_html,render_offline_html
path=Path(sys.argv[1])
quiz=json.load(sys.stdin)
payload,_=normalize_required_rich_payload({"language":"cs","blocks":[quiz]})
row=SimpleNamespace(deliverable_id="dlv_quiz",format="rich",title="Test",content="",rich_payload=payload)
path.joinpath("single.html").write_text(render_offline_html(row,payload=payload,media_resolver=lambda *_:None))
source=path/"scores.csv"
source.write_text("points\n42\n")
payload,_=normalize_required_rich_payload({"language":"cs","timezone":"UTC","data_sources":{"scores":{"artifact":"art_"+"a"*32}},
    "blocks":[quiz,{"type":"metric","title":"Sample","value":{"query":"SELECT points AS value FROM scores"}}]})
now="2026-01-01T00:00:00.000+00:00"
job=dict(directory=str(path),payload=payload,now=now,sources={"scores":{"path":str(source),"format":"csv"}})
plan=export_catalog(job)
catalog=(path/plan.pop("catalog")).read_bytes()
plan.pop("refs")
snapshot=dict(evaluate_job(job),deliverable_id=row.deliverable_id,source_vector={},media_manifest={},evaluated_at=now)
plan.update(snapshot=snapshot,exported_at=now,frozen=True,tiles=None,media=dict(purpose={},documents={},uploads={}))
path.joinpath("live.html").write_text(render_live_html(row,payload=payload,live=plan,media={},catalog=catalog))
`;

const models = JSON.parse(readFileSync(resolve('../tests/fixtures/rich_models.json'), 'utf8'));

test('water routes, angle invariance and shared cell structures', async ({page}) => {
  const blocks = JSON.parse(readFileSync(resolve('../tests/fixtures/water-angle-cell.json'), 'utf8'));
  await page.addInitScript(payload => Object.assign(window, {__capture:{payload,media:{}}}),
    {title:'Explore',language:'en',blocks});
  await page.emulateMedia({reducedMotion:'reduce'});
  await page.goto('/e2e/fixtures/rich-layouts/index.html?surface=embedded');
  const [water,angle,cell] = [0,1,2].map(i=>page.locator('.native-model').nth(i));
  await water.getByRole('button',{name:'Cool'}).click();
  await expect(water).toContainText('Condensation');
  await water.getByRole('radio',{name:'Groundwater'}).check();
  await expect(water).toContainText('Infiltration');
  await water.getByRole('radio',{name:'River'}).check();
  await expect(water).toContainText('Runoff');
  await angle.getByRole('slider').last().press('Home');
  await expect(angle).toContainText('Acute · 60°');
  const square = angle.locator('svg g rect[width="21"][height="21"]');
  await expect(square).toHaveCount(0);
  await angle.getByRole('button',{name:/Right angle/}).click();
  await expect(angle).toContainText('Right · 90°');
  await expect(square).toBeVisible();
  await angle.getByRole('slider').first().press('ArrowLeft');
  await expect(square).toHaveCount(0);
  await angle.getByRole('slider').first().press('End');
  await expect(angle).toContainText('Straight · 180°');
  await cell.getByRole('radio',{name:/Chloroplast/}).check();
  await expect(cell).toContainText('photosynthesis');
  await cell.getByRole('radio',{name:'Animal cell'}).check();
  await expect(cell).not.toContainText('Chloroplast');
  await expect(cell).toContainText('DNA');
  await cell.getByRole('button',{name:'Reset'}).click();
  await expect(cell).toContainText('Chloroplast');
});

function inlineControl(input: Element) {
  const label = input.closest('label')!;
  const range = document.createRange();
  range.selectNodeContents(label.lastChild!);
  const text = range.getBoundingClientRect();
  const box = input.getBoundingClientRect();
  return label.offsetHeight >= 44 && text.left >= box.right && text.top < box.bottom;
}

test('particles keep their size and count; lever compares both moments', async ({page}) => {
  const blocks = JSON.parse(readFileSync(resolve('../tests/fixtures/particles-lever.json'), 'utf8'));
  await page.addInitScript(payload => Object.assign(window, {__capture:{payload,media:{}}}),
    {title:'Matter',language:'en',blocks});
  await page.emulateMedia({reducedMotion:'reduce'});
  await page.goto('/e2e/fixtures/rich-layouts/index.html?surface=embedded');
  const [matter,lever] = [0,1].map(i=>page.locator('.native-model').nth(i));
  for (const name of ['Solid','Liquid','Gas']) {
    const radio = matter.getByRole('radio',{name});
    await radio.check();
    expect(await radio.evaluate(inlineControl)).toBe(true);
    await expect(matter.locator('svg circle[r="9"]')).toHaveCount(24);
  }
  await matter.getByRole('checkbox').check();
  await expect(matter).toContainText('faster');
  expect(await matter.getByRole('checkbox').evaluate(inlineControl)).toBe(true);
  await expect(lever).toContainText('Balanced: 4 N × 2 m = 2 N × 4 m = 8 N·m');
  await lever.getByRole('slider').last().press('ArrowLeft');
  await expect(lever).toContainText('Left side drops: 8 N·m > 6 N·m');
  await lever.getByRole('slider').last().press('Home');
  await expect(lever).toContainText('Left side drops');
  await lever.getByRole('slider').first().press('End');
  await expect(lever).toContainText('Balanced');
  await lever.getByRole('slider').last().press('End');
  await expect(lever).toContainText('Right side drops');
});

test('orbit and rope: step motion and compare at fixed mass or speed', async ({page}) => {
  const blocks = JSON.parse(readFileSync(resolve('../tests/fixtures/orbit-waves.json'), 'utf8'));
  await page.addInitScript(payload => Object.assign(window, {__capture:{payload,media:{}}}),
    {title:'Motion',language:'en',blocks});
  await page.emulateMedia({reducedMotion:'reduce'});
  await page.goto('/e2e/fixtures/rich-layouts/index.html?surface=embedded');
  const [orbit,wave] = [0,1].map(i=>page.locator('.native-model').nth(i));
  await expect(orbit).toContainText('5.2');
  await orbit.getByRole('slider').first().press('End');
  await expect(orbit).toContainText('Period (years): 8');
  await orbit.getByRole('slider').last().press('End');
  await expect(orbit).toContainText('Period (years): 4');
  await wave.getByRole('slider').first().press('Home');
  await expect(wave).toContainText('Wavelength: 2 m');
  await wave.getByRole('slider').last().press('End');
  await expect(wave).toContainText('Wavelength: 1 m');
  const rope = wave.locator('polyline').first();
  const initial = await rope.getAttribute('points');
  await wave.getByRole('button',{name:'Step forward'}).click();
  await expect(rope).not.toHaveAttribute('points', initial!);
});

test('model flow continues, responds to current and respects visibility and motion', async ({page}) => {
  await page.addInitScript(payload => Object.assign(window, {__capture:{payload,media:{}}}),
    {title:'Flow',blocks:[models[0], ...Array(4).fill(models[1])]});
  await page.emulateMedia({reducedMotion:'no-preference'});
  await page.goto('/e2e/fixtures/rich-layouts/index.html?surface=embedded');
  const lamp = page.locator('.native-model').first();
  await lamp.scrollIntoViewIfNeeded();
  const flow = lamp.locator('.drift').first();
  await expect(flow).toHaveCSS('animation-iteration-count','infinite');
  await expect(flow).toHaveCSS('animation-play-state','running');
  const duration = () => flow.evaluate(el => parseFloat(getComputedStyle(el).animationDuration));
  const initial = await duration();
  await lamp.getByRole('slider').first().press('End');
  expect(await duration()).toBeCloseTo(initial / 2);
  await page.locator('.native-model').last().scrollIntoViewIfNeeded();
  await expect(flow).toHaveCSS('animation-play-state','paused');
  await lamp.getByRole('button',{name:'Switch'}).click();
  await expect(lamp.getByRole('checkbox')).not.toBeChecked();
  expect(await lamp.getByRole('checkbox').evaluate(inlineControl)).toBe(true);
  await lamp.getByRole('checkbox').check();
  await expect(flow).toHaveCSS('animation-play-state','running');
  await page.emulateMedia({reducedMotion:'reduce'});
  await expect(flow).toHaveCSS('animation-name','none');
});

test('model keyboard changes and print comparisons', async ({ page }) => {
  await page.addInitScript(payload => Object.assign(window, { __capture: { payload, media: {} } }),
    { title: 'Models', blocks: models });
  await page.goto('/e2e/fixtures/rich-layouts/index.html?surface=embedded');
  const sections = page.locator('.native-model');
  const lamp = sections.nth(0), bar = sections.nth(1), process = sections.nth(2);
  await expect(lamp.getByRole('status')).toContainText('1 A · 6 W');
  await lamp.getByRole('slider').first().press('End');
  await expect(lamp.getByRole('status')).toContainText('2 A · 24 W');
  await lamp.getByRole('checkbox').press('Space');
  await expect(lamp.getByRole('status')).toContainText('0 A · 0 W');
  await expect(bar.getByRole('status')).toContainText('2/4 — equal');
  await bar.getByRole('slider').last().press('ArrowRight');
  await expect(bar.getByRole('status')).toContainText('3/4 — more');
  await process.getByText('Next').press('Enter');
  await expect(process.getByRole('status')).toContainText('Read the draft.');
  await process.getByText('Back').click();
  await expect(process.getByRole('status')).toContainText('Prepare a draft.');
  await process.getByText('2. Check').click();
  await expect(process.getByRole('status')).toContainText('Read the draft.');
  await page.emulateMedia({media:'print'});
  await expect(lamp.locator('svg:visible')).toHaveCount(2);
  await expect(process.locator('li p:visible')).toHaveCount(2);
});

test('Single HTML and Live app stay local and grade in Czech', async ({ page }, info) => {
  execFileSync('../.venv/bin/python', ['-c', render, info.outputPath('.')], { input: JSON.stringify(quiz) });
  const requests: string[] = [];
  await page.route(/^https?:/, route => {
    requests.push(route.request().url());
    return route.abort();
  });
  for (const name of ['single','live']) {
    const file = info.outputPath(`${name}.html`);
    const html = readFileSync(file, 'utf8');
    expect(html.includes('Leží na Vltavě')).toBe(false);
    await page.goto(pathToFileURL(file).href);
    const section = page.locator('.practice').first();
    await expect(section).toBeVisible();
    if (name === 'live') await expect(page.getByText('42', { exact: true }).first()).toBeVisible();
    await section.getByRole('textbox').first().fill('0,32');
    await section.getByText('Zkontrolovat').nth(2).click();
    await expect(section).toContainText('Správně.');
    await section.getByText('Zkusit znovu').click();
    await expect(section).not.toContainText('The threes repeat');
  }
  expect(requests).toEqual([]);
});

test('opt-in math renders in Markdown and offline worksheets without external requests', async ({page}, info) => {
  const content = String.raw`**Compare** \(\frac{1}{2}\) and $3.

$$
S=k_B\ln\Omega
$$`;
  await page.addInitScript(payload => Object.assign(window, { __capture: {payload, media:{}} }),
    {title:'Review', blocks:[{type:'markdown', math:true, content}]});
  await page.goto('/e2e/fixtures/rich-layouts/index.html?surface=embedded');
  await expect(page.locator('.rich-markdown math mfrac').first()).toBeAttached();
  await expect(page.locator('.rich-markdown .katex').first()).toHaveCSS('white-space','nowrap');
  await expect(page.locator('.rich-markdown .katex-display').first()).toBeVisible();
  await expect(page.locator('.rich-markdown strong').first()).toHaveText('Compare');
  const mathQuiz = structuredClone(quiz);
  mathQuiz.math = true;
  mathQuiz.questions[0].prompt = content;
  execFileSync('../.venv/bin/python', ['-c', render, info.outputPath('.')], { input: JSON.stringify(mathQuiz) });
  const requests: string[] = [];
  await page.route(/^https?:/, route => {
    requests.push(route.request().url());
    return route.abort();
  });
  for (const name of ['single','live']) {
    const file = info.outputPath(`${name}.html`);
    await page.goto(pathToFileURL(file).href);
    await expect(page.locator('.practice legend math mfrac').first()).toBeAttached();
    await expect(page.locator('.practice legend .katex-html').first()).toBeVisible();
    await page.screenshot({path:info.outputPath(`${name}.png`)});
  }
  expect(requests).toEqual([]);
});
