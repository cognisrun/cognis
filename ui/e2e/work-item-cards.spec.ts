import { expect, test, type Page } from '@playwright/test';
import { deliverable, deliverableId, libraryItem } from './fixtures/resource-revisions/data';

// Live work cards where the work started. The server is mocked: each state change is a new
// work-items list behind a `work_invalidated` frame delivered through the real realtime client.
const CAPTURES = process.env.WORK_ITEM_CAPTURES;

const AGENTS = { items: [{ agent_id: 'agent_a', name: 'scout', display_name: 'Scout', avatar_url: null }], next_cursor: null };
type Item = Record<string, unknown>;
const minutesAgo = (n: number) => new Date(Date.now() - n * 60_000).toISOString();
function workItem(id: string, origin: { type: string; id: string; anchor: string | null }, patch: Item): Item {
  return {
    id, kind: 'task', title: 'Najít další možnosti', agent_id: 'agent_a', project_id: null, origin, external: null,
    state: 'running', waiting: null, step: { name: 'Hledání', index: 1, count: 2 }, last_result: null, failure: null,
    open_url: `/tasks/${id.slice(5)}`, started_at: minutesAgo(2.5), updated_at: new Date().toISOString(),
    actions: ['open', 'cancel'], ...patch,
  };
}

/** A mocked work-items server for one origin; `set` changes the state and announces it. */
async function workServer(page: Page, originId: string, answers: unknown[]) {
  let items: Item[] = [];
  let revision = 1;
  await page.route(url => url.pathname.startsWith('/api/v1/work-items'), async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/v1/work-items') {
      expect(url.searchParams.get('origin_id')).toBe(originId);
      return route.fulfill({ json: { items, next_cursor: null, revision } });
    }
    const [, id, action] = /^\/api\/v1\/work-items\/([^/]+)(?:\/(\w+))?$/.exec(decodeURIComponent(url.pathname)) ?? [];
    const item = items.find(entry => entry.id === id);
    if (!item) return route.fulfill({ status: 404, json: { detail: 'not found' } });
    if (action === 'answer') {
      answers.push(route.request().postDataJSON());
      Object.assign(item, { state: 'running', waiting: null, actions: ['open', 'cancel'] });
    }
    return route.fulfill({ json: item });
  });
  return async (next: Item[]) => {
    items = next;
    revision += 1;
    await page.evaluate(value => (window as unknown as { __wsClient: { dispatch(event: unknown): void } }).__wsClient
      .dispatch({ type: 'work_invalidated', reason: 'work_invalidated', revision: String(value), work_scope_key: 'owner' }), revision);
  };
}

test('a follow-up shows its work at once and is answered in place', async ({ page }) => {
  const comment = 'Najdi další možnosti do stejného limitu.';
  const errors: string[] = [];
  const answers: unknown[] = [];
  const entry = { thread_id: 'fbt_find', entry_id: 'entry', entry_version_id: 'version',
    version: 1, body: comment, delivery: [], author: { is_self: true, kind: 'verified_user' } };
  const review = { preflight_id: 'preflight', manifest_hash: 'b'.repeat(64), task_consequences: null,
    expires_at: new Date(Date.now() + 60_000).toISOString() };
  page.on('pageerror', err => errors.push(err.message));
  await page.route(url => url.pathname.startsWith('/api/') && !url.pathname.startsWith('/api/v1/work-items'), async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const json = (value: unknown) => route.fulfill({ json: value });
    const body = request.postDataJSON();
    if (path === '/api/readyz') return json({ status: 'ok' });
    if (path.endsWith(`/library/items/deliverable/${deliverableId}`)) return json(libraryItem('deliverable'));
    if (path.endsWith('/action-runs')) return json({ items: [], next_cursor: null });
    if (path === '/api/auth/me') return json({ email: 'reader@example.com', role: 'user', is_active: true });
    if (path.endsWith('/agents')) return json(AGENTS);
    if (path.endsWith(`/deliverables/${deliverableId}`)) return json({
      ...deliverable(), format: 'rich', rich_payload: { type: 'report', language: 'cs',
        blocks: [{ type: 'markdown', content: 'Možnosti' }], follow_ups: [{ label: 'Najít další', comment }] },
    });
    if (path.endsWith('/revisions')) return json({ revisions: [deliverable()], latest_revision: 2 });
    if (path.endsWith('/sources/resolve')) return json({
      ...body, latest_content_ref: deliverableId, lineage_id: 'dlv_lineage', subject_id: 'subject', source_token: 'token',
      content_digest: 'a'.repeat(64), format: 'rich', availability: 'available', permitted_locator_kinds: ['whole'],
      capabilities: { read: true, comment: true, dispatch: true, disclose: true },
    });
    if (path.includes('/drafts/')) return route.fulfill({ status: 404, json: { detail: 'No draft' } });
    if (path.endsWith('/subjects/subject/threads')) return json({ items: [], next_cursor: null });
    if (path.endsWith('/destinations')) return json({ options: [
      { available: true, destination: { kind: 'producer_conversation', conversation_id: 'conv_source' } },
    ] });
    if (path.endsWith('/feedback/threads')) return json({ thread_id: 'fbt_find', entries: [entry] });
    if (path.endsWith('/staging')) return json({ items: [] });
    if (path.endsWith('/preflights')) return json({ ...review, ...body });
    if (path.endsWith('/feedback/submissions')) return json({ ...review, creation_key: body.creation_key,
      delivery: 'accepted', work: 'queued', submission_id: 'submission',
      admission: { kind: 'conversation_turn', conversation_id: 'conv_source' } });
    errors.push(path);
    return route.abort();
  });
  const set = await workServer(page, 'dlv_lineage', answers);
  await page.goto('/e2e/fixtures/resource-revisions/index.html?surface=chat-deliverable&theme=dark');
  await page.getByRole('button', { name: 'Najít další' }).click();

  const card = page.getByRole('group', { name: 'Follow-up work' }).locator('article');
  await expect(card).toHaveCount(1);
  await expect(card).toContainText('Probíhá');

  const origin = { type: 'document', id: 'dlv_lineage', anchor: 'fbt_find' };
  await set([workItem('task:t1', origin, {})]);
  await expect(card).toContainText('Probíhá · 2 min');
  await expect(card).toContainText('Krok 1/2: Hledání');
  await expect(card).toHaveAttribute('data-work-item', 'task:t1');
  if (CAPTURES) await page.screenshot({ path: `${CAPTURES}/follow-up-running-1440-dark.png` });

  await set([workItem('task:t1', origin, { state: 'waiting_for_you', actions: ['open', 'answer', 'cancel'],
    waiting: { kind: 'question', prompt: 'Jaký limit mám držet?', options: ['Do 5 000 Kč', 'Bez limitu'], since: minutesAgo(0) } })]);
  await expect(card).toContainText('Čeká na tebe');
  await expect(card).toContainText('Jaký limit mám držet?');
  await card.getByRole('button', { name: 'Do 5 000 Kč' }).click();
  await expect(card).toContainText('Probíhá');
  expect(answers).toEqual([{ option: 'Do 5 000 Kč' }]);

  await set([workItem('task:t1', origin, { state: 'done', step: null, actions: ['open'],
    last_result: { summary: 'Našel jsem tři další nabídky.', deliverable_id: 'dlv_result', at: minutesAgo(0) } })]);
  await expect(card).toContainText('Dokončeno');
  await expect(card).toContainText('Našel jsem tři další nabídky.');
  await expect(card.getByTestId('work-result-deliverable')).toHaveAttribute('href', '/d/dlv_result');
  expect(errors).toEqual([]);
});

