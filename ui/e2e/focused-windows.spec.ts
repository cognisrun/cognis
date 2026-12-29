import { expect, test, type Page } from '@playwright/test';

/**
 * Focused windows on a dashboard: a chat and a document open at their text-column widths with every sidebar
 * collapsed, side by side at 1920 and as an edge stack at 1440; showing the chat inspector widens the window
 * instead of narrowing the chat, and overlays it when the window cannot grow; Contents stay closed inside a
 * window; chats the dashboard launches are placed the same way and keep a resized size across reloads.
 * Set FOCUSED_WINDOWS_SHOTS=<dir> to also write the light and dark captures.
 */
const SHOTS = process.env.FOCUSED_WINDOWS_SHOTS;
const OWNER = 'owner@cognis.test';
const SIDEBAR = 264;
const EDGE = 12;
const GAP = 12;

const paragraph = 'The quarter closed with steady usage across every team. Latency stayed inside the target for the whole period, '
  + 'and the two incidents in October were resolved within the hour. The plan for the next quarter keeps the same priorities.';
const markdown = ['# Quarterly report', '', paragraph, '', '## Usage', '', paragraph, '', paragraph, '', '## Reliability', '', paragraph,
  '', '## Next quarter', '', paragraph, '', paragraph].join('\n');
const libraryItem = (id: string, format: string) => ({
  id, kind: 'deliverable', title: 'Quarterly report', format, owner_email: OWNER, agent_id: 'agent-1', agent_name: 'Atlas',
  project_id: null, project_name: null, conversation_id: null, conversation_title: null, task_id: null, task_title: null,
  lineage_id: id, revision: 1, created_at: '2026-12-01T08:00:00Z', updated_at: '2026-12-01T08:00:00Z',
  size_bytes: 4000, status: 'final', origin: 'agent', is_readonly: false,
});
const payload = ({ type = 'report', ...metadata }: Record<string, unknown>) => ({
  version: 1, type, metadata: { toc: true, ...metadata }, blocks: [{ type: 'markdown', content: markdown }],
});
const documentMetadata: Record<string, Record<string, unknown>> = {
  dlv_focus: {}, dlv_wide: { canvas: 'wide' }, dlv_board: { type: 'dashboard' },
};

