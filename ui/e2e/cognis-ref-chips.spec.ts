import { expect, test, type Page } from '@playwright/test';

const WORKER = 'mconv_c9431447f7e6412792fa7e53';
const MOCKUP = 'art_93a0de5f728e43f99311a6e98c8faae3';
const BRIEF = `task_${'7'.repeat(32)}`;
const OLD = `task_${'0'.repeat(32)}`;
const FAR = `proj_${'f'.repeat(32)}`;
const MAIN = `conv_${'a'.repeat(32)}`;
const avatar = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" fill="#0f766e"/>'
  + '<text x="16" y="21" font-size="14" text-anchor="middle" fill="#fff" font-family="sans-serif">L</text></svg>';

async function serveReferences(page: Page, requests: string[][], worker = { status: 'running' }) {
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: {
    email: 'reader@example.com', name: 'Reader', role: 'user', is_active: true,
    force_password_change: false, mfa_enabled: false,
  } }));
  await page.routeWebSocket('**/api/ws', (socket) => {
    socket.send(JSON.stringify({ type: 'authenticated' }));
    socket.onMessage((message) => {
      if (JSON.parse(String(message)).type === 'ping') socket.send(JSON.stringify({ type: 'pong' }));
    });
  });
  await page.route('**/api/v1/link-previews', async (route) => {
    const links = route.request().postDataJSON().links as string[];
    requests.push(links);
    await route.fulfill({ json: { items: links.map((link) => {
      const empty = { link, app: null, document: null, object: null };
      if (link === WORKER) return {
        ...empty, available: true, kind: 'managed_conversation', open_href: `/chat/conv_${'b'.repeat(32)}`,
        object: { kind: 'managed_conversation', id: WORKER, title: 'Round 3: dashboard switcher', status: worker.status,
          agent: { agent_id: 'agent_laforge', name: 'LaForge', avatar_url: `data:image/svg+xml;utf8,${encodeURIComponent(avatar)}` },
          parent_title: null, next_run_at: null, timezone: null, icon: 'lucide:monitor', agent_main_chat: false },
      };
       if (link === MAIN) return {
         ...empty, available: true, kind: 'conversation', open_href: `/chat/${MAIN}`,
         object: { kind: 'conversation', id: MAIN, title: 'LaForge', status: null,
           agent: { agent_id: 'agent_laforge', name: 'LaForge', avatar_url: `data:image/svg+xml;utf8,${encodeURIComponent(avatar)}` },
           parent_title: null, next_run_at: null, timezone: null, icon: null, agent_main_chat: true },
       };
       if (link === MOCKUP) return {
        ...empty, available: true, kind: 'document', open_href: `/d/${MOCKUP}`,
        document: { kind: 'artifact', id: MOCKUP, lineage_id: MOCKUP, title: 'Switcher mockups', format: 'html', icon: null },
      };
      if (link === BRIEF) return {
        ...empty, available: true, kind: 'task', open_href: `/tasks/${BRIEF}`,
        object: { kind: 'task', id: BRIEF, title: 'Weekly brief', status: 'failed', agent: null, parent_title: null, next_run_at: null, timezone: null, icon: null, agent_main_chat: false },
      };
      return { ...empty, available: false, kind: null, open_href: null };
    }) } });
  });
}