// A board: rows declare agent work (verbs, agents, the external key). The work-items server is a fake that
// stamps what the real one does: the `work:<verb>:<key>` anchor, the external key, a conversation per start.
const BOARD_AGENTS = { items: [
  { agent_id: 'agent_a', name: 'scout', display_name: 'Scout', avatar_url: null },
  { agent_id: 'agent_b', name: 'smith', display_name: 'Smith', avatar_url: null },
], next_cursor: null };
const boardOrigin = (key: string, verb = 'review') => ({ type: 'document', id: 'lin_items', anchor: `work:${verb}:${key}` });
const external = (n: number, title: string) => ({ system: 'tracker', key: `example/repo#${n}`, title, url: null });
const CHAT_URL = '/chat/acceptance-conversation-3';

async function boardServer(page: Page, options: { replyDelay?: number; failStarts?: number } = {}) {
  let failures = options.failStarts ?? 0;
  const { mockConversation, CONVERSATION } = await import('./chat-surface-contract-fixture');
  const state = { items: [] as Item[], revision: 1, starts: [] as Item[], sent: [] as unknown[], answers: [] as unknown[],
    /** The run's conversation as its transcript shows it; empty keeps the fixture's default rows. */
    thread: undefined as unknown[] | undefined };
  await mockConversation(page, 1, 0, { get items() { return state.thread; } });
  // A board conversation is its owner's, but the server takes their messages through the item only.
  await page.route(url => url.pathname.endsWith(`/conversations/${CONVERSATION}`), route => route.fulfill({ json: {
    conversation_id: CONVERSATION, agent_id: 'engineer', title: 'Review', active_session_id: 'session-1',
    status: 'active', agent_profile_id: 'developer', is_readonly_for_caller: false,
  } }));
  await page.route(url => url.pathname.endsWith('/agents'), route => route.fulfill({ json: BOARD_AGENTS }));
  await page.route(url => url.pathname.startsWith('/api/v1/work-items') || url.pathname.endsWith('/work'), async route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/work')) {
      const body = route.request().postDataJSON();
      state.starts.push(body);
      if (failures > 0) {
        failures -= 1;
        return route.fulfill({ status: 503, json: { detail: 'Service unavailable' } });
      }
      const n = Number(String(body.key).slice(1));
      const item = workItem(`conv:${body.key}`, boardOrigin(body.key, body.verb), {
        kind: 'conversation', state: 'running', step: null, agent_id: body.agent_id ?? 'agent_a', title: 'Posoudit',
        external: external(n, 'Objednat servis auta'), open_url: `/chat/${CONVERSATION}`, actions: ['open', 'send', 'cancel'],
        started_at: new Date().toISOString(),
      });
      if (options.replyDelay) await new Promise(resolve => setTimeout(resolve, options.replyDelay));
      state.items = [item, ...state.items.filter(other => other.id !== item.id)];
      return route.fulfill({ status: 201, json: { work_item: item, created: true } });
    }
    if (url.pathname === '/api/v1/work-items') {
      const keys = url.searchParams.getAll('external_key');
      const history = url.searchParams.get('include_history') === 'true';
      const items = keys.length
        ? state.items.filter(item => keys.includes((item.external as { key?: string } | null)?.key ?? '')
          && (history || !['done', 'cancelled', 'failed'].includes(String(item.state)) || Date.now() - Date.parse(String(item.updated_at)) < 86_400_000))
        : state.items.filter(item => (item.origin as { id?: string } | null)?.id === url.searchParams.get('origin_id'));
      return route.fulfill({ json: { items, next_cursor: null, revision: state.revision } });
    }
    const [, id, action] = /^\/api\/v1\/work-items\/([^/]+)(?:\/(\w+))?$/.exec(decodeURIComponent(url.pathname)) ?? [];
    const item = state.items.find(entry => entry.id === id);
    if (!item) return route.fulfill({ status: 404, json: { detail: 'not found' } });
    if (action === 'send') state.sent.push(route.request().postDataJSON());
    if (action === 'answer') {
      state.answers.push(route.request().postDataJSON());
      Object.assign(item, { state: 'running', waiting: null, actions: ['open', 'send', 'cancel'], updated_at: new Date().toISOString() });
    }
    return route.fulfill({ status: action === 'send' ? 202 : 200, json: item });
  });
  const announce = async (next?: Item[]) => {
    if (next) state.items = next;
    state.revision += 1;
    await page.evaluate(value => (window as unknown as { __wsClient: { dispatch(event: unknown): void } }).__wsClient
      .dispatch({ type: 'work_invalidated', reason: 'work_invalidated', revision: String(value), work_scope_key: 'owner' }), state.revision);
  };
  return { state, announce };
}