async function mockApi(page: Page): Promise<void> {
  await page.route((url) => url.pathname.startsWith('/api/'), async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const conversationId = path.match(/\/conversations\/(conv_[a-z]+)/)?.[1] ?? 'conv_focus';
    const scope = { kind: 'conversation', key: `conversation:${conversationId}`, conversation_id: conversationId };
    const conversation = { conversation_id: conversationId, agent_id: 'agent-1', title: 'Release notes',
      active_session_id: 'sess_focus', status: 'active', has_active_turn: false };
    const message = (index: number) => ({
      id: `message:${index}`, message_id: `m${index}`, kind: 'message', role: index % 2 ? 'assistant' : 'user',
      sort_key: `0000:${String(index).padStart(15, '0')}:000000:02:000000000`, source_refs: [], stable: true, partial: false,
      attachments: [], content: index % 2 ? paragraph : 'How did the quarter go?',
    });
    const library = path.match(/\/library\/items\/deliverable\/([^/]+)$/);
    let body: unknown = { items: [], threads: [], data: [], media: [], can_act: false, can_inspect: false };
    if (path.endsWith('/auth/me')) body = { email: OWNER, role: 'user' };
    else if (library) body = libraryItem(library[1], 'rich');
    else if (path.includes('/library/') && path.endsWith('/content')) {
      const id = Object.keys(documentMetadata).find((candidate) => path.includes(candidate)) ?? 'dlv_focus';
      body = { deliverable_id: id, title: 'Quarterly report', format: 'rich', status: 'final',
        lineage_id: id, revision: 1, latest_deliverable_id: id, latest_revision: 1, revision_count: 1, is_latest: true,
        content: markdown, rich_payload: payload(documentMetadata[id]) };
    } else if (path.endsWith('/revisions')) body = { revisions: [] };
    else if (path.endsWith('/details')) body = { data: [], media: [], size_bytes: 4000, can_view_source: false, source: null, errors: {} };
    else if (path.endsWith('/snapshot')) body = {
      schema_version: 2, projection_version: 'focused', scope, conversation,
      timeline: { items: Array.from({ length: 6 }, (_, index) => message(index)), has_more_before: false, before_cursor: null },
      state: { state_version: 1, active_turn: {}, pending: {}, capabilities: [], active_session: { session_id: 'sess_focus', status: 'active' } },
      queue: { messages: [], queued_count: 0 }, runtime: null, cursor: 'cursor:focus', server_time: '',
    };
    else if (path.endsWith('/sync')) body = {
      schema_version: 2, projection_version: 'focused', scope, conversation_id: conversationId, cursor_before: 'cursor:focus',
      cursor_after: 'cursor:focus', ops: [], has_more: false, reset_required: false, runtime: null, server_time: '',
    };
    else if (path.endsWith('/timeline')) body = {
      schema_version: 2, projection_version: 'focused', scope, conversation_id: conversationId, items: [],
      before_cursor: null, has_more_before: false, server_time: '',
    };
    else if (path.endsWith('/activity-overview')) body = {
      schema_version: 2, projection_version: 'focused', scope, root_key: 'root', workstreams: [],
      summary: { mutations: 0, commands: 0, changed_files: 0, artifacts: 0 }, recent: {}, graph_fingerprint: 'focused',
      graph_truncated: false, materialization: { state: 'live', lag_count: 0, failure_count: 0 },
    };
    else if (/\/conversations\/[^/]+$/.test(path)) body = conversation;
    else if (path.endsWith('/agents/agent-1')) body = { agent_id: 'agent-1', name: 'Writer' };
    else if (['/sessions', '/models', '/interactions', '/todos', '/notifications', '/agents'].some((suffix) => path.endsWith(suffix))) body = [];
    await route.fulfill({ json: body });
  });
}

type Box = { x: number; y: number; width: number; height: number };
const box = async (page: Page, testId: string): Promise<Box> => (await page.getByTestId(testId).boundingBox())!;

/** The box once it stops changing: windows and the inspector animate in. */
async function settled(page: Page, locate: () => Promise<Box>): Promise<Box> {
  // Unchanged across three samples: under load one stalled frame can repeat a value mid-transition.
  let previous = await locate();
  let unchanged = 0;
  for (let attempt = 0; attempt < 60; attempt += 1) {
    await page.waitForTimeout(100);
    const next = await locate();
    unchanged = JSON.stringify(next) === JSON.stringify(previous) ? unchanged + 1 : 0;
    if (unchanged === 3) return next;
    previous = next;
  }
  throw new Error('the box kept changing');
}

/** The safe width the fixture leaves right of its 264 px app sidebar, with the workspace's 12 px edges. */
const safeX = SIDEBAR + EDGE;
const safeWidth = (viewport: number) => viewport - SIDEBAR - 2 * EDGE;

const CHAT_TEXT = 'article.chat-message-assistant .chat-markdown > p';
const DOCUMENT_TEXT = '.rich-markdown > p';

/** The text columns as rendered: their `70ch` measure and their actual width. */
async function columns(page: Page): Promise<{ chat: { measure: number; width: number }; document: { measure: number; width: number } }> {
  return page.evaluate(([chat, documentText]) => {
    const column = (selector: string) => {
      const element = document.querySelector(selector)!;
      // 70ch at the paragraph's own font, independent of any max-width the theme applies.
      const probe = document.createElement('span');
      probe.style.cssText = 'position:absolute;visibility:hidden;width:70ch';
      element.appendChild(probe);
      const measure = probe.getBoundingClientRect().width;
      probe.remove();
      return { measure, width: element.getBoundingClientRect().width };
    };
    return { chat: column(chat), document: column(documentText) };
  }, [CHAT_TEXT, DOCUMENT_TEXT]);
}

/**
 * The width a text column gets when its window is as wide as the screen allows: the column's own cap. A focused
 * window must give the column exactly this, and no more.
 */
