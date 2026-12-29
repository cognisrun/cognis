import { expect, test, type Page } from '@playwright/test';

// The intake action input on a fixture page: the chat composer, link chips, files and a voice note.
// Action, upload and speech-to-text routes are answered here (the HTTP boundary).

async function serve(page: Page) {
  const posted: Record<string, unknown>[] = [];
  const calls: string[] = [];
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    calls.push(`${method} ${url.pathname}`);
    if (url.pathname.includes('/uploads/')) {
      const slot = url.searchParams.get('slot') ?? '0';
      return route.fulfill({ json: {
        artifact_id: 'art_' + String(slot).repeat(32).slice(0, 32).padEnd(32, '0'),
        filename: url.searchParams.get('filename'), mime_type: 'text/plain', size_bytes: 5,
      } });
    }
    if (url.pathname.endsWith('/runs') && method === 'POST') {
      const body = route.request().postDataJSON();
      posted.push(body);
      return route.fulfill({ json: {
        run_id: 'run_1', deliverable_id: 'dlv_' + 'f'.repeat(32), action: 'add', triggered_by: 'user:owner@example.org',
        surface: 'owner', guest_label: null, status: 'queued', outcome_summary: null, error: null, task_id: null,
        submission_id: null, created_at: '2026-12-24T00:00:00Z', completed_at: null, conversation_id: null,
        share_id: null, inputs: body.inputs, params: {}, steps: [], owner_attention: null,
      } });
    }
    if (url.pathname.endsWith('/artifacts/upload')) {
      return route.fulfill({ json: { artifact_id: 'art_' + 'v'.repeat(32), mime_type: 'audio/webm', filename: 'voice.webm', size_bytes: 5 } });
    }
    if (url.pathname.endsWith('/stt/transcribe')) return route.fulfill({ json: { text: 'Ask the printer vendor for a quote.' } });
    // Live data and the action run list share one answer, as the controller's view payload would.
    return route.fulfill({ json: {
      deliverable_id: 'dlv_' + 'f'.repeat(32), source_vector: {}, params: {}, options: {}, invalid_params: [], blocks: {},
      evaluated_at: '2026-12-24T00:00:00Z', evaluator_version: 'rich-data-1',
      items: [], pending: [], can_act: true, can_inspect: true,
    } });
  });
  return { posted, calls };
}

for (const width of [1366, 390]) {
  test(`intake takes text, a pasted link and files at ${width}px`, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 900 });
    const errors: string[] = [];
    page.on('pageerror', error => errors.push(error.message));
    const { posted } = await serve(page);
    await page.goto('/e2e/fixtures/rich-intake/index.html');
    const box = page.getByRole('textbox', { name: 'Request' });
    await expect(box).toBeVisible({ timeout: 60_000 });
    await box.fill('Quote for 40 new chairs before Friday.');
    await box.evaluate(element => {
      const data = new DataTransfer();
      data.setData('text/plain', 'https://example.org/chairs/spec');
      element.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
    });
    await expect(page.getByRole('button', { name: 'Remove link https://example.org/chairs/spec' })).toBeVisible();
    await page.locator('input[type="file"]').first().setInputFiles([
      { name: 'floor-plan.txt', mimeType: 'text/plain', buffer: Buffer.from('plan') },
      { name: 'budget.txt', mimeType: 'text/plain', buffer: Buffer.from('budget') },
    ]);
    await expect(page.getByText('floor-plan.txt')).toBeVisible();
    await expect(page.getByText('budget.txt')).toBeVisible();
    // The composer fits the page: nothing scrolls sideways at phone width.
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: info.outputPath(`intake-${width}.png`), fullPage: true });

    await page.getByRole('button', { name: 'Add to the board', exact: true }).click();
    await expect.poll(() => posted.length).toBe(1);
    const request = (posted[0].inputs as Record<string, Record<string, unknown>>).request;
    expect(request.text).toBe('Quote for 40 new chairs before Friday.');
    expect(request.links).toEqual(['https://example.org/chairs/spec']);
    expect(request.files).toHaveLength(2);
    expect(errors).toEqual([]);
  });
}

test('a voice note is transcribed into the request before it is sent', async ({ page, context }) => {
  await context.grantPermissions(['microphone']);
  await page.setViewportSize({ width: 390, height: 900 });
  const { posted, calls } = await serve(page);
  await page.goto('/e2e/fixtures/rich-intake/index.html');
  const box = page.getByRole('textbox', { name: 'Request' });
  await expect(box).toBeVisible({ timeout: 60_000 });
  await page.getByRole('button', { name: /Record voice message/ }).click();
  await page.waitForTimeout(600);
  await page.getByRole('button', { name: 'Stop recording' }).click();
  await expect(box).toHaveValue('Ask the printer vendor for a quote.');
  expect(calls).toContain('POST /api/v1/stt/transcribe');
  await page.getByRole('button', { name: 'Add to the board', exact: true }).click();
  await expect.poll(() => posted.length).toBe(1);
  expect((posted[0].inputs as Record<string, Record<string, unknown>>).request).toEqual({
    text: 'Ask the printer vendor for a quote.', voice_text: 'Ask the printer vendor for a quote.',
  });
});