for (const [device, viewport] of [['1366', { width: 1366, height: 768 }], ['390', { width: 390, height: 844 }]] as const) {
  test.describe(`pipeline start, ${device}`, () => {
    test.use({ viewport, hasTouch: device === '390', isMobile: device === '390' });

    test('a task verb offers its pipelines and the stages it may do without asking', async ({ page }) => {
      const { state } = await boardServer(page);
      // Captures show switches at rest, not mid-transition.
      await page.emulateMedia({ reducedMotion: 'reduce' });
      await page.goto('http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?work=1&board=1&pipelines=1&theme=dark&lang=en');
      // A cold dev server optimizes dependencies on the first load and reloads the page once.
      await expect(page.locator('[data-item-key="t2"]')).toBeVisible({ timeout: 30_000 });
      await page.locator('[data-item-key="t2"]').getByRole('button', { name: /Start work on/ }).click();
      const sheet = page.getByRole('dialog', { name: /Start work on/ });
      await sheet.getByRole('radio', { name: 'Fix' }).click();
      await expect(sheet.getByRole('combobox', { name: 'Pipeline' })).toHaveValue('fix_and_ship');
      await expect(sheet.getByRole('switch', { name: 'Investigate' })).toBeChecked();
      await expect(sheet.getByRole('switch', { name: /Publish the change/ })).toBeDisabled();
      await sheet.getByRole('switch', { name: 'Reply to the requester' }).click();
      await expect(sheet.getByRole('switch', { name: 'Reply to the requester' })).toBeChecked();
      await sheet.getByTestId('start-work-text').fill('Reply to the requester yourself once it is fixed.');
      if (CAPTURES) await page.screenshot({ path: `${CAPTURES}/start-sheet-pipeline-${device}-dark.png` });
      // The sheet fits the viewport.
      const box = (await sheet.boundingBox())!;
      expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
      await sheet.getByTestId('start-work-submit').click();
      await expect.poll(() => state.starts[0]).toMatchObject({ verb: 'fix', pipeline: 'fix_and_ship', authorize: ['investigate', 'reply'] });
    });
  });
}

for (const [device, viewport] of [['1440', { width: 1440, height: 900 }], ['390', { width: 390, height: 844 }]] as const) {
  test.describe(`board work, ${device}`, () => {
    test.use({ viewport, hasTouch: device === '390', isMobile: device === '390' });

    test('starting work shows the card at once and keeps it through the reply and a refresh', async ({ page }) => {
      const errors: string[] = [];
      page.on('pageerror', err => errors.push(err.message));
      const { state, announce } = await boardServer(page, { replyDelay: 600 });
      await page.goto('http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?work=1&board=1&theme=dark&lang=en');
      const row = page.locator('[data-item-key="t2"]');
      await row.getByRole('button', { name: /Start work on/ }).click();
      const sheet = page.getByRole('dialog', { name: /Start work on/ });
      await expect(sheet).toBeVisible();
      // Only the verbs whose `when` matches the row: t2 is a task, so Reply is not offered and no choice shows.
      await expect(sheet.getByRole('radio')).toHaveCount(0);
      await expect(sheet.getByTestId('start-work-attached')).toHaveText('Attached: Objednat servis auta · due');
      await sheet.getByTestId('start-work-text').fill('You may post the review when it is ready.');
      if (CAPTURES) await page.screenshot({ path: `${CAPTURES}/start-sheet-${device}-dark.png` });

      // Every DOM state of the row's card from the click on, sampled each frame: it must never disappear.
      await page.evaluate(() => {
        const seen: string[] = [];
        (window as unknown as { __cardStates: string[] }).__cardStates = seen;
        const tick = () => {
          const card = document.querySelector('[data-work-row="t2"] article');
          const value = card ? card.getAttribute('data-work-item') ?? 'card' : 'none';
          if (seen.at(-1) !== value) seen.push(value);
          requestAnimationFrame(tick);
        };
        requestAnimationFrame(tick);
      });
      await sheet.getByTestId('start-work-submit').click();
      const card = page.locator('[data-work-row="t2"] article');
      await expect(card).toContainText('In progress');
      await expect(card).toHaveAttribute('data-work-item', 'conv:t2');
      await announce();
      await page.waitForTimeout(800);
      await expect(card).toHaveAttribute('data-work-item', 'conv:t2');
      const states = await page.evaluate(() => (window as unknown as { __cardStates: string[] }).__cardStates);
      expect(states[0]).toBe('none');
      expect(states.slice(1)).not.toContain('none');
      expect(state.starts).toEqual([expect.objectContaining({
        block_id: 'on_you', key: 't2', verb: 'review', text: 'You may post the review when it is ready.', agent_id: 'agent_a',
      })]);
      if (CAPTURES) await page.screenshot({ path: `${CAPTURES}/row-card-${device}-dark.png` });

      // Open: the conversation as a mini chat at the row, its context the item; the composer writes to the item.
      await card.getByRole('button', { name: 'Open' }).click();
      const mini = page.locator('[data-variant="mini"]');
      await expect(mini.getByText('Earlier synthetic reply')).toBeVisible();
      await expect(page.getByTestId('mini-chat-context')).toHaveText('tracker · example/repo#2 · Objednat servis auta');
      await expect(page.getByRole('dialog', { name: 'Review · Scout' })).toBeVisible();
      const box = (await mini.boundingBox())!;
      expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
      if (device === '1440') expect(box.width).toBeLessThan(viewport.width / 2);
      await mini.getByRole('textbox', { name: /message/i }).fill('Also check the attachments.');
      if (CAPTURES) await page.screenshot({ path: `${CAPTURES}/mini-chat-${device}-dark.png` });
      await mini.getByRole('button', { name: /^send/i }).click();
      await expect.poll(() => state.sent).toEqual([{ text: 'Also check the attachments.', idempotency_key: expect.any(String) }]);
      expect(errors).toEqual([]);
    });
  });
}

test('work started in a chat shows on the row with the same external key, and is answered there', async ({ page }) => {
  const { state, announce } = await boardServer(page);
  await page.goto('http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?work=1&board=1&theme=dark&lang=en');
  await expect(page.locator('[data-item-key="t1"]')).toBeVisible();
  await announce([workItem('conv:chat1', { type: 'chat', id: 'conv_main', anchor: null }, {
    kind: 'conversation', title: 'Look at the budget', external: external(1, 'Poslat rozpočet Janě'), state: 'waiting_for_you',
    actions: ['open', 'answer', 'cancel'], waiting: { kind: 'question', prompt: 'Which version?', options: ['A', 'B'], since: null },
  })]);
  const card = page.locator('[data-work-row="t1"] article');
  await expect(card).toHaveAttribute('data-work-item', 'conv:chat1');
  await card.getByRole('button', { name: 'B' }).click();
  await expect(card).toContainText('In progress');
  expect(state.answers).toEqual([{ option: 'B' }]);
  // No other row picked it up.
  await expect(page.locator('[data-work-row="t2"]')).toHaveCount(0);
});