const resizeWindow = (page: Page, key: string, width: number, height: number) => page.evaluate(([windowKey, w, h]) => {
  (window as unknown as { __manager: { resize(k: string, w: number, h: number): void } }).__manager
    .resize(windowKey as string, w as number, h as number);
}, [key, width, height] as const);

async function fullColumn(page: Page, key: string, selector: string): Promise<number> {
  const before = await settled(page, () => box(page, `workspace-window-${key}`));
  const resize = (width: number, height: number) => resizeWindow(page, key, width, height);
  await resize(10_000, before.height);
  await settled(page, () => box(page, `workspace-window-${key}`));
  const wide = await page.locator(selector).first().evaluate((node) => node.getBoundingClientRect().width);
  await resize(before.width, before.height);
  await settled(page, () => box(page, `workspace-window-${key}`));
  // Every theme caps the column (Paper at the message font's 70ch, wider than its prose font's).
  expect(wide).toBeLessThan(safeWidth(page.viewportSize()!.width) - 100);
  return wide;
}

/**
 * How much the text column narrows when its window is 4 px narrower. A window as wide as its column and chrome
 * gives up those pixels from the column; a window with width to spare does not.
 */
async function columnGivesWay(page: Page, key: string, selector: string): Promise<number> {
  const before = await settled(page, () => box(page, `workspace-window-${key}`));
  const width = () => page.locator(selector).first().evaluate((node) => node.getBoundingClientRect().width);
  const column = await width();
  await resizeWindow(page, key, before.width - 4, before.height);
  await settled(page, () => box(page, `workspace-window-${key}`));
  const narrower = await width();
  await resizeWindow(page, key, before.width, before.height);
  await settled(page, () => box(page, `workspace-window-${key}`));
  return column - narrower;
}

async function openFocused(page: Page, query = ''): Promise<void> {
  await mockApi(page);
  await page.goto(`/?scenario=focused${query}`);
  await expect(page.locator('[data-fixture-ready="true"]')).toHaveCount(1);
  await expect(page.locator(CHAT_TEXT).first()).toBeVisible();
  await expect(page.locator(DOCUMENT_TEXT).first()).toBeVisible();
}