test('IDs in prose and inline code become chips; a code block and unreadable IDs stay text', async ({ page, context, browserName }) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  const requests: string[][] = [];
  await serveReferences(page, requests);
  await page.goto('/chat-deliverable-fixture?object-refs');

  const reply = page.locator('[data-message-role=assistant]').first();
  const workers = reply.getByRole('link', { name: 'Round 3: dashboard switcher, Running · LaForge' });
  // The worker is named twice in the reply: in inline code and in plain text.
  await expect(workers).toHaveCount(2);
  const worker = workers.first();
  await expect(worker).toBeVisible();
  await expect(worker).toHaveAttribute('href', `/chat/conv_${'b'.repeat(32)}`);
  // A chat shows its topic icon with the agent's avatar as a badge.
  await expect(worker.getByTestId('topic-icon')).toHaveAttribute('data-icon', 'monitor');
  await expect(worker.locator('img')).toHaveCount(1);
  await expect(reply.getByRole('link', { name: 'Switcher mockups, HTML' })).toHaveAttribute('href', `/d/${MOCKUP}`);
  await expect(reply.getByRole('link', { name: 'Weekly brief, Task · Failed' })).toHaveAttribute('href', `/tasks/${BRIEF}`);
  await expect(reply.locator(`cognis-ref[data-ref="${OLD}"]`)).toHaveAttribute('title', 'Not available');
  await expect(reply.locator('pre')).toContainText(BRIEF);
  await expect(reply.locator('pre [data-testid=cognis-ref-chip]')).toHaveCount(0);
  // An agent's main chat shows only the agent.
  const main = reply.getByRole('link', { name: 'LaForge, Conversation' });
  await expect(main).toHaveAttribute('href', `/chat/${MAIN}`);
  await expect(main.getByTestId('topic-icon')).toHaveCount(0);
  await expect(main.locator('img')).toHaveCount(1);
  await expect(reply.getByTestId('cognis-ref-chip')).toHaveCount(5);

  // Chips sit in the line: a paragraph with chips is as tall as its lines of text.
  const paragraphs = await reply.locator('p:has([data-testid=cognis-ref-chip])').evaluateAll((nodes) => nodes.map((node) => {
    const line = parseFloat(getComputedStyle(node).lineHeight);
    const lines = Math.round(node.getBoundingClientRect().height / line);
    return { lines, height: node.getBoundingClientRect().height, expected: lines * line };
  }));
  expect(paragraphs).toHaveLength(4);
  for (const paragraph of paragraphs) expect(paragraph.height).toBeCloseTo(paragraph.expected, 0);

  // Hover shows the ID with a copy button.
  // Playwright's WebKit cannot grant clipboard reads, so only Chromium reads the copied text back.
  if (browserName === 'chromium') await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await worker.hover();
  const card = page.getByRole('tooltip');
  await expect(card).toContainText(WORKER);
  await card.getByRole('button', { name: 'Copy ID' }).click();
  await expect(card.getByRole('button', { name: 'Copied' })).toBeVisible();
  if (browserName === 'chromium') expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(WORKER);

  // Only what is near the screen was asked, once for every ID.
  expect(requests).toHaveLength(1);
  expect(new Set(requests[0])).toEqual(new Set([WORKER, MOCKUP, BRIEF, OLD, MAIN]));
  expect(requests[0]).toHaveLength(5);

  // An ID far below is asked when it is scrolled to.
  const far = reply.locator(`cognis-ref[data-ref="${FAR}"]`);
  await expect(far).not.toHaveAttribute('data-state', /.+/);
  await far.scrollIntoViewIfNeeded();
  await expect(far).toHaveAttribute('title', 'Not available');
  expect(requests.slice(1)).toEqual([[FAR]]);
  expect(errors).toEqual([]);
});

test('a conversation chip on screen follows the conversation state with one request for all its copies', async ({ page }) => {
  await page.clock.install();
  const requests: string[][] = [];
  const worker = { status: 'running' };
  await serveReferences(page, requests, worker);
  await page.goto('/chat-deliverable-fixture?object-refs');
  const reply = page.locator('[data-message-role=assistant]').first();
  await expect(reply.getByRole('link', { name: 'Round 3: dashboard switcher, Running · LaForge' })).toHaveCount(2);
  const asked = requests.length;

  worker.status = 'idle';
  await page.clock.runFor(21_000);
  await expect(reply.getByRole('link', { name: 'Round 3: dashboard switcher, Idle · LaForge' })).toHaveCount(2);
  // One request refreshes every conversation on screen, each once.
  const refreshed = requests.slice(asked);
  expect(refreshed).toHaveLength(1);
  expect(refreshed[0].toSorted()).toEqual([MAIN, WORKER].toSorted());
});

for (const theme of ['light', 'dark'] as const) {
  for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    test(`Filip's two examples at ${viewport.width}px in ${theme}`, async ({ page }, info) => {
      test.skip(info.project.name !== 'chromium', 'Captures come from one engine.');
      await page.setViewportSize(viewport);
      await page.emulateMedia({ colorScheme: theme, reducedMotion: 'reduce' });
      await serveReferences(page, []);
      await page.goto('/chat-deliverable-fixture?object-refs=examples&narrow');
      const reply = page.locator('[data-message-role=assistant]').first();
      await expect(reply.getByTestId('cognis-ref-chip')).toHaveCount(2);
      await expect(reply.locator('[data-testid=topic-icon][data-icon=monitor]')).toHaveCount(1);
      await expect.poll(() => reply.locator('img').first().evaluate((node: HTMLImageElement) => node.complete && node.naturalWidth > 0)).toBe(true);
      for (const chip of await reply.getByTestId('cognis-ref-chip').all()) {
        const box = (await chip.boundingBox())!;
        expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
      }
      await reply.screenshot({ path: info.outputPath(`cognis-ref-chips-${viewport.width}-${theme}.png`) });
    });
  }
}