test('the item card shows its work as a timeline, the last entry open', async ({ page }) => {
  const { announce } = await boardServer(page);
  await page.goto('http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?work=1&board=1&theme=dark&lang=en');
  await expect(page.locator('[data-item-key="t1"]')).toBeVisible();
  const old = (hours: number) => new Date(Date.now() - hours * 3_600_000).toISOString();
  await announce([
    workItem('conv:r1', boardOrigin('t1'), { kind: 'conversation', open_url: CHAT_URL, external: external(1, 'Poslat rozpočet Janě'), state: 'done',
      actions: ['open'], started_at: old(50), updated_at: old(49), last_result: { summary: 'Reviewed, two notes.', deliverable_id: null, at: old(49) } }),
    workItem('conv:r2', boardOrigin('t1', 'reply'), { kind: 'conversation', open_url: CHAT_URL, external: external(1, 'Poslat rozpočet Janě'), state: 'failed',
      actions: ['open', 'retry'], started_at: old(30), updated_at: old(29), failure: { reason: 'The tracker refused the token.', at: old(29) } }),
  ]);
  await page.locator('[data-item-key="t1"]').getByText('Poslat rozpočet Janě').click();
  const runs = page.getByTestId('item-detail-runs');
  await expect(runs.getByTestId('work-run')).toHaveCount(2);
  const [review, reply] = [runs.getByTestId('work-run').nth(0), runs.getByTestId('work-run').nth(1)];
  await expect(review).toHaveAttribute('data-open', 'false');
  await expect(review).toContainText('Finished · Scout');
  await expect(review).toContainText('Reviewed, two notes.');
  await expect(reply).toHaveAttribute('data-open', 'true');
  await expect(reply).toContainText('Failed: The tracker refused the token.');
  await expect(reply.getByRole('button', { name: 'Retry' })).toBeVisible();
  // An earlier entry opens in place; its conversation is one more tap, never needed for the outcome.
  await review.getByRole('button', { name: /Review/ }).click();
  await expect(review.getByTestId('work-result')).toHaveText('Reviewed, two notes.');
  await review.getByRole('button', { name: 'Open conversation' }).click();
  await expect(page.locator('[data-variant="mini"]').getByText('Earlier synthetic reply')).toBeVisible();
});

test('r opens the card with the running work, which leaves no place to start more', async ({ page }) => {
  const { announce } = await boardServer(page);
  await page.goto('http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?work=1&board=1&theme=dark&lang=en');
  await expect(page.locator('[data-item-key="t1"]')).toBeVisible();
  await announce([workItem('conv:r1', boardOrigin('t1'), { kind: 'conversation', open_url: CHAT_URL, step: null,
    external: external(1, 'Poslat rozpočet Janě'), actions: ['open', 'cancel'] })]);
  await page.locator('[data-item-key="t1"]').focus();
  await page.keyboard.press('r');
  const detail = page.getByRole('dialog', { name: 'Poslat rozpočet Janě' });
  const entry = detail.getByTestId('work-run');
  await expect(entry).toContainText('In progress');
  await expect(entry.getByRole('button', { name: 'Stop' })).toBeVisible();
  // No chat opens by itself, and work that goes on cannot be folded away.
  await expect(page.locator('[data-variant="mini"]')).toHaveCount(0);
  await expect(entry.getByRole('button', { name: /Collapse/ })).toHaveCount(0);
  await expect(detail.getByTestId('item-detail-start')).toHaveCount(0);
  await detail.getByTestId('item-detail-more').click();
  await expect(page.getByRole('menuitem').first()).toBeVisible();
  await expect(page.getByRole('menuitem', { name: 'Start work' })).toHaveCount(0);
  // Beside work that waits, other work can start, from the menu only.
  await announce([workItem('conv:r1', boardOrigin('t1'), { kind: 'conversation', open_url: CHAT_URL, step: null, state: 'waiting_for_you',
    external: external(1, 'Poslat rozpočet Janě'), actions: ['open', 'send', 'cancel'], waiting: { kind: 'question', prompt: 'Which one?', options: ['A', 'B'], since: null } })]);
  await expect(entry).toContainText('Waiting for you');
  await expect(detail.getByTestId('item-detail-start')).toHaveCount(0);
  await page.getByRole('menuitem', { name: 'Start work' }).click();
  await expect(page.getByTestId('start-work-submit')).toBeVisible();
});

test('work started from the card shows in the card at once', async ({ page }) => {
  await boardServer(page, { replyDelay: 600 });
  await page.goto('http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?work=1&board=1&theme=dark&lang=en');
  await page.locator('[data-item-key="t2"]').getByText('Objednat servis auta').click();
  const runs = page.getByTestId('item-detail-runs');
  await expect(runs).toContainText('Not started');
  await runs.getByTestId('item-detail-start').click();
  await page.getByTestId('start-work-submit').click();
  await expect(runs.getByTestId('work-run')).toContainText('In progress');
  await expect(runs.getByTestId('work-run')).toHaveCount(1);
  await expect(runs.locator('article')).toHaveAttribute('data-work-item', 'conv:t2');
});