for (const viewport of [{ width: 1440, height: 900 }, { width: 1920, height: 1080 }]) {
  test.describe(`at ${viewport.width}`, () => {
    test.use({ viewport });

    test('a chat and a document open at their text columns with collapsed sidebars', async ({ page }) => {
      const errors: string[] = [];
      page.on('pageerror', (error) => errors.push(error.message));
      // A reader who once opened Contents and Details elsewhere still gets them closed in a new window.
      await page.addInitScript(() => localStorage.setItem('cognis.document.panels.v2', JSON.stringify({ contents: true, details: true })));
      await openFocused(page);
      const chat = await settled(page, () => box(page, 'workspace-window-conversation:conv_focus'));
      const doc = await settled(page, () => box(page, 'workspace-window-deliverable:dlv_focus'));
      const text = await columns(page);
      const safe = safeWidth(viewport.width);
      if (viewport.width === 1920) {
        // Side by side, centred as a pair with a 12 px gap.
        const left = Math.round(safeX + (safe - chat.width - GAP - doc.width) / 2);
        expect(chat.x).toBe(left);
        expect(doc.x).toBe(left + chat.width + GAP);
      } else {
        // The edge stack: the chat at the left edge, the document at the right edge, overlapping.
        expect(chat.x).toBe(safeX);
        expect(doc.x).toBe(safeX + safe - doc.width);
        expect(doc.x).toBeLessThan(chat.x + chat.width);
      }
      expect(chat.y).toBe(doc.y);
      expect(chat.height).toBe(doc.height);
      await expect(page.locator('[data-testid^="dashboard-conversation-inspector-"]')).toHaveCount(0);
      await expect(page.getByTestId('document-sidebar')).toHaveCount(0);
      await expect(page.getByTestId('workspace-window-chat-controls-conversation:conv_focus').getByTestId('chat-header-info')).toHaveAttribute('aria-expanded', 'false');
      await expect(page.getByTestId('workspace-window-inspector-deliverable:dlv_focus')).toHaveAttribute('aria-expanded', 'false');
      await expect(page.locator('aside.rich-toc button[aria-label="Close table of contents"]')).toHaveCount(0);
      await expect(page.getByRole('button', { name: 'Open table of contents' })).toHaveAttribute('aria-expanded', 'false');
      if (SHOTS) {
        for (const scheme of ['light', 'dark'] as const) {
          await page.emulateMedia({ colorScheme: scheme });
          await page.waitForTimeout(300);
          await page.screenshot({ path: `${SHOTS}/focused-${viewport.width}-${scheme}.png` });
        }
      }
      // Each column gets its full width, and the window adds nothing beyond its chrome (a pixel of rounding).
      const chatFull = await fullColumn(page, 'conversation:conv_focus', CHAT_TEXT);
      const documentFull = await fullColumn(page, 'deliverable:dlv_focus', DOCUMENT_TEXT);
      expect(text.chat.width).toBeGreaterThanOrEqual(chatFull - 0.5);
      expect(text.chat.width).toBeLessThan(chatFull + 1.5);
      expect(text.document.width).toBeGreaterThanOrEqual(documentFull - 0.5);
      expect(text.document.width).toBeLessThan(documentFull + 1.5);
      expect(await columnGivesWay(page, 'conversation:conv_focus', CHAT_TEXT)).toBeGreaterThan(2);
      expect(await columnGivesWay(page, 'deliverable:dlv_focus', DOCUMENT_TEXT)).toBeGreaterThan(2);
      expect(errors).toEqual([]);
    });

    test('showing the chat inspector grows the window and keeps the chat column', async ({ page }) => {
      await openFocused(page);
      // In the edge stack the document sits on top of the chat's title bar; bring the chat forward first.
      await page.getByTestId('workspace-window-drag-conversation:conv_focus').click({ position: { x: 40, y: 12 } });
      const before = await settled(page, () => box(page, 'workspace-window-conversation:conv_focus'));
      const column = (await columns(page)).chat.width;
      await page.getByTestId('workspace-window-chat-controls-conversation:conv_focus').getByTestId('chat-header-info').click();
      const inspector = page.locator('[data-testid$="-desktop"][data-testid^="dashboard-conversation-inspector-"]');
      await expect(inspector).toBeVisible();
      const inspectorBox = await settled(page, async () => (await inspector.boundingBox())!);
      const after = await settled(page, () => box(page, 'workspace-window-conversation:conv_focus'));
      expect(after.width).toBeCloseTo(before.width + inspectorBox.width, 0);
      expect((await columns(page)).chat.width).toBe(column);
      expect(after.x).toBeGreaterThanOrEqual(safeX);
      expect(after.x + after.width).toBeLessThanOrEqual(safeX + safeWidth(viewport.width));
      if (SHOTS) {
        for (const scheme of ['light', 'dark'] as const) {
          await page.emulateMedia({ colorScheme: scheme });
          await page.waitForTimeout(300);
          await page.screenshot({ path: `${SHOTS}/inspector-${viewport.width}-${scheme}.png` });
        }
      }
      // Hiding it gives the width back.
      await page.getByTestId('workspace-window-chat-controls-conversation:conv_focus').getByTestId('chat-header-info').click();
      await page.waitForTimeout(200);
      expect(await settled(page, () => box(page, 'workspace-window-conversation:conv_focus'))).toEqual(before);
      // Shown again, moved, then hidden: the window gives back the width it grew by where it now is.
      await page.getByTestId('workspace-window-chat-controls-conversation:conv_focus').getByTestId('chat-header-info').click();
      const grown = await settled(page, () => box(page, 'workspace-window-conversation:conv_focus'));
      expect(grown.width).toBeCloseTo(before.width + inspectorBox.width, 0);
      const handle = await box(page, 'workspace-window-drag-conversation:conv_focus');
      await page.mouse.move(handle.x + 60, handle.y + handle.height / 2);
      await page.mouse.down();
      await page.mouse.move(handle.x + 90, handle.y + handle.height / 2, { steps: 4 });
      await page.mouse.move(handle.x + 100, handle.y + handle.height / 2, { steps: 2 });
      await page.mouse.up();
      const moved = await settled(page, () => box(page, 'workspace-window-conversation:conv_focus'));
      expect(moved.x).not.toBe(grown.x);
      await page.getByTestId('workspace-window-chat-controls-conversation:conv_focus').getByTestId('chat-header-info').click();
      await page.waitForTimeout(200);
      expect(await settled(page, () => box(page, 'workspace-window-conversation:conv_focus')))
        .toEqual({ ...moved, width: before.width });
    });

    test('chats the dashboard launches open beside each other like any window', async ({ page }) => {
      await mockApi(page);
      await page.goto('/?scenario=dashboard');
      await expect(page.locator('[data-fixture-ready="true"]')).toHaveCount(1);
      await expect(page.locator(CHAT_TEXT).first()).toBeVisible();
      const first = await settled(page, () => box(page, 'workspace-window-conversation:conv_focus'));
      const second = await settled(page, () => box(page, 'workspace-window-conversation:conv_two'));
      const safe = safeWidth(viewport.width);
      expect(second.width).toBe(first.width);
      if (viewport.width === 1920) {
        const left = Math.round(safeX + (safe - 2 * first.width - GAP) / 2);
        expect([first.x, second.x]).toEqual([left, left + first.width + GAP]);
      } else {
        expect([first.x, second.x]).toEqual([safeX, safeX + safe - second.width]);
      }
      expect(first.y).toBe(second.y);
    });
  });
}

