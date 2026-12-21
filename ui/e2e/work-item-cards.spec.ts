import { expect, test, type Page } from '@playwright/test';
import { deliverable, deliverableId, libraryItem } from './fixtures/resource-revisions/data';

// Live work cards where the work started. The server is mocked: each state change is a new
// work-items list behind a `work_invalidated` frame delivered through the real realtime client.
const CAPTURES = process.env.WORK_ITEM_CAPTURES;

const AGENTS = { items: [{ agent_id: 'agent_a', name: 'scout', display_name: 'Scout', avatar_url: null }], next_cursor: null };
type Item = Record<string, unknown>;
const minutesAgo = (n: number) => new Date(Date.now() - n * 60_000).toISOString();
function workItem(id: string, origin: { type: string; id: string; anchor: string }, patch: Item): Item {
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
  await expect(card).toContainText('Spouští se…');

  const origin = { type: 'document', id: 'dlv_lineage', anchor: 'fbt_find' };
  await set([workItem('task:t1', origin, {})]);
  await expect(card).toContainText('Běží · 2 min');
  await expect(card).toContainText('Krok 1/2: Hledání');
  await expect(card).toHaveAttribute('data-work-item', 'task:t1');
  if (CAPTURES) await page.screenshot({ path: `${CAPTURES}/follow-up-running-1440-dark.png` });

  await set([workItem('task:t1', origin, { state: 'waiting_for_you', actions: ['open', 'answer', 'cancel'],
    waiting: { kind: 'question', prompt: 'Jaký limit mám držet?', options: ['Do 5 000 Kč', 'Bez limitu'], since: minutesAgo(0) } })]);
  await expect(card).toContainText('Čeká na tebe');
  await expect(card).toContainText('Jaký limit mám držet?');
  await card.getByRole('button', { name: 'Do 5 000 Kč' }).click();
  await expect(card).toContainText('Běží');
  expect(answers).toEqual([{ option: 'Do 5 000 Kč' }]);

  await set([workItem('task:t1', origin, { state: 'done', step: null, actions: ['open'],
    last_result: { summary: 'Našel jsem tři další nabídky.', deliverable_id: 'dlv_result', at: minutesAgo(0) } })]);
  await expect(card).toContainText('Hotovo');
  await expect(card).toContainText('Našel jsem tři další nabídky.');
  await expect(card.getByRole('link', { name: 'Výsledek' })).toHaveAttribute('href', '/d/dlv_result');
  expect(errors).toEqual([]);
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
  await expect(work).toContainText('Waiting for you');
  await work.getByRole('button', { name: /Předat: Objednat servis auta/ }).click();
  await work.getByRole('textbox', { name: 'Answer' }).fill('Ve čtvrtek ráno');
  if (CAPTURES) await page.screenshot({ path: `${CAPTURES}/item-row-waiting-1440-dark.png` });
  await work.getByRole('button', { name: 'Send' }).click();
  await expect(work).toContainText('Running');
  expect(answers).toEqual([{ note: 'Ve čtvrtek ráno' }]);
  expect(errors).toEqual([]);
});