test('agent work opens the card of its item, live or finished, and alone when the item is gone', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', err => errors.push(err.message));
  const { state, announce } = await boardServer(page);
  await page.goto('http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?work=1&board=1&runs=1&theme=light&lang=en');
  await expect(page.getByText('Old alert')).toBeVisible({ timeout: 30_000 });
  // The list that only hands the item over is never seen.
  await expect(page.locator('[data-item-key="t1"]')).toHaveCount(1);
  await announce([
    workItem('conv:a', boardOrigin('t1'), { kind: 'conversation', open_url: CHAT_URL, external: external(1, 'Insurance'), step: null, state: 'done', actions: ['open', 'send'],
      updated_at: minutesAgo(3000), last_result: { summary: 'The policy ends on 12 January.', deliverable_id: null, at: minutesAgo(3000) } }),
    workItem('conv:b', boardOrigin('t1', 'reply'), { kind: 'conversation', open_url: CHAT_URL, external: external(1, 'Insurance'), step: null, state: 'done', actions: ['open', 'send'],
      updated_at: minutesAgo(2000), last_result: { summary: 'Sent.', deliverable_id: null, at: minutesAgo(2000) } }),
    workItem('conv:live', boardOrigin('t5'), { kind: 'conversation', title: 'Review: invoice', open_url: CHAT_URL, external: external(5, 'Invoice'), step: null, actions: ['open', 'cancel'] }),
  ]);

  await page.getByRole('option', { name: /Renew the greenhouse/ }).click();
  const runs = page.getByTestId('item-detail-runs');
  const entries = runs.getByTestId('work-run');
  await expect(entries).toHaveCount(2);
  // The tapped work is open beside the last one, which takes the follow-up, and the item's own actions and facts are there.
  expect(await entries.evaluateAll(nodes => nodes.map(node => (node as HTMLElement).dataset.open))).toEqual(['true', 'true']);
  await expect(entries.nth(1).getByTestId('work-follow-up-field')).toBeEnabled();
  await expect(entries.nth(0)).toContainText('Finished · new');
  const card = page.getByRole('dialog').filter({ has: page.getByTestId('item-detail') });
  await expect(card).toHaveCount(1);
  await expect(card.locator('[data-item-slot="done"]')).toBeVisible();
  await expect(card.locator('#item-detail-note')).toHaveValue('Chce to do konce dne, verze B.');
  await entries.nth(0).getByRole('button', { name: 'Seen' }).click();
  await expect.poll(() => page.evaluate(() => (window as unknown as { __items: { runs(): { action: string; inputs: unknown }[] } }).__items.runs()[0]))
    .toMatchObject({ action: 'seen', inputs: { id: 'conv:a' } });
  await expect(card).toBeVisible();
  // Work starts from here on the item's own row.
  await runs.getByTestId('item-detail-start').click();
  await page.getByRole('radio', { name: 'Start a new one' }).click();
  await expect(page.getByText('The previous one can then only be read.')).toBeVisible();
  await page.keyboard.press('Escape');
  await page.keyboard.press('Escape');
  await expect(card).toHaveCount(0);
  expect(state.starts).toHaveLength(0);

  await page.locator('[data-work-item="conv:live"].row').getByRole('button', { name: 'Review: invoice' }).click();
  await expect(entries).toContainText('In progress');
  await expect(card.locator('[data-item-slot="done"]')).toBeVisible();
  await page.keyboard.press('Escape');

  await page.getByRole('option', { name: /Old alert/ }).click();
  await expect(runs).toContainText('All is well.');
  await expect(runs).toContainText('The conversation is no longer available.');
  await expect(card.locator('[data-item-slot]')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('a link opens the card of its work once, and only the page when that work is gone', async ({ page }) => {
  await boardServer(page);
  const link = (work: string) => `http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?work=1&board=1&runs=1&theme=light&lang=en&params=${encodeURIComponent(JSON.stringify({ open_work: work }))}`;
  const card = page.getByRole('dialog').filter({ has: page.getByTestId('item-detail') });
  await page.goto(link('conv:a'));
  await expect(card.getByTestId('item-detail-runs')).toContainText('The policy ends on 12 January.', { timeout: 30_000 });
  // The full card, with the item's own actions.
  await expect(card.locator('[data-item-slot="done"]')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(card).toHaveCount(0);
  await expect.poll(() => new URL(page.url()).searchParams.get('params')).not.toContain('conv:a');
  await page.waitForTimeout(500);
  await expect(card).toHaveCount(0);

  await page.goto(link('conv:unknown'));
  await expect(page.getByText('Old alert')).toBeVisible({ timeout: 30_000 });
  await page.waitForTimeout(500);
  await expect(card).toHaveCount(0);
});

for (const theme of ['light', 'dark']) {
  test.describe(`results to read, 390 ${theme}`, () => {
    test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

    test('a result and live work open the full card, also once nothing is left to read', async ({ page }) => {
      const errors: string[] = [];
      page.on('pageerror', err => errors.push(err.message));
      const { announce } = await boardServer(page);
      await page.goto(`http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?work=1&board=1&runs=today&theme=${theme}&lang=en`);
      const list = page.locator('section[data-rich-block-type="data_table"]').filter({ hasText: 'Results to read' });
      await expect(list).toBeVisible({ timeout: 30_000 });
      await page.evaluate(() => {
        const items = (window as unknown as { __items: { rows: Map<string, Record<string, unknown>>; changed(): void } }).__items;
        Object.assign(items.rows.get('t1')!, { title: 'Renew the greenhouse insurance', source: 'Mail from Example Insurance', note: 'They want the measurements by Friday.', history: [] });
        items.changed();
      });
      await announce([
        workItem('conv:a', boardOrigin('t1'), { kind: 'conversation', open_url: CHAT_URL, external: external(1, 'Insurance'), step: null, state: 'done', actions: ['open', 'send'],
          updated_at: minutesAgo(200), last_result: { summary: '**The policy ends on 12 January.** Two of the three offers are cheaper.', deliverable_id: null, at: minutesAgo(200) } }),
        workItem('conv:live', boardOrigin('t5'), { kind: 'conversation', title: 'Review: invoice', open_url: CHAT_URL, external: external(5, 'Invoice'), step: null, actions: ['open', 'cancel'] }),
      ]);
      const card = page.getByRole('dialog').filter({ has: page.getByTestId('item-detail') });
      const entry = card.getByTestId('work-run');
      await list.getByText('Renew the greenhouse insurance').click();
      await expect(card.locator('[data-item-slot="done"]')).toBeVisible();
      await expect(card.locator('#item-detail-note')).toHaveValue('They want the measurements by Friday.');
      await expect(entry).toHaveAttribute('data-open', 'true');
      await expect(entry).toContainText(/Finished · new · Scout\s+· .*\d\d:\d\d/);
      if (CAPTURES) { await page.waitForTimeout(500); await page.screenshot({ path: `${CAPTURES}/results-to-read-390-${theme}.png` }); }

      // Reading the last one empties the list; the card the person reads stays.
      await entry.getByRole('button', { name: 'Seen' }).click();
      await expect(entry.getByRole('button', { name: 'Seen' })).toHaveCount(0);
      await page.waitForTimeout(800);
      await expect(card.locator('[data-item-slot="done"]')).toBeVisible();
      await page.keyboard.press('Escape');
      await expect(card).toHaveCount(0);
      await expect(page.getByText('Results to read')).toHaveCount(0);

      // Live work still opens the card, with its item although the filter leaves nothing on the page.
      await page.getByRole('group', { name: 'Filters' }).getByRole('button', { name: 'Search' }).click();
      await page.getByRole('searchbox').or(page.getByPlaceholder('Search')).first().fill('nothing has this name');
      await expect(page.locator('[data-item-key="t1"]')).toHaveCount(0);
      await page.locator('[data-work-item="conv:live"].row').getByRole('button', { name: 'Review: invoice' }).click();
      await expect(entry).toContainText('In progress');
      await expect(card.locator('[data-item-slot="done"]')).toBeVisible();
      expect(errors).toEqual([]);
    });
  });
}

// The three states of the card on a phone, with invented data.
for (const theme of ['light', 'dark']) {
  test.describe(`item card, 390 ${theme}`, () => {
    test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

    test('shows progress, a question with its answer, and the outcome above the earlier work', async ({ page }) => {
      const { message } = await import('./chat-surface-contract-fixture');
      const { state, announce } = await boardServer(page);
      await page.goto(`http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?work=1&board=1&theme=${theme}&lang=en`);
      const row = page.locator('[data-item-key="t1"]');
      await expect(row).toBeVisible({ timeout: 30_000 });
      await page.evaluate(() => {
        const items = (window as unknown as { __items: { rows: Map<string, Record<string, unknown>>; changed(): void } }).__items;
        Object.assign(items.rows.get('t1')!, { title: 'Renew the greenhouse insurance', source: 'Mail from Example Insurance', note: 'They want the measurements by Friday.', history: [] });
        items.changed();
      });
      const about = external(1, 'Renew the greenhouse insurance');
      const work = (id: string, verb: string, patch: Item) => workItem(id, boardOrigin('t1', verb), { kind: 'conversation', open_url: CHAT_URL, external: about, step: null, ...patch });
      await announce([work('conv:c', 'review', { actions: ['open', 'cancel'], todos: [{ content: 'Read the old policy', status: 'completed' },
        { content: 'Compare the three offers', status: 'in_progress' }, { content: 'Write the summary', status: 'pending' }] })]);
      await row.getByText('Renew the greenhouse insurance').click();
      const runs = page.getByTestId('item-detail-runs');
      const entries = runs.getByTestId('work-run');
      await expect(runs.getByTestId('work-doing')).toHaveText('2/3 Compare the three offers');
      const shot = async (name: string) => { if (CAPTURES) { await page.waitForTimeout(500); await page.screenshot({ path: `${CAPTURES}/item-card-${name}-390-${theme}.png` }); } };
      await shot('running');

      await announce([work('conv:c', 'review', { state: 'waiting_for_you', actions: ['open', 'answer', 'cancel'],
        waiting: { kind: 'question', prompt: 'Two offers cover storm damage. Which matters more to you?', options: ['Lower price', 'Lower excess'], since: null } })]);
      await expect(entries.getByRole('button', { name: 'Lower excess' })).toBeVisible();
      await expect(entries).toContainText('Waiting for you');
      await shot('waiting');

      state.thread = [{ ...message(1, 'Review: Insurance\nItem: tracker 1'), role: 'user', turn_id: 'a' }, { ...message(2, 'First answer'), role: 'assistant', turn_id: 'a' },
        { ...message(3, 'Does the second offer cover the glass?'), role: 'user', turn_id: 'b' }];
      await announce([
        work('conv:a', 'review', { state: 'done', actions: ['open', 'send'], updated_at: minutesAgo(3000), last_result: { summary: 'The policy ends on 12 January.', deliverable_id: null, at: minutesAgo(3000) } }),
        work('conv:b', 'reply', { state: 'failed', actions: ['open', 'retry'], updated_at: minutesAgo(1500), failure: { reason: 'No access to the mailbox.', at: minutesAgo(1500) } }),
        work('conv:c', 'review', { state: 'done', actions: ['open', 'send'], last_result: { deliverable_id: null, at: minutesAgo(1),
          summary: '**Yes, the second offer covers the glass**, up to 2 000 a year.\n\n- Offer 1: no glass\n- Offer 2: glass and storm\n- Offer 3: storm only\n\nI suggest offer 2.' } }),
      ]);
      await expect(entries).toHaveCount(3);
      expect(await entries.evaluateAll((nodes) => nodes.map((node) => (node as HTMLElement).dataset.open))).toEqual(['false', 'false', 'true']);
      await expect(entries.nth(2).getByTestId('work-thread-question')).toContainText('cover the glass?');
      await expect(entries.nth(2).getByTestId('work-follow-up-field')).toBeEnabled();
      await expect(runs.getByTestId('work-follow-up-field')).toHaveCount(1);
      // Nothing sticks out of the phone's width.
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
      await shot('finished');
    });
  });
}

test('a failed start keeps the prompt with its text, and Start again reuses the same attempt', async ({ page }) => {
  const { state } = await boardServer(page, { failStarts: 1 });
  await page.goto('http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?work=1&board=1&theme=dark&lang=en');
  await page.locator('[data-item-key="t2"]').getByRole('button', { name: /Start work on/ }).click();
  const sheet = page.getByRole('dialog', { name: /Start work on/ });
  await sheet.getByTestId('start-work-text').fill('Post it when ready.');
  await sheet.getByTestId('start-work-submit').click();
  await expect(sheet.getByRole('alert')).toBeVisible();
  await expect(page.locator('[data-work-row="t2"] article')).toHaveCount(0);
  await expect(sheet.getByTestId('start-work-text')).toHaveValue('Post it when ready.');
  await sheet.getByTestId('start-work-submit').click();
  await expect(page.locator('[data-work-row="t2"] article')).toHaveAttribute('data-work-item', 'conv:t2');
  await expect(sheet).toHaveCount(0);
  expect(state.starts).toHaveLength(2);
  expect(state.starts[1].idempotency_key).toBe(state.starts[0].idempotency_key);
});

// What a run produced: the agent's message as chat renders it, in a box that scrolls inside, and its deliverable.
const LONG_RESULT = [
  '**FCB-DR8P-BI-STD-02, C:\\ is at 90.5% (about 16 GB free of 167 GB).** This is not a sudden runaway: a large fixed amount of data and a normal cycle that has not drained this time.',
  '', '**Evidence**', '',
  ...Array.from({ length: 16 }, (_, index) => `- **Point ${index + 1}:** usage goes up 8–11 points, then drops back over about 12 hours, like an upload-then-delete or retention job.`),
].join('\n');
const doneRun = (patch: Item = {}) => workItem('conv:r1', boardOrigin('t1', 'review'), {
  kind: 'conversation', title: 'Review: Poslat rozpočet Janě', open_url: CHAT_URL, external: external(1, 'Poslat rozpočet Janě'),
  state: 'done', step: null, actions: ['open', 'send'], cost_usd: 0.39, ...patch,
});
const BOARD_URL = (theme: string) => `http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?work=1&board=1&inline=1&theme=${theme}&lang=en`;

for (const [device, viewport, theme, lines] of [['390', { width: 390, height: 844 }, 'dark', 12], ['1366', { width: 1366, height: 768 }, 'light', 16]] as const) {
  test.describe(`work result, ${device} ${theme}`, () => {
    test.use({ viewport, hasTouch: device === '390', isMobile: device === '390' });

    test('renders as markdown in a bounded scroll box, and a deliverable shows as a card', async ({ page }) => {
      const errors: string[] = [];
      page.on('pageerror', err => errors.push(err.message));
      const { announce } = await boardServer(page);
      await page.goto(BOARD_URL(theme));
      await expect(page.locator('[data-item-key="t1"]')).toBeVisible({ timeout: 30_000 });
      await announce([doneRun({ last_result: { summary: LONG_RESULT, deliverable_id: null, at: minutesAgo(1) } })]);
      const card = page.locator('[data-work-row="t1"] article');
      const text = card.getByTestId('work-result-text');
      await expect(text.locator('strong').first()).toContainText('FCB-DR8P-BI-STD-02');
      expect(await text.textContent()).not.toContain('**');
      expect(await text.locator('li').count()).toBe(16);
      const box = await text.evaluate(node => {
        const style = getComputedStyle(node);
        return { client: node.clientHeight, scroll: node.scrollHeight, line: parseFloat(style.lineHeight), overflowY: style.overflowY, overscroll: style.overscrollBehaviorY };
      });
      expect(box.scroll).toBeGreaterThan(box.client);
      expect(box.client / box.line).toBeCloseTo(lines, 0);
      expect(box.overflowY).toBe('auto');
      expect(box.overscroll).toBe('contain');
      await expect(text).toHaveAttribute('data-faded', 'true');
      await expect(card.getByTestId('work-result-show-all')).toBeVisible();
      // The card does not grow with the text: the next row stays on screen.
      expect((await card.boundingBox())!.height).toBeLessThan(viewport.height * 0.8);
      if (CAPTURES) await page.screenshot({ path: `${CAPTURES}/work-result-long-${device}-${theme}.png` });
      await text.evaluate(node => { node.scrollTop = node.scrollHeight; });
      await expect(text).not.toHaveAttribute('data-faded', 'true');

      // A deliverable is a card that opens as a document link does everywhere.
      await announce([doneRun({ last_result: { summary: 'The report is attached.', deliverable_id: 'dlv_disk', deliverable_title: 'Disk usage investigation', at: minutesAgo(0) } })]);
      const document = card.getByTestId('work-result-deliverable');
      await expect(document).toHaveAttribute('href', '/d/dlv_disk');
      await expect(document).toHaveAttribute('data-workspace-launch', '');
      await expect(document).toContainText('Disk usage investigation');
      expect((await document.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      if (CAPTURES) await page.screenshot({ path: `${CAPTURES}/work-result-deliverable-${device}-${theme}.png` });

      // A run that produced only a deliverable: the card is the content.
      await announce([doneRun({ last_result: { summary: null, deliverable_id: 'dlv_disk', deliverable_title: 'Disk usage investigation', at: minutesAgo(0) } })]);
      await expect(card.getByTestId('work-result-text')).toHaveCount(0);
      await expect(card.getByTestId('work-result-deliverable')).toHaveClass(/primary/);
      expect(errors).toEqual([]);
    });
  });
}

test('row buttons stay disabled while the run works, survive a reload, and follow up once it is done', async ({ page }) => {
  const { state, announce } = await boardServer(page);
  await page.goto(BOARD_URL('dark'));
  const row = page.locator('[data-item-key="t1"]');
  const verbs = row.locator('[data-item-verb]');
  const review = row.locator('[data-item-verb="review"]');
  await expect(review).toBeEnabled({ timeout: 30_000 });
  await announce([doneRun({ state: 'running', actions: ['open', 'cancel'], last_result: null })]);
  await expect(review).toBeDisabled();
  await expect(review).toHaveAttribute('aria-busy', 'true');
  for (const button of await verbs.all()) await expect(button).toBeDisabled();
  // The server state is the source: a reload (or another device) shows it the same.
  await page.reload();
  await expect(row.locator('[data-item-verb="review"]')).toBeDisabled({ timeout: 30_000 });

  // The push that ends the run frees the row; the verb now follows up.
  await announce([doneRun({ last_result: { summary: 'Reviewed.', deliverable_id: null, at: minutesAgo(0) } })]);
  await expect(review).toHaveText('Follow up');
  for (const button of await verbs.all()) await expect(button).toBeEnabled();
  await review.click();
  const sheet = page.getByRole('dialog', { name: /Start work on/ });
  await expect(sheet.getByRole('radio', { name: 'Follow up on the existing run' })).toBeChecked();
  await expect(sheet.getByRole('radio', { name: 'Start a new one' })).toBeVisible();
  await sheet.getByTestId('start-work-text').fill('Did you check the attachments?');
  await sheet.getByTestId('start-work-submit').click();
  await expect.poll(() => state.sent).toEqual([{ text: 'Did you check the attachments?', idempotency_key: expect.any(String) }]);
  expect(state.starts).toHaveLength(0);
});

test('a double tap on Start makes one run; a refused start frees the row at once', async ({ page }) => {
  const { state } = await boardServer(page, { failStarts: 1, replyDelay: 400 });
  await page.goto(BOARD_URL('dark'));
  const row = page.locator('[data-item-key="t1"]');
  const review = row.locator('[data-item-verb="review"]');
  await review.click();
  const sheet = page.getByRole('dialog', { name: /Start work on/ });
  await sheet.getByTestId('start-work-submit').dblclick();
  await expect(sheet.getByRole('alert')).toBeVisible();
  expect(state.starts).toHaveLength(1);
  // Refused before the server accepted it: nothing waits on this row.
  await expect(review).toBeEnabled();

  await sheet.getByTestId('start-work-submit').dblclick();
  await expect(review).toBeDisabled();
  await expect(sheet).toHaveCount(0);
  expect(state.starts).toHaveLength(2);
  // Until the run is terminal there is no second start, even before any push arrived.
  await review.click({ force: true });
  await expect(page.getByRole('dialog', { name: /Start work on/ })).toHaveCount(0);
  expect(state.starts).toHaveLength(2);
});

test.describe('follow-up on the card, 390', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

  test('goes to the same run, and the answer lands in the same card', async ({ page }) => {
    const { message } = await import('./chat-surface-contract-fixture');
    const turn = (index: number, role: 'user' | 'assistant', content: string, turnId: string) => ({ ...message(index, content), role, turn_id: turnId });
    const { state, announce } = await boardServer(page);
    state.thread = [turn(1, 'user', 'Review the item.', 't1'), turn(2, 'assistant', 'The disk fills in about 25 hours.', 't1')];
    await page.goto(BOARD_URL('dark'));
    await expect(page.locator('[data-item-key="t1"]')).toBeVisible({ timeout: 30_000 });
    await announce([doneRun({ last_result: { summary: 'The disk fills in about 25 hours.', deliverable_id: null, at: minutesAgo(5) } })]);
    const card = page.locator('[data-work-row="t1"] article');
    await card.getByTestId('work-follow-up-field').click();
    await card.getByRole('textbox', { name: 'Follow up' }).fill('Is it the backup job?');
    await card.getByRole('button', { name: 'Follow up' }).click();
    // Into the run's own conversation, through its item: no second run.
    await expect.poll(() => state.sent).toEqual([{ text: 'Is it the backup job?', idempotency_key: expect.any(String) }]);
    expect(state.starts).toHaveLength(0);

    // The agent works on it: the card and the row buttons wait.
    state.thread = [...state.thread, turn(3, 'user', 'Is it the backup job?', 't2')];
    await announce([doneRun({ state: 'running', actions: ['open', 'cancel'] })]);
    await expect(card.getByTestId('work-follow-up-field')).toBeDisabled();
    await expect(page.locator('[data-item-key="t1"] [data-item-verb="review"]')).toBeDisabled();
    await expect(card.getByTestId('work-result-text')).toHaveCount(0);

    // Its answer arrives in the same card, under the question.
    state.thread = [...state.thread, turn(4, 'assistant', 'Yes: the **nightly backup** copies 20 GB to this disk.', 't2')];
    await announce([doneRun({ last_result: { summary: 'Yes: the **nightly backup** copies 20 GB to this disk.', deliverable_id: null, at: minutesAgo(0) } })]);
    await expect(card.getByTestId('work-thread-question')).toContainText('Is it the backup job?');
    await expect(card.getByTestId('work-result-text')).toContainText('nightly backup');
    await expect(card.getByTestId('work-thread-earlier')).toContainText('1 earlier');
    await expect(card.getByTestId('work-follow-up-field')).toBeEnabled();
    await expect(page.locator('[data-item-key="t1"] [data-item-verb="review"]')).toHaveText('Follow up');
    if (CAPTURES) await page.screenshot({ path: `${CAPTURES}/work-follow-up-thread-390-dark.png` });
  });
});

test('a message to a running task goes through its work item from the card', async ({ page }) => {
  const { state, announce } = await boardServer(page);
  await page.goto(BOARD_URL('dark'));
  await expect(page.locator('[data-item-key="t1"]')).toBeVisible({ timeout: 30_000 });
  await announce([workItem('task:t5', boardOrigin('t1', 'review'), { external: external(1, 'Poslat rozpočet Janě'), actions: ['open', 'send', 'cancel'] })]);
  const card = page.locator('[data-work-row="t1"] article');
  await card.getByTestId('work-follow-up-field').click();
  await card.getByRole('textbox', { name: 'Follow up' }).fill('Use the cheaper supplier.');
  await card.getByRole('button', { name: 'Follow up' }).click();
  await expect.poll(() => state.sent).toEqual([{ text: 'Use the cheaper supplier.', idempotency_key: expect.any(String) }]);
  // A finished task takes no message; it continues in a task chat instead.
  await announce([workItem('task:t5', boardOrigin('t1', 'review'), { external: external(1, 'Poslat rozpočet Janě'), state: 'done', step: null, actions: ['open', 'continue'],
    last_result: { summary: 'Ordered.', deliverable_id: null, at: minutesAgo(0) } })]);
  await expect(card.getByTestId('work-continue-chat')).toBeVisible();
  await expect(card.getByTestId('work-follow-up-field')).toHaveCount(0);
  // The server offers `continue` to the owner only: without it a reader gets neither control.
  await announce([workItem('task:t5', boardOrigin('t1', 'review'), { external: external(1, 'Poslat rozpočet Janě'), state: 'done', step: null, actions: ['open'],
    last_result: { summary: 'Ordered.', deliverable_id: null, at: minutesAgo(0) } })]);
  await expect(card.getByTestId('work-continue-chat')).toHaveCount(0);
  await expect(card.getByTestId('work-follow-up-field')).toHaveCount(0);
});

test('a reader who does not own the board gets no way to start work', async ({ page }) => {
  await boardServer(page);
  await page.goto('http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?board=1&theme=dark&lang=en');
  await expect(page.locator('[data-item-key="t1"]')).toBeVisible();
  await expect(page.locator('[data-item-start]')).toHaveCount(0);
  await page.locator('[data-item-key="t1"]').focus();
  await page.keyboard.press('w');
  await expect(page.getByRole('dialog', { name: /Start work on/ })).toHaveCount(0);
});

test('work a row action started sits under the row, compact, and is answered inline', async ({ page }) => {
  const errors: string[] = [];
  const answers: unknown[] = [];
  page.on('pageerror', err => errors.push(err.message));
  await page.route(url => url.pathname.startsWith('/api/') && !url.pathname.startsWith('/api/v1/work-items'),
    route => {
      const path = new URL(route.request().url()).pathname;
      if (path === '/api/auth/me') return route.fulfill({ json: { email: 'reader@example.com', role: 'user', is_active: true } });
      if (path === '/api/readyz') return route.fulfill({ json: { status: 'ok' } });
      return route.request().url().includes('/agents') ? route.fulfill({ json: AGENTS }) : route.fulfill({ status: 404, json: {} });
    });
  const set = await workServer(page, 'lin_items', answers);
  await page.goto('http://127.0.0.1:6147/e2e/fixtures/rich-items/index.html?work=1&theme=dark');
  await expect(page.getByRole('button', { name: 'Další akce: Objednat servis auta' })).toBeVisible();
  // The server filed a delegation's work under row t2; it now needs an answer.
  const origin = { type: 'document', id: 'lin_items', anchor: 'action:delegate:t2' };
  await set([workItem('task:t_run1', origin, { title: 'Předat: Objednat servis auta', state: 'waiting_for_you',
    actions: ['open', 'answer', 'cancel'], waiting: { kind: 'question', prompt: 'Na který den mám servis objednat?', options: [], since: null } })]);
  const work = page.getByRole('group', { name: /Objednat servis auta/ }).filter({ hasText: 'Předat' });
  // The fixture document declares `language: cs`, so its work cards speak Czech
  // (work-item-view.ts: a document's declared language wins over the English UI).
  await expect(work).toContainText('Čeká na tebe');
  await work.getByRole('button', { name: /Předat: Objednat servis auta/ }).click();
  await work.getByRole('textbox', { name: 'Odpovědět' }).fill('Ve čtvrtek ráno');
  if (CAPTURES) await page.screenshot({ path: `${CAPTURES}/item-row-waiting-1440-dark.png` });
  await work.getByRole('button', { name: 'Odeslat' }).click();
  await expect(work).toContainText('Probíhá');
  expect(answers).toEqual([{ note: 'Ve čtvrtek ráno' }]);
  expect(errors).toEqual([]);
});