test.describe('at 1100', () => {
  test.use({ viewport: { width: 1100, height: 800 } });

  test('an inspector with no room to grow overlays the chat and keeps its column', async ({ page }) => {
    await openFocused(page);
    await page.getByTestId('workspace-window-drag-conversation:conv_focus').click({ position: { x: 40, y: 12 } });
    const before = await settled(page, () => box(page, 'workspace-window-conversation:conv_focus'));
    const column = (await columns(page)).chat.width;
    await page.getByTestId('workspace-window-chat-controls-conversation:conv_focus').getByTestId('chat-header-info').click();
    await expect(page.locator('[data-testid^="dashboard-conversation-inspector-"]').first()).toBeVisible();
    await page.waitForTimeout(300);
    expect(await settled(page, () => box(page, 'workspace-window-conversation:conv_focus'))).toEqual(before);
    expect((await columns(page)).chat.width).toBe(column);
  });
});

test.describe('reload', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test('a chat the user resized keeps its size across a reload and a text-size change', async ({ page }) => {
    await mockApi(page);
    await page.goto('/?scenario=dashboard');
    await expect(page.locator('[data-fixture-ready="true"]')).toHaveCount(1);
    await settled(page, () => box(page, 'workspace-window-conversation:conv_focus'));
    // In the edge stack the second chat covers the first one's grip; bring the first forward.
    await page.getByTestId('workspace-window-drag-conversation:conv_focus').click({ position: { x: 40, y: 12 } });
    // Resized with the window's own handle.
    const frame = await box(page, 'workspace-window-conversation:conv_focus');
    const grip = page.getByTestId('workspace-window-resize-conversation:conv_focus');
    const gripBox = (await grip.boundingBox())!;
    await page.mouse.move(gripBox.x + gripBox.width / 2, gripBox.y + gripBox.height / 2);
    await page.mouse.down();
    await page.mouse.move(gripBox.x + gripBox.width / 2 + 60, gripBox.y + gripBox.height / 2 - 120, { steps: 6 });
    await page.mouse.up();
    const resized = await settled(page, () => box(page, 'workspace-window-conversation:conv_focus'));
    expect(resized.width).toBe(frame.width + 60);
    await page.reload();
    await expect(page.locator('[data-fixture-ready="true"]')).toHaveCount(1);
    expect(await settled(page, () => box(page, 'workspace-window-conversation:conv_focus'))).toEqual(resized);
    const sizing = () => page.evaluate(() => (window as unknown as {
      __manager: { snapshot(): { key: string; sizing: string }[] };
    }).__manager.snapshot().find((item) => item.key === 'conversation:conv_focus')?.sizing);
    expect(await sizing()).toBe('user');
    // A text-size change refits default-sized windows only.
    await page.evaluate(() => { document.documentElement.dataset.themeFamily = 'paper'; });
    await page.waitForTimeout(300);
    expect(await settled(page, () => box(page, 'workspace-window-conversation:conv_focus'))).toEqual(resized);
  });

  test('a chat whose inspector was open comes back with it, grown by the inspector\'s own width', async ({ page }) => {
    await mockApi(page);
    // The reader made the inspector wider earlier; the window grows by that width, not the default one.
    await page.addInitScript(() => window.localStorage.setItem('cognis.dashboardConversationInspector.width.v1', '420'));
    await page.goto('/?scenario=dashboard');
    await expect(page.locator('[data-fixture-ready="true"]')).toHaveCount(1);
    const key = 'conversation:conv_focus';
    await page.getByTestId(`workspace-window-drag-${key}`).click({ position: { x: 40, y: 12 } });
    const before = await settled(page, () => box(page, `workspace-window-${key}`));
    await page.getByTestId(`workspace-window-chat-controls-${key}`).getByTestId('chat-header-info').click();
    const inspector = page.locator(
      `[data-testid="workspace-window-${key}"] [data-testid$="-desktop"][data-testid^="dashboard-conversation-inspector-"]`,
    );
    await expect(inspector).toBeVisible();
    const open = await settled(page, () => box(page, `workspace-window-${key}`));
    const width = (await inspector.boundingBox())!.width;
    expect(width).toBeCloseTo(420, 0);
    expect(open.width).toBeCloseTo(before.width + width, 0);
    await page.reload();
    await expect(page.locator('[data-fixture-ready="true"]')).toHaveCount(1);
    await expect(inspector).toBeVisible();
    expect(await settled(page, () => box(page, `workspace-window-${key}`))).toEqual(open);
    // The other chat of the edge stack is on top again after the reload.
    await page.getByTestId(`workspace-window-drag-${key}`).click({ position: { x: 40, y: 12 } });
    await page.getByTestId(`workspace-window-chat-controls-${key}`).getByTestId('chat-header-info').click();
    await expect(inspector).toHaveCount(0);
    expect((await settled(page, () => box(page, `workspace-window-${key}`))).width).toBe(before.width);
  });
});

test.describe('documents', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  for (const id of ['dlv_wide', 'dlv_board']) {
    test(`a ${id === 'dlv_wide' ? 'wide-canvas' : 'dashboard'} document takes the full safe width`, async ({ page }) => {
      await openFocused(page, `&document=${id}`);
      await expect.poll(async () => (await box(page, `workspace-window-deliverable:${id}`)).width).toBe(safeWidth(1440));
      expect((await box(page, `workspace-window-deliverable:${id}`)).x).toBe(safeX);
    });
  }

  test('Contents stay closed in a window and opening them does not change the reader default', async ({ page }) => {
    await openFocused(page);
    const toggle = page.getByRole('button', { name: 'Open table of contents' });
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    const column = (await columns(page)).document.width;
    await toggle.click();
    await expect(page.locator('[aria-label="Close table of contents"], [aria-label="Open table of contents"][aria-expanded="true"]').first())
      .toBeVisible();
    await page.waitForTimeout(300);
    // Shown beside the text, Contents widen the window; shown over it, they take no width. The text keeps its column.
    expect((await columns(page)).document.width).toBe(column);
    expect(await page.evaluate(() => localStorage.getItem('cognis.document.panels.v2'))).toBeNull();
  });

  test('Details with no room to grow the window overlay the text', async ({ page }) => {
    await page.setViewportSize({ width: 1100, height: 800 });
    await openFocused(page);
    const key = 'deliverable:dlv_focus';
    const before = await settled(page, () => box(page, `workspace-window-${key}`));
    const column = (await columns(page)).document.width;
    await page.getByTestId(`workspace-window-inspector-${key}`).click();
    await expect(page.getByTestId('document-sidebar')).toBeVisible();
    await page.waitForTimeout(300);
    expect(await settled(page, () => box(page, `workspace-window-${key}`))).toEqual(before);
    expect((await columns(page)).document.width).toBe(column);
    // Over the text, not beside it.
    const text = (await page.locator(DOCUMENT_TEXT).first().boundingBox())!;
    const details = (await page.getByTestId('document-sidebar').boundingBox())!;
    expect(details.x).toBeLessThan(text.x + text.width);
  });

  test('Contents shown over the text move beside it once Details close and leave them room', async ({ page }) => {
    await openFocused(page);
    const key = 'deliverable:dlv_focus';
    const before = await settled(page, () => box(page, `workspace-window-${key}`));
    // At 1440 the room beside the document's column takes Details or Contents, not both.
    await page.getByTestId(`workspace-window-inspector-${key}`).click();
    const details = page.getByTestId('document-sidebar');
    await expect(details).toBeVisible();
    await expect(details).not.toHaveAttribute('data-overlay', 'true');
    expect((await settled(page, () => box(page, `workspace-window-${key}`))).width).toBeGreaterThan(before.width);
    await page.getByRole('button', { name: 'Open table of contents' }).click();
    await expect(page.locator('[data-contents-open="true"]')).toHaveCount(1);
    const docked = page.locator('.inline-toc-sidebar > aside.rich-toc');
    await expect(docked).toHaveCount(0);
    // The Contents drawer's backdrop takes pointer clicks; the window's own control still closes Details.
    await page.getByTestId(`workspace-window-inspector-${key}`).dispatchEvent('click');
    await expect(details).toHaveCount(0);
    await expect(docked).toBeVisible();
    const contentsWidth = await docked.evaluate((node) => (
      node.getBoundingClientRect().width + (Number.parseFloat(getComputedStyle(node.parentElement!).columnGap) || 0)
    ));
    expect((await settled(page, () => box(page, `workspace-window-${key}`))).width).toBeCloseTo(before.width + contentsWidth, 0);
  });

  test('Contents and Details shown beside the text grow the window by their width', async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await openFocused(page);
    const key = 'deliverable:dlv_focus';
    const before = await settled(page, () => box(page, `workspace-window-${key}`));
    const column = (await columns(page)).document.width;
    await page.getByRole('button', { name: 'Open table of contents' }).click();
    const contents = page.locator('.inline-toc-sidebar > aside.rich-toc');
    await expect(contents).toBeVisible();
    const contentsWidth = await contents.evaluate((node) => (
      node.getBoundingClientRect().width + (Number.parseFloat(getComputedStyle(node.parentElement!).columnGap) || 0)
    ));
    const withContents = await settled(page, () => box(page, `workspace-window-${key}`));
    expect(withContents.width).toBeCloseTo(before.width + contentsWidth, 0);
    expect((await columns(page)).document.width).toBe(column);
    // The text keeps the inset it has without Contents: the window grew by the Contents alone.
    const bodyPadding = () => page.locator(`[data-testid="workspace-window-${key}"] .rich-inline-document > .rich-body`)
      .evaluate((node) => getComputedStyle(node).paddingLeft);
    expect(Number.parseFloat(await bodyPadding())).toBeGreaterThan(0);
    await page.getByTestId(`workspace-window-inspector-${key}`).click();
    const details = page.getByTestId('document-sidebar');
    await expect(details).toBeVisible();
    expect(await details.evaluate((node) => getComputedStyle(node).position)).not.toBe('absolute');
    const detailsWidth = (await details.boundingBox())!.width;
    const withBoth = await settled(page, () => box(page, `workspace-window-${key}`));
    expect(withBoth.width).toBeCloseTo(before.width + contentsWidth + detailsWidth, 0);
    expect((await columns(page)).document.width).toBe(column);
    // Hiding both gives back exactly the width they added.
    await page.getByTestId(`workspace-window-inspector-${key}`).click();
    await page.locator('aside.rich-toc button[aria-label="Close table of contents"]').click();
    await page.waitForTimeout(300);
    expect(await settled(page, () => box(page, `workspace-window-${key}`))).toEqual(before);
  });

  // Paper has no avatar or bubble and its own prose font; Classic has both.
  for (const family of ['paper', 'classic'] as const) {
    test(`an open chat window follows the ${family} theme's text and fits its column`, async ({ page }) => {
      await openFocused(page);
      const key = 'conversation:conv_focus';
      await settled(page, () => box(page, `workspace-window-${key}`));
      // Switched while the window is open (the appearance store owns the attribute at load).
      await page.evaluate((value) => { document.documentElement.dataset.themeFamily = value; }, family);
      await page.waitForTimeout(200);
      await settled(page, () => box(page, `workspace-window-${key}`));
      const text = (await columns(page)).chat;
      const full = await fullColumn(page, key, CHAT_TEXT);
      expect(text.width).toBeGreaterThanOrEqual(full - 0.5);
      expect(text.width).toBeLessThan(full + 1.5);
    });
  }
});

// Window headers are plain glyph buttons with 44 px hit areas; rare actions live in the "…" menu, and find joins
// them when the window is narrow. Set FOCUSED_WINDOWS_SHOTS=<dir> to write the captures.
for (const [viewport, scheme] of [[{ width: 1366, height: 1024 }, 'dark'], [{ width: 1440, height: 900 }, 'light']] as const) {
  test.describe(`window header at ${viewport.width}`, () => {
    test.use({ viewport, colorScheme: scheme });

    test('a chat window shows search, details, more, minimise and close in one 44 px row', async ({ page }) => {
      await openFocused(page);
      const key = 'conversation:conv_focus';
      await settled(page, () => box(page, `workspace-window-${key}`));
      // The document window overlaps the chat's trailing edge in the stack: bring the chat to the front.
      await page.evaluate((windowKey) => {
        (window as unknown as { __manager: { raise(k: string): void } }).__manager.raise(windowKey);
      }, key);
      const header = page.getByTestId(`workspace-window-drag-${key}`);
      const buttons = header.getByRole('button');
      expect(await buttons.evaluateAll((nodes) => nodes.map((node) => node.getAttribute('aria-label'))))
        .toEqual(['Search conversation', 'Toggle session details', 'More conversation options', 'Minimize', 'Close']);
      for (const button of await buttons.all()) {
        const rect = (await button.boundingBox())!;
        expect(rect.width, (await button.getAttribute('aria-label')) ?? '').toBeGreaterThanOrEqual(44);
        expect(rect.height).toBeGreaterThanOrEqual(44);
      }
      expect((await header.boundingBox())!.height).toBeLessThanOrEqual(48);
      if (SHOTS) await page.screenshot({ path: `${SHOTS}/window-header-${viewport.width}-${scheme}.png` });
      await header.getByRole('button', { name: 'More conversation options' }).click();
      await expect(page.getByRole('menuitem')).toHaveText(['Show comments', 'Keep in Dock', 'Open full page', 'Center / default', 'Left 50%', 'Right 50%', 'Maximize', 'Restore']);
      await page.keyboard.press('Escape');
      // Escape closes the menu, not the window it belongs to.
      await expect(page.getByRole('menu')).toHaveCount(0);
      await expect(page.getByTestId(`workspace-window-${key}`)).toBeVisible();
    });
  });
}

test.describe('window header, narrow window', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test('a 420 px chat window folds search into the more menu', async ({ page }) => {
    await openFocused(page);
    const key = 'conversation:conv_focus';
    const before = await settled(page, () => box(page, `workspace-window-${key}`));
    await resizeWindow(page, key, 420, before.height);
    await settled(page, () => box(page, `workspace-window-${key}`));
    const header = page.getByTestId(`workspace-window-drag-${key}`);
    await expect.poll(() => header.getByRole('button').evaluateAll((nodes) => nodes.map((node) => node.getAttribute('aria-label'))))
      .toEqual(['Toggle session details', 'More conversation options', 'Minimize', 'Close']);
    await header.getByRole('button', { name: 'More conversation options' }).click();
    await expect(page.getByRole('menuitem', { name: 'Search conversation' })).toBeVisible();
  });
});
