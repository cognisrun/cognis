import { expect, test, type Locator, type Page, type WebSocketRoute } from '@playwright/test';

import { installTaskCockpitFixture } from './task-cockpit-fixture';
import { DEFAULT_USER_PREFERENCES } from '../src/lib/user-preferences';

/**
 * The dashboard home against a seeded API: no status tab strip, a greeting
 * heading, the agents strip and recent conversations on the first phone screen, a launcher for the
 * command palette instead of a search field, every provider's quota windows, plain task states.
 * Set DASHBOARD_HOME_SHOTS=<dir> to also write one screenshot per case.
 */
test.use({ serviceWorkers: 'block' });

const SHOTS = process.env.DASHBOARD_HOME_SHOTS;
const RAW_REASON = 'Intaris record_events failed (HTTP 409)';
const minutesAgo = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();
const inMinutes = (minutes: number) => new Date(Date.now() + minutes * 60_000).toISOString();
const initials = (name: string) => `data:image/svg+xml,${encodeURIComponent(
  `<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="64" fill="#6b4f3a"/><text x="32" y="42" font-size="30" text-anchor="middle" fill="#fff" font-family="sans-serif">${name[0]}</text></svg>`)}`;

const budgetDocId = 'dlv_budget_review';

const agents = ['Atlas', 'Forge', 'Vela', 'Iris'].map((name) => ({
  agent_id: `agent-${name.toLowerCase()}`, name, display_name: name, avatar_url: initials(name), status: 'active',
  agent_type: 'primary', profiles: [],
}));
const conversation = (id: string, title: string, agent: string, overrides: Record<string, unknown> = {}) => ({
  conversation_id: id, agent_id: `agent-${agent}`, title, title_source: 'manual', project_id: null, status: 'active',
  user_email: 'owner@cognis.test', context: { type: 'web', ref: null, platform_data: {}, memory_labels: {} },
  active_session_id: null, pending_notification_types: [], starred_at: null, has_unread: false, has_active_turn: false,
  last_read_at: null, last_message_at: minutesAgo(30), attention_actions: [], ...overrides,
});
const directChat = (agent: string, overrides: Record<string, unknown> = {}) => conversation(`conv-main-${agent}`, agent, agent, {
  context: { type: 'web', ref: `web:agent_direct:owner@cognis.test:agent-${agent}`, platform_data: { kind: 'agent_direct' }, memory_labels: {} },
  last_message_at: minutesAgo(2), ...overrides,
});
// Atlas waits for an answer, Forge has an unread reply, Iris is working, Vela is quiet; Vela spoke last, Iris first.
const directChats = [
  directChat('atlas', { pending_notification_types: ['gate'], has_unread: true, last_message_at: minutesAgo(3) }),
  directChat('forge', { has_unread: true, last_message_at: minutesAgo(9) }),
  directChat('vela', { last_message_at: minutesAgo(1) }),
  directChat('iris', { has_active_turn: true, last_message_at: minutesAgo(50) }),
];
const DAY = 24 * 60;
// Twelve topic conversations, newest first, from minutes ago to weeks ago; one belongs to a project.
const topics = [
  conversation('conv-release', 'Release 0.26 — architect', 'forge', {
    pending_notification_types: ['gate'], has_unread: true, last_message_at: minutesAgo(5),
  }),
  conversation('conv-checkout', 'Checkout redesign', 'iris', { has_active_turn: true, last_message_at: minutesAgo(12), project_id: 'proj-shop', project_name: 'Webshop' }),
  conversation('conv-apps', 'Map the Apps and evolve the dynamic microapps', 'atlas', { last_message_at: minutesAgo(18 * 60) }),
  conversation('conv-sync', 'Sync protocol v3', 'vela', { last_message_at: minutesAgo(90) }),
  conversation('conv-tiles', 'Renovation tile quotes', 'atlas', { last_message_at: minutesAgo(240) }),
  conversation('conv-tax', 'Tax return questions', 'forge', { last_message_at: minutesAgo(32 * 60) }),
  conversation('conv-trip', 'Trip planning: Lisbon in March', 'vela', { last_message_at: minutesAgo(3 * DAY), icon: 'lucide:plane', icon_source: 'cognis' }),
  conversation('conv-router', 'Home router firmware', 'iris', { last_message_at: minutesAgo(5 * DAY) }),
  conversation('conv-recipes', 'Weekly recipes', 'atlas', { last_message_at: minutesAgo(9 * DAY) }),
  conversation('conv-garden', 'Garden irrigation sketch', 'forge', { last_message_at: minutesAgo(15 * DAY) }),
  conversation('conv-bike', 'Bike service checklist', 'vela', { last_message_at: minutesAgo(21 * DAY) }),
  conversation('conv-photos', 'Photo archive cleanup', 'iris', { last_message_at: minutesAgo(40 * DAY) }),
];
// Everything the server returns by default; direct chats only when asked for.
const conversations = [...topics, ...directChats];
const PAGE = 8;
const task = (id: string, title: string, status: string, overrides: Record<string, unknown> = {}) => ({
  task_id: id, title, status, priority: 0, agent_id: 'agent-atlas', workflow_id: null, project_id: null,
  source_type: 'chat', source_ref: null, created_at: minutesAgo(60), started_at: minutesAgo(60),
  completed_at: null, updated_at: minutesAgo(10), result_summary: null, attention_actions: [], ...overrides,
});
const column = (items: unknown[], extra: Record<string, unknown> = {}) => ({
  items, groups: [], cursor: null, has_more: false, total_count: items.length, ...extra,
});
const board = {
  columns: {
    running: column([
      task('t-run-1', 'Checkout review', 'running', { agent_id: 'agent-forge', started_at: minutesAgo(12) }),
      task('t-run-2', 'Nightly index maintenance', 'running', { source_type: 'scheduler' }),
    ]),
    paused: column([
      task('t-ask', 'Hotfix branch question', 'paused', { attention_type: 'step_question', agent_id: 'agent-forge' }),
      task('t-stuck', 'Sync protocol tests', 'paused', { result_summary: RAW_REASON, agent_id: 'agent-vela' }),
    ]),
    done: column([
      task('t-done-1', 'Compare tile quotes', 'completed', { completed_at: minutesAgo(20) }),
      task('t-done-2', 'Weekly digest', 'completed', { completed_at: minutesAgo(45) }),
      task('t-bad', 'Export invoices', 'failed', { completed_at: minutesAgo(50), updated_at: minutesAgo(50) }),
    ]),
  },
};
// The same work as live work items: the server's read model of tasks and agent conversations.
const workItem = (id: string, title: string, state: string, overrides: Record<string, unknown> = {}) => ({
  id: `task:${id}`, kind: 'task', title, agent_id: 'agent-atlas', project_id: null,
  origin: { type: 'chat', id: 'conv-release', anchor: null }, external: null, state, waiting: null,
  step: null, last_result: null, failure: null, open_url: `/tasks/${id}`, started_at: minutesAgo(12),
  updated_at: minutesAgo(10), actions: ['open', 'cancel'], ...overrides,
});
// An agent conversation a chat started: a work item, not background work.
const chatWorker = (id: string, chat: string, startedAt: string) => workItem(id, 'Worker', 'running', {
  id: `conv:${id}`, kind: 'conversation', agent_id: 'agent-vela', origin: { type: 'chat', id: chat, anchor: null },
  open_url: `/chat/${id}`, started_at: startedAt, actions: ['open', 'cancel', 'send'],
});
const workItems = [
  workItem('t-run-1', 'Checkout review', 'running', { agent_id: 'agent-forge', step: { name: 'Review', index: 1, count: 3 } }),
  workItem('t-run-2', 'Nightly index maintenance', 'running', { origin: { type: 'schedule', id: 's1', anchor: null } }),
  workItem('t-ask', 'Hotfix branch question', 'waiting_for_you', {
    agent_id: 'agent-forge', actions: ['answer', 'open', 'cancel'],
    waiting: { kind: 'question', prompt: 'Which branch should the hotfix target?', options: ['main', 'release/0.26'], since: minutesAgo(8) },
  }),
  workItem('t-stuck', 'Sync protocol tests', 'paused', { agent_id: 'agent-vela' }),
  workItem('t-bad', 'Export invoices', 'failed', {
    updated_at: minutesAgo(50), failure: { reason: 'The invoice export timed out', at: minutesAgo(50) }, actions: ['open', 'retry'],
  }),
];
const limit = (used: number, minutes: number, resetsInMinutes: number) => ({
  used_percent: used, window_duration_mins: minutes, resets_at: inMinutes(resetsInMinutes),
});
const monitor = (id: string, name: string, primary: unknown, secondary: unknown, additional: unknown[] = []) => ({
  provider_id: id, display_name: name, monitoring: { enabled: true, interval_minutes: 15, warning_percent: 20, critical_percent: 0 },
  health_status: 'healthy', health_detail: '', health_checked_at: minutesAgo(1), checked_at: minutesAgo(1), next_refresh_at: inMinutes(14),
  usage: { provider_id: id, ok: true, source: 'api', usage_url: null, fetched_at: minutesAgo(1), plan_type: 'pro', primary, secondary,
    credits: null, rate_limit_reached_type: null, allowed: true, limit_reached: false, additional_rate_limits: additional },
  error: null, alert_severity: null, stale: false,
});
const extraLimit = (id: string, name: string, primary: unknown, secondary: unknown = null) => ({
  limit_id: id, limit_name: name, primary, secondary, allowed: true, limit_reached: false,
});
// Three Anthropic accounts at their limit used to fill the card and hide Codex.
const monitors = [
  monitor('claude', 'Claude', limit(78, 300, 90), limit(41, 10080, 3000), [extraLimit('opus', 'Opus weekly limit', limit(64, 10080, 3000))]),
  monitor('claude-work', 'Anthropic (Work)', limit(100, 300, 40), limit(100, 10080, 2000)),
  monitor('claude-2', 'Anthropic 2', limit(12, 300, 200), limit(100, 10080, 4000)),
  monitor('codex', 'Codex', limit(23, 300, 150), limit(55, 10080, 5000), [extraLimit('spark', 'Codex Spark', limit(9, 300, 150), limit(18, 10080, 5000))]),
];
// Document ids have the real `dlv_<32 hex>` shape, which is what recent links are recognised by.
const docId = (text: string) => `dlv_${Buffer.from(text).toString('hex').padEnd(32, '0').slice(0, 32)}`;
const entryId = (configuration: string) => docId(`entry-${configuration}`);
const reportDocId = docId('checkout-report');
// Real-shaped icons: a bundled glyph id or a lucide name, each with its own accent, as installed apps report them.
const appTile = (id: string, title: string, badge: number | null, icon: string, accent: string) => ({
  id, package_id: `pkg-${id}`, package_name: title, package_version: '1.0.0', title, status: 'active', status_detail: null,
  app: { icon: { name: icon }, accent, category: 'work', entry: 'dashboard' }, icon_url: null,
  entry: { kind: 'deliverable', id: entryId(id), title: null }, badge, updated_at: minutesAgo(100), health_status: 'ok',
  health_issue_count: 0, needs_owner_approval: false, project_id: null, owner_email: 'owner@cognis.test', owner_name: null, can_manage: true,
});
// Starred documents of mixed kinds; one is an installed app's own document (Journal), shown with the app icon.
const starred: Array<[string, string, string, string]> = [
  ['Checkout redesign — design report', 'rich', 'deliverable', 'doc-report'],
  ['Studio daily', 'markdown', 'deliverable', 'doc-studio'],
  ['Lease agreement', 'application/pdf', 'artifact', 'doc-lease'],
  ['Journal — this week', 'rich', 'deliverable', entryId('pcfg_journal')],
  ['Budget 2027', 'text/csv', 'artifact', 'doc-budget'],
  ['Kitchen render', 'image/png', 'artifact', 'doc-kitchen'],
  ['export-settings', 'application/json', 'artifact', 'doc-settings'],
];
const favourites = starred.map(([title, format, kind, id], index) => ({
  id, kind, title, format, updated_at: minutesAgo(120 + index * 400),
  created_at: minutesAgo(900), owner_email: 'owner@cognis.test', is_favorite: true, size_bytes: 10, status: 'approved', origin: 'agent',
  is_readonly: false, revision: 1, agent_id: null, agent_name: null, project_id: null, project_name: null, conversation_id: null,
  conversation_title: null, task_id: null, task_title: null, lineage_id: id,
}));

async function seed(page: Page, family: string, theme: 'light' | 'dark', { windows = false }: { windows?: boolean } = {}) {
  await installTaskCockpitFixture(page, { dashboardWorkspaceWindows: windows });
  // What the server holds now; a test changes it and announces the change with a work_invalidated frame.
  const live = { work: structuredClone(workItems) as Array<Record<string, any>>, board: structuredClone(board), revision: 1, answers: [] as unknown[] };
  const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
  preferences.display.theme = theme;
  preferences.display.theme_family = family as typeof preferences.display.theme_family;
  preferences.display.dashboard_workspace_windows = windows;
  await page.route('**/api/v1/user-preferences', (route) => route.fulfill({ json: preferences }));
  // Recently opened on this device: an app's own document, a report and an app.
  const recent = [
    { href: `/d/${entryId('pcfg_journal')}`, at: Date.now() - 3 * 60_000 },
    { href: `/d/${reportDocId}`, at: Date.now() - 40 * 60_000 },
    { href: `/d/${budgetDocId}`, at: Date.now() - 90 * 60_000 },
    { href: '/apps/pcfg_car', at: Date.now() - 2 * 3_600_000 },
  ];
  await page.addInitScript((entries) => {
    window.localStorage.setItem('cognis.dashboard.recent.v1:owner@cognis.test', JSON.stringify(entries));
  }, recent);
  await page.route('**/api/v1/link-previews', (route) => {
    const { links } = route.request().postDataJSON() as { links: string[] };
    const unavailable = { available: false, kind: null, open_href: null, app: null, document: null };
    const items = links.map((link) => {
      if (link === `/d/${entryId('pcfg_journal')}`) {
        return { link, available: true, kind: 'document', open_href: link, app: null,
          document: { kind: 'deliverable', id: entryId('pcfg_journal'), lineage_id: entryId('pcfg_journal'), title: 'Journal — this week', format: 'rich', icon: null } };
      }
      if (link === `/d/${reportDocId}`) {
        return { link, available: true, kind: 'document', open_href: link, app: null,
          document: { kind: 'deliverable', id: reportDocId, lineage_id: reportDocId, title: 'Checkout redesign — design report', format: 'rich', icon: null } };
      }
      if (link === `/d/${budgetDocId}`) {
        return { link, available: true, kind: 'document', open_href: link, app: null,
          document: { kind: 'deliverable', id: budgetDocId, lineage_id: budgetDocId, title: 'Budget review', format: 'rich', icon: null } };
      }
      if (link === '/apps/pcfg_car') {
        return { link, available: true, kind: 'app', open_href: link, document: null,
          app: { configuration_id: 'pcfg_car', package_id: 'pkg-pcfg_car', title: 'Car service', app: { icon: { name: 'car' }, accent: 'blue', category: 'work', entry: 'dashboard' }, icon_url: null, entry: null } };
      }
      return { link, ...unavailable };
    });
    return route.fulfill({ json: { items } });
  });
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { email: 'owner@cognis.test', role: 'user', name: 'Owner' } }));
  await page.route('**/api/health**', (route) => route.fulfill({ json: { status: 'ok', providers: {} } }));
  await page.route('**/api/v1/**', (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (route.request().method() !== 'GET') return route.fallback();
    const json = (body: unknown) => route.fulfill({ json: body });
    // A document link names the document; the window opens its newest revision.
    const revisions = /^\/api\/v1\/deliverables\/([^/]+)\/revisions$/.exec(path);
    if (revisions) return json({ revisions: [{ deliverable_id: revisions[1], revision: 1 }] });
    if (path === '/api/v1/agents') return json({ items: agents, has_more: false, next_cursor: null });
    if (path === '/api/v1/tasks/board') return json(live.board);
    if (path === '/api/v1/work-items') {
      const states = url.searchParams.getAll('state');
      const projectId = url.searchParams.get('project_id');
      const [originType, originId] = [url.searchParams.get('origin_type'), url.searchParams.get('origin_id')];
      const items = live.work.filter((item) => (!states.length || states.includes(item.state)) && (!projectId || item.project_id === projectId)
        && (!originId || (item.origin.type === originType && item.origin.id === originId)));
      return json({ items, next_cursor: null, revision: live.revision });
    }
    if (path === '/api/v1/conversations') {
      const all = url.searchParams.get('include_agent_direct') === 'true' ? conversations : topics;
      const offset = Number(url.searchParams.get('cursor') ?? 0);
      const items = all.slice(offset, offset + PAGE);
      const more = offset + PAGE < all.length;
      return json({ items, has_more: more, cursor: more ? String(offset + PAGE) : null });
    }
    if (path === '/api/v1/conversations/waiting') return json({ conversations: { items: [topics[0], directChats[0]], has_more: false, cursor: null }, active_conversation_ids: [] });
    if (path === '/api/v1/schedules') return json([{
      schedule_id: 's1', name: 'Nightly index maintenance', enabled: true, next_fire_at: inMinutes(22), agent_id: 'agent-atlas',
      consecutive_errors: 0, last_run_status: 'completed',
    }]);
    if (path === '/api/v1/projects') return json([]);
    if (path === '/api/v1/package-configurations') {
      return json([
        appTile('pcfg_myday', 'My Day', null, 'sun', 'amber'),
        appTile('pcfg_journal', 'Journal', 2, 'book', 'green'),
        appTile('pcfg_car', 'Car service', 1, 'car', 'blue'),
      ]);
    }
    if (path === '/api/v1/provider-monitor') {
      return json(monitors);
    }
    if (path === '/api/v1/library/items') {
      const offset = Number(url.searchParams.get('cursor') ?? 0);
      const size = Number(url.searchParams.get('limit') ?? 5);
      const more = offset + size < favourites.length;
      return json({ items: favourites.slice(offset, offset + size), next_cursor: more ? String(offset + size) : null });
    }
    if (path === '/api/v1/dashboard/issues') {
      return json({
        generated_at: minutesAgo(0), summary: { total: 1, critical: 0, warning: 1, info: 0, truncated: false },
        issues: [{ id: 'exec-1', severity: 'warning', kind: 'executor_degraded', title: 'Executor is degraded', detail: 'Degraded runtime',
          resource: { type: 'executor', id: 'exec-1', label: 'Executor' }, observed_at: null, action_url: '/settings', action_label: 'View' }],
      });
    }
    if (path === '/api/v1/conversations/background-work') {
      // Chat-local work only; tasks and agent conversations come from the work items.
      return json({
        background_work: { items: [], active_count: 0, truncated: false, generated_at: new Date().toISOString() },
        background_work_changed: true,
        agent_direct_chats: directChats.map((chat) => ({ agent: agents.find((item) => item.agent_id === chat.agent_id), conversation: chat })),
      });
    }
    const detail = /^\/api\/v1\/conversations\/([^/]+)$/.exec(path);
    const known = detail && conversations.find((item) => item.conversation_id === detail[1]);
    if (known) return json(known);
    return route.fallback();
  });
  // An inline action answers with the item's new state.
  await page.route('**/api/v1/work-items/*/*', (route) => {
    const [, id, action] = /\/work-items\/([^/]+)\/(\w+)$/.exec(decodeURIComponent(new URL(route.request().url()).pathname))!;
    const item = live.work.find((entry) => entry.id === id)!;
    if (action === 'answer') {
      live.answers.push(route.request().postDataJSON());
      Object.assign(item, { state: 'running', waiting: null, actions: ['open', 'cancel'], updated_at: new Date().toISOString() });
    }
    return route.fulfill({ json: item });
  });
  return live;
}

const themes = [['classic', 'dark'], ['classic', 'light'], ['porcelain', 'light'], ['paper', 'light'], ['gruvbox', 'dark']] as const;

for (const [family, theme] of themes) {
  test(`home is quiet and recent conversations come first (${family} ${theme})`, async ({ page }, info) => {
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(error.message));
    // Two workers have run on the Apps conversation for 18 hours; the row says "2 workers running", no duration.
    const live = await seed(page, family, theme);
    live.work.push(chatWorker('w1', 'conv-apps', minutesAgo(18 * 60)), chatWorker('w2', 'conv-apps', minutesAgo(18 * 60)));
    await page.goto('/');
    await expect(page.locator('html')).toHaveAttribute('data-theme-family', family);
    await expect(page.locator('html')).toHaveAttribute('data-resolved-theme', theme);

    await expect(page.getByRole('heading', { level: 1 })).toHaveCount(1);
    await expect(page.getByTestId('home-greeting')).toHaveText(/^Good (morning|afternoon|evening|night)$/);
    await expect(page.getByRole('tablist')).toHaveCount(0);
    await expect(page.getByTestId('dashboard-health-strip')).toHaveCount(0);

    // 6: search is the command palette launcher, not a field.
    const launcher = page.getByTestId('dashboard-launcher');
    await expect(launcher).toBeVisible();
    await expect(page.getByPlaceholder('Search')).toHaveCount(0);

    // 2: the agents strip is permanent, most recently active first, and its avatars report their chat
    // like the chat list: a ring while working, a dot for what waits and for what is unread.
    const strip = page.getByRole('navigation', { name: 'Agents' });
    await expect(strip.getByRole('button')).toHaveCount(4);
    expect(await strip.getByRole('button').evaluateAll((nodes) => nodes.map((node) => node.getAttribute('aria-label')))).toEqual([
      'Chat with Vela', 'Chat with Atlas, Waiting for approval', 'Chat with Forge, unread', 'Chat with Iris, working',
    ]);
    await expect(strip.getByTestId('dashboard-agent-avatar-agent-atlas').getByTestId('activity-avatar-attention')).toBeVisible();
    await expect(strip.getByTestId('dashboard-agent-avatar-agent-forge').getByTestId('activity-avatar-unread')).toBeVisible();
    await expect(strip.getByTestId('dashboard-agent-avatar-agent-iris').getByTestId('activity-avatar-orbit')).toBeVisible();
    await expect(strip.getByTestId('dashboard-agent-avatar-agent-vela').locator('[data-testid^="activity-avatar-"]:not([data-testid="activity-avatar"])')).toHaveCount(0);

    // 3: recent conversations are topics and projects only, by last activity, in plain time.
    const recent = page.getByRole('region', { name: 'Recent conversations' });
    await expect(recent.getByTestId('dashboard-conversation-row-conv-release')).toBeVisible();
    await expect(recent.getByTestId('dashboard-conversation-row-conv-release')).toContainText('Waiting for you');
    await expect(recent.getByTestId('dashboard-conversation-row-conv-checkout')).toContainText('Webshop');
    await expect(recent.getByTestId('dashboard-conversation-row-conv-apps')).toContainText('2 workers running');
    await expect(recent.getByTestId('dashboard-conversation-row-conv-apps')).toContainText(/18\s?h/);
    for (const direct of ['atlas', 'forge', 'vela', 'iris']) {
      await expect(page.getByTestId(`dashboard-conversation-row-conv-main-${direct}`)).toHaveCount(0);
    }
    await expect(recent).not.toContainText(/\d{3,} min/);
    // Five rows on a phone, six on a tablet, then Show more; a desktop layout lists them all in a card that scrolls.
    const isPhone = page.viewportSize()!.width < 768;
    const onDesktop = page.viewportSize()!.width >= 1024;
    if (onDesktop) await expect.poll(() => recent.getByRole('listitem').count()).toBeGreaterThanOrEqual(8);
    else await expect(recent.getByRole('listitem')).toHaveCount(isPhone ? 5 : 6);
    // Layout in the default state, before anything is expanded.
    const starredRegion = page.getByRole('region', { name: 'Starred documents' });
    const openedRegion = page.getByRole('region', { name: 'Recently opened' });
    await expect(starredRegion.getByTestId('dashboard-starred-item')).toHaveCount(onDesktop ? 6 : 5);
    await expect(openedRegion).toBeVisible();
    if (isPhone) {
      // Phone order: Needs you first, then agents and Apps, work, recent conversations, usage, starred, recently opened.
      const top = async (locator: Locator) => (await locator.boundingBox())!.y;
      const order = [
        page.getByTestId('dashboard-launcher'),
        page.getByRole('region', { name: 'Needs you' }),
        page.getByRole('navigation', { name: 'Agents' }),
        page.getByRole('navigation', { name: 'Apps' }),
        page.getByTestId('dashboard-work-strip'),
        recent,
        page.getByTestId('dashboard-providers'),
        starredRegion,
        openedRegion,
      ];
      const tops = [];
      for (const locator of order) tops.push(await top(locator));
      expect(tops, 'phone section order').toEqual([...tops].sort((a, b) => a - b));
    } else if (page.viewportSize()!.width >= 1024) {
      // Neither column runs far past the other with typical data.
      const bottom = async (locator: Locator) => { const box = (await locator.boundingBox())!; return box.y + box.height; };
      const leftEnd = await bottom(starredRegion);
      const rightEnd = await bottom(openedRegion);
      expect(Math.abs(leftEnd - rightEnd), `columns end at ${leftEnd} and ${rightEnd}`).toBeLessThanOrEqual(200);
    }
    if (SHOTS) {
      // The default state, before any list is expanded. The shell scrolls inside the viewport, so a tall viewport shows the page.
      const size = page.viewportSize()!;
      await page.setViewportSize({ width: size.width, height: size.width >= 1024 ? 1100 : 2100 });
      await page.waitForTimeout(400);
      await page.screenshot({ path: `${SHOTS}/home-${info.project.name}-${family}-${theme}.png` });
      await page.setViewportSize(size);
      await page.waitForTimeout(200);
    }
    // Nothing is pinned, so no row says so and no pin icon is drawn.
    await expect(recent).not.toContainText('Pinned');
    await expect(recent.locator('svg.lucide-pin')).toHaveCount(0);
    const viewport = page.viewportSize()!;
    const box = (await recent.getByTestId('dashboard-conversation-row-conv-release').boundingBox())!;
    expect(box.y + box.height, 'Recent conversations start inside the first screen').toBeLessThanOrEqual(viewport.height);
    // 5: the page never grows with a list. On a desktop layout the card has a fixed height from the start, its rows
    // scroll inside it at once and there is no Show more; below it Show more expands the card once to a bounded
    // height with the same scrolling. Reaching the end of the scroller asks the server for the next page.
    const pageHeight = () => page.evaluate(() => document.querySelector('[data-app-content]')!.scrollHeight);
    const heightBefore = await pageHeight();
    const desktop = viewport.width >= 1024;
    if (desktop) {
      const scroller = recent.getByTestId('dashboard-conversations-more-scroller');
      await expect(scroller).toBeVisible();
      await expect(recent.getByRole('button', { name: /Show (more|fewer)/ })).toHaveCount(0);
      // The first page of eight is in; the card shows six rows and a peek of the next.
      const scrollerBox = (await scroller.boundingBox())!;
      expect(scrollerBox.height, 'six rows and a peek of the next').toBeLessThanOrEqual(6.5 * 50 + 1);
      expect(scrollerBox.height, 'the card is filled to its height').toBeGreaterThan(5 * 50);
      await expect(recent.getByTestId('home-section-count')).toHaveText(/^(8|12)\+?$/);
      await expect(scroller).toHaveAttribute('data-edge-after', 'true');
      // Scrolling to its end asks the server for the next page and reaches the last row, without the page growing.
      await scroller.evaluate((node) => node.scrollTo({ top: node.scrollHeight }));
      await expect(recent.getByRole('listitem')).toHaveCount(12);
      await expect(recent.getByTestId('dashboard-conversation-row-conv-photos')).toBeVisible();
      await expect(scroller).toHaveAttribute('data-edge-after', 'false');
      expect(await pageHeight(), 'twelve rows later the page is no taller').toBeLessThanOrEqual(heightBefore);
    } else {
    await recent.getByTestId('dashboard-conversations-more').click();
    const scroller = recent.getByTestId('dashboard-conversations-more-scroller');
    await expect(scroller).toBeVisible();
    // The first page of eight fills the scroller only just, so the next page is already on its way.
    await expect(recent.getByRole('listitem')).toHaveCount(12);
    const scrollerBox = (await scroller.boundingBox())!;
    expect(scrollerBox.height, 'the expanded list keeps a bounded height').toBeLessThanOrEqual(Math.min(32 * 14, viewport.height * 0.6) + 1);
    expect(await pageHeight() - heightBefore, 'expanding does not push the page by more than the rows it shows').toBeLessThan(scrollerBox.height);
    await expect(scroller).toHaveAttribute('data-edge-after', 'true');
    await scroller.evaluate((node) => node.scrollTo({ top: node.scrollHeight }));
    await expect(recent.getByTestId('dashboard-conversation-row-conv-photos')).toBeVisible();
    expect(await pageHeight() - heightBefore, 'twelve rows later the page is still no taller than the scroller').toBeLessThan(scrollerBox.height);
    await recent.getByRole('button', { name: 'Show fewer' }).click();
    await expect(recent.getByRole('listitem')).toHaveCount(isPhone ? 5 : 6);
    }

    // 3: recently opened documents live in their own row; apps are not repeated there.
    const recentDocs = page.getByRole('region', { name: 'Recently opened' });
    await expect(recentDocs.getByTestId('dashboard-recent-document')).toHaveCount(2);
    await expect(recentDocs).toContainText('Checkout redesign — design report');
    await expect(recentDocs).toContainText('Budget review');
    // A short title shows whole; a long one wraps to two lines instead of one clipped line.
    for (const label of await recentDocs.getByTestId('dashboard-recent-document').locator('span.line-clamp-2').all()) {
      expect(await label.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);
      expect(await label.evaluate((node) => node.scrollHeight - node.clientHeight), 'label is not clipped').toBeLessThanOrEqual(1);
    }
    await expect(recentDocs.getByRole('link').first()).toHaveAttribute('data-workspace-launch', '');

    await expect(page.getByTestId('app-tile')).toHaveCount(3);
    // Each app shows its own glyph, not one shared fallback (lucide glyphs load lazily).
    await expect.poll(async () => new Set(await page.getByTestId('app-tile').locator('svg').evaluateAll(
      (nodes) => nodes.map((node) => node.innerHTML),
    )).size).toBe(3);
    await expect(page.getByRole('region', { name: 'Needs you' })).toBeVisible();
    // 1: every provider with quota, Codex included, one line each with its most used window.
    const usage = page.getByTestId('dashboard-providers');
    await expect(usage.getByTestId('dashboard-usage-provider')).toHaveCount(4);
    await expect(usage.getByTestId('dashboard-usage-provider').filter({ hasText: 'Codex' })).toContainText('Weekly');
    const claude = usage.getByTestId('dashboard-usage-provider').filter({ hasText: 'Claude' });
    await expect(claude).toContainText('78%');
    await claude.getByTestId('dashboard-usage-toggle').click();
    await expect(claude.getByTestId('dashboard-usage-limit')).toHaveCount(3);
    await expect(claude.getByTestId('dashboard-usage-limit').nth(2)).toContainText('Opus weekly limit');
    // Raw backend reasons never reach the home page.
    await expect(page.locator('body')).not.toContainText('Intaris');
    await expect(page.locator('body')).not.toContainText('HTTP 409');
    await expect(page.locator('body')).not.toContainText('Unread · Unread');
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
    // The page is called Dashboard everywhere, the greeting is its heading.
    await expect(page.locator('body')).not.toContainText('Control Center');

    if (viewport.width >= 1024) {
      const work = page.getByRole('region', { name: 'Work in flight' });
      // Work in flight sits under Needs you, so the columns stay balanced: Recent conversations and Usage on the right.
      const left = (await page.getByRole('region', { name: 'Needs you' }).boundingBox())!;
      const workBox = (await work.boundingBox())!;
      const continueBox = (await recent.boundingBox())!;
      const usageBox = (await page.getByTestId('dashboard-providers').boundingBox())!;
      expect(workBox.x).toBeCloseTo(left.x, 0);
      expect(workBox.y).toBeGreaterThan(left.y + left.height - 1);
      expect(continueBox.x).toBeGreaterThan(workBox.x + workBox.width - 1);
      expect(usageBox.x).toBeCloseTo(continueBox.x, 0);
      await expect(work).toContainText('Running');
      await expect(work).toContainText('Paused');
      await expect(work).toContainText('Failed');
      // What waits for you is in Needs you, as a card with its question, and only there.
      await expect(page.getByRole('region', { name: 'Needs you' })).toContainText('Which branch should the hotfix target?');
      await expect(work).not.toContainText('Hotfix branch question');
      await expect(work).not.toContainText('Nightly index maintenance');
      await expect(work.getByTestId('dashboard-work-summary')).toContainText('2 done today · next run in');
      // 7: hovering a Work in flight row highlights exactly the row, like the other lists, and nothing moves.
      const row = work.getByTestId('dashboard-task-row-task:t-run-1');
      await row.scrollIntoViewIfNeeded();
      // Position relative to the section, so a scroll that hover may cause does not count as a shift.
      const placement = async () => {
        const [rowBox, sectionBox] = [(await row.boundingBox())!, (await work.boundingBox())!];
        return { x: rowBox.x - sectionBox.x, y: rowBox.y - sectionBox.y, width: rowBox.width, height: rowBox.height, section: sectionBox.height };
      };
      const before = await placement();
      await row.getByRole('button', { name: /Checkout review/ }).hover();
      expect(await placement()).toEqual(before);
      const highlight = await row.locator('[data-work-item]').evaluate((node) => getComputedStyle(node).backgroundColor);
      expect(highlight).not.toBe('rgba(0, 0, 0, 0)');
      await expect(row.getByRole('button', { name: /Checkout review/ })).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    } else {
      await expect(page.getByTestId('dashboard-work-strip')).toContainText(/running/);
      // The strip opens the list in place, with the Board one tap away.
      await page.getByTestId('dashboard-work-strip').click();
      await expect(page.getByTestId('dashboard-task-row-task:t-run-1')).toBeVisible();
      await expect(page.getByTestId('dashboard-tasks-see-all')).toHaveAttribute('href', '/tasks');
      await page.getByTestId('dashboard-work-strip').click();
      await expect(page.getByTestId('dashboard-task-row-task:t-run-1')).toHaveCount(0);
      // The usage rows fit 390px without horizontal overflow.
      for (const provider of await usage.getByTestId('dashboard-usage-provider').all()) {
        expect(await provider.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);
      }
      // The launcher is a tappable bar at the top.
      const bar = (await launcher.boundingBox())!;
      expect(bar.width).toBeGreaterThan(viewport.width - 48);
      expect(bar.height).toBeGreaterThanOrEqual(44);
    }
    // 4: starred documents carry the Library's kind icons; an app's own document is in the Apps dock, not here.
    const starredSection = page.getByRole('region', { name: 'Starred documents' });
    await expect(starredSection.getByRole('heading', { name: 'Starred documents' })).toBeVisible();
    await expect(starredSection).toContainText('Studio daily');
    await expect(starredSection).not.toContainText('Journal — this week');
    await expect(starredSection.getByTestId('dashboard-starred-item')).toHaveCount(onDesktop ? 6 : 5);
    await expect(starredSection.getByTestId('resource-thumb').first()).toHaveAttribute('data-kind', 'rich');
    await expect(starredSection.getByTestId('resource-thumb').nth(2)).toHaveAttribute('data-kind', 'pdf');
    // 5: the six documents that are not apps scroll inside the card; with a desktop layout it is already so.
    if (!onDesktop) await starredSection.getByTestId('dashboard-starred-more').click();
    else await expect(starredSection.getByTestId('dashboard-starred-more')).toHaveCount(0);
    await expect(starredSection.getByTestId('dashboard-starred-more-scroller').getByTestId('dashboard-starred-item')).toHaveCount(6);
    await expect(starredSection).not.toContainText('Journal — this week');
    expect(errors).toEqual([]);
  });
}

// What opens over the dashboard: a window on a desktop, the entity or resource modal on a phone.
const surface = (page: Page) => (page.viewportSize()!.width < 768
  ? page.locator('[data-testid="dashboard-entity-modal"], [data-testid="library-resource-modal"], [role="dialog"]')
  : page.locator('[data-window-key]'));
const isPhoneViewport = (page: Page) => page.viewportSize()!.width < 768;
// With windows a desktop has its agents and apps in the dock; a phone, and a dashboard without windows, keep the
// strips. Only one of the two is ever on the page.
const agentButton = (page: Page, name: string) => page.getByTestId(`dashboard-agent-avatar-agent-${name}`)
  .or(page.getByTestId(`workspace-dock-agent-agent-${name}`));
const appButton = (page: Page, id: string, title: string) => page.getByTestId('app-tile').filter({ hasText: title })
  .or(page.getByTestId(`workspace-dock-app-${id}`));
const appButtons = (page: Page) => page.getByTestId('app-tile')
  .or(page.getByTestId('workspace-dock-launcher').locator('[data-dock-kind="app"]'));
async function launch(page: Page, href: string) {
  await page.evaluate((target) => {
    const link = document.createElement('a');
    link.href = target;
    link.setAttribute('data-workspace-launch', '');
    document.body.append(link);
    link.click();
    link.remove();
  }, href);
}

const opens: Array<[string, (page: Page) => Promise<void>]> = [
  ['a Work in flight row', async (page) => {
    if (isPhoneViewport(page)) await page.getByTestId('dashboard-work-strip').click();
    await page.getByTestId('dashboard-task-row-task:t-run-1').getByRole('button', { name: /Checkout review/ }).click();
  }],
  ['a recent conversation', (page) => page.getByTestId('dashboard-conversation-row-conv-release').getByRole('button').click()],
  ['an agent', (page) => agentButton(page, 'vela').click()],
  ['a starred document', (page) => page.getByTestId('dashboard-starred-item').first().click()],
  ['a recently opened document', (page) => page.getByTestId('dashboard-recent-document').first().click()],
  ['an app', (page) => appButton(page, 'pcfg_car', 'Car service').click()],
];

for (const [name, open] of opens) {
  test(`${name} opens over the dashboard and does not navigate away`, async ({ page }) => {
    test.skip(isPhoneViewport(page) && (name === 'a recent conversation' || name === 'an agent'),
      'a phone opens a chat as the chat page (see the next test)');
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await seed(page, 'classic', 'dark', { windows: true });
    await page.goto('/');
    await expect(page.getByTestId('dashboard-launcher')).toBeVisible();
    await expect(appButtons(page)).toHaveCount(3);
    // Preferences decide between windows and modals; the layer is there once they are in.
    await expect(page.getByTestId('workspace-layer')).toBeAttached();
    const navigations: string[] = [];
    page.on('framenavigated', (frame) => { if (frame === page.mainFrame()) navigations.push(new URL(frame.url()).pathname); });

    await open(page);

    await expect(surface(page).first()).toBeVisible();
    await page.waitForTimeout(300);
    expect(new URL(page.url()).pathname, 'the dashboard is still the page').toBe('/');
    expect(navigations.filter((path) => path !== '/'), 'no navigation left the dashboard').toEqual([]);
    expect(errors).toEqual([]);
  });
}

// A phone has no windows: a chat opened from the dashboard is the chat page itself, with its own header, actions
// and composer, and Back (in the header or the browser's) returns to the dashboard.
for (const [name, open, id] of [
  ['an agent\'s main chat', (page: Page) => agentButton(page, 'vela').click(), 'conv-task-chat'],
  ['a recent conversation', (page: Page) => page.getByTestId('dashboard-conversation-row-conv-release').getByRole('button').click(), 'conv-release'],
] as const) {
  test(`a phone opens ${name} as the chat page and returns to the dashboard`, async ({ page }) => {
    test.skip(!isPhoneViewport(page), 'a desktop opens chats as windows');
    await seed(page, 'classic', 'dark', { windows: true });
    await page.goto('/');
    await expect(page.getByTestId('workspace-layer')).toBeAttached();
    await open(page);
    await expect(page).toHaveURL(new RegExp(`/chat/${id}$`));
    await expect(page.locator('[data-testid="agent-quick-chat-modal"], [data-testid="dashboard-entity-modal"]')).toHaveCount(0);
    if (id === 'conv-task-chat') {
      await expect(page.getByRole('textbox', { name: /message/i })).toBeVisible({ timeout: 15_000 });
      if (SHOTS) await page.screenshot({ path: `${SHOTS}/phone-main-chat-390.png` });
    }
    await page.getByTestId('chat-return').click();
    await expect(page).toHaveURL(/\/$/);
    await expect(page.getByTestId('dashboard-launcher')).toBeVisible();
  });
}

/** Records the conversation list of the chat page on every DOM mutation (before the frame they belong to is
 *  painted) and on every animation frame, from the first document on. */
async function recordConversationList(page: Page) {
  await page.addInitScript(() => {
    const frames: Array<{ visible: boolean; width: number }> = [];
    (window as unknown as { __conversationListFrames: typeof frames }).__conversationListFrames = frames;
    const sample = () => {
      const list = document.querySelector('aside[aria-label="Conversation list"]');
      if (!list) return;
      const box = list.getBoundingClientRect();
      const style = getComputedStyle(list);
      frames.push({
        visible: style.display !== 'none' && style.visibility !== 'hidden' && box.width > 0 && box.height > 0
          && box.right > 0 && box.left < window.innerWidth,
        width: Math.round(box.width),
      });
    };
    new MutationObserver(sample).observe(document, { subtree: true, childList: true, attributes: true });
    const tick = () => { sample(); requestAnimationFrame(tick); };
    tick();
  });
}
const conversationListFrames = (page: Page) => page.evaluate(
  () => (window as unknown as { __conversationListFrames: Array<{ visible: boolean; width: number }> }).__conversationListFrames);

// The conversation list is a drawer on a phone, closed until it is asked for, and a column on a desktop that
// keeps the state the user left it in. A chat that is loading shows neither a drawer nor the wrong column.
test('a phone never shows the conversation list while a chat opened from the dashboard loads', async ({ page }) => {
  test.skip(!isPhoneViewport(page), 'a desktop opens chats as windows');
  await seed(page, 'classic', 'dark', { windows: true });
  await recordConversationList(page);
  await page.goto('/');
  await expect(page.getByTestId('workspace-layer')).toBeAttached();
  await page.getByTestId('dashboard-conversation-row-conv-release').getByRole('button').click();
  await expect(page).toHaveURL(/\/chat\/conv-release$/);
  await expect(page.getByRole('textbox', { name: /message/i })).toBeVisible({ timeout: 15_000 });
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const frames = await conversationListFrames(page);
  expect(frames.length).toBeGreaterThan(0);
  expect(frames.filter((frame) => frame.visible)).toEqual([]);
});

for (const saved of ['1', '0'] as const) {
  test(`a desktop chat page has the saved conversation list state from its first frame (${saved === '1' ? 'collapsed' : 'open'})`, async ({ page }) => {
    test.skip(page.viewportSize()!.width < 1280, 'a phone has a drawer');
    await seed(page, 'classic', 'dark');
    await page.addInitScript((state) => {
      window.localStorage.setItem('cognis-chat-sidebar-collapsed', state);
      window.localStorage.setItem('cognis-chat-sidebar-width', '320');
    }, saved);
    await recordConversationList(page);
    await page.goto('/chat/conv-release');
    await expect(page.getByRole('textbox', { name: /message/i })).toBeVisible({ timeout: 15_000 });
    await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const frames = await conversationListFrames(page);
    expect(frames.length).toBeGreaterThan(0);
    // Every frame, the first included, agrees with the saved state and its width.
    expect(frames.filter((frame) => frame.visible !== (saved === '0'))).toEqual([]);
    if (saved === '0') expect(frames.filter((frame) => frame.width !== 320)).toEqual([]);
  });
}

// On a desktop an agent's main chat and a topic chat are the same window: one header row with the title, the
// inspector toggle and the window buttons, no bar of the chat's own under it, and the composer.
test('an agent\'s main chat and a topic chat open as the same window with a composer', async ({ page }) => {
  test.skip(isPhoneViewport(page), 'a phone opens chats as the chat page');
  await seed(page, 'classic', 'dark', { windows: true });
  await page.goto('/');
  await expect(page.getByTestId('workspace-layer')).toBeAttached();
  await agentButton(page, 'vela').click();
  const main = page.locator('[data-window-key^="agent:"]');
  await page.getByTestId('dashboard-conversation-row-conv-release').getByRole('button').dispatchEvent('click');
  const topic = page.locator('[data-window-key="conversation:conv-release"]');
  for (const window of [main, topic]) {
    await expect(window).toBeVisible();
    const key = await window.getAttribute('data-window-key');
    await expect(window.getByRole('textbox', { name: /message/i })).toBeVisible({ timeout: 15_000 });
    await expect(window.getByTestId(`workspace-window-inspector-${key}`)).toBeVisible();
    await expect(window.getByTestId('conversation-mobile-inspector-control')).toHaveCount(0);
    // The chat starts right under the window's single header row.
    // Measured in one frame: a window launched beside another still moves into place.
    const [header, gap] = await window.evaluate((element, windowKey) => {
      const rect = (id: string) => element.querySelector(`[data-testid="${id}"]`)!.getBoundingClientRect();
      return [rect(`workspace-window-drag-${windowKey}`).height,
        rect('chat-surface').top - rect(`workspace-window-body-${windowKey}`).top];
    }, key);
    expect(header).toBeLessThanOrEqual(56);
    expect(Math.abs(gap)).toBeLessThanOrEqual(1);
  }
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/desktop-main-and-topic-1440.png` });
});

// Two chats launched from Recent conversations open as focused windows in the dashboard's own safe area: a pair
// side by side where the screen has room for both, an edge stack with the newer one on top where it has not.
for (const viewport of [{ width: 1440, height: 900 }, { width: 1920, height: 1080 }]) {
  test(`two chats launched from the dashboard at ${viewport.width} open as focused windows`, async ({ page }) => {
    test.skip(isPhoneViewport(page), 'a phone opens chats as modals');
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await page.setViewportSize(viewport);
    await seed(page, 'classic', 'dark', { windows: true });
    await page.goto('/');
    await expect(page.getByTestId('workspace-layer')).toBeAttached();
    const recent = page.getByRole('region', { name: 'Recent conversations' });
    const first = page.locator('[data-window-key="conversation:conv-release"]');
    const second = page.locator('[data-window-key="conversation:conv-sync"]');
    await recent.getByTestId('dashboard-conversation-row-conv-release').getByRole('button').click();
    await expect(first).toBeVisible();
    // The open window covers the list; the row's own click handler launches the second chat, as a click would.
    await recent.getByTestId('dashboard-conversation-row-conv-sync').getByRole('button').dispatchEvent('click');
    await expect(second).toBeVisible();
    // Both windows once neither moves any more: the dashboard can publish its safe area after the first launch,
    // and the windows then move into it together.
    const boxes = async () => Promise.all([first.boundingBox(), second.boundingBox()]);
    let previous = await boxes();
    for (let unchanged = 0; unchanged < 3;) {
      await page.waitForTimeout(100);
      const next = await boxes();
      unchanged = JSON.stringify(next) === JSON.stringify(previous) ? unchanged + 1 : 0;
      previous = next;
    }
    const [a, b] = previous as [NonNullable<typeof previous[0]>, NonNullable<typeof previous[1]>];
    const content = (await page.locator('[data-app-content]').boundingBox())!;
    // Both start at the same height, below the maximise zone at the top of the content area.
    expect(b.y).toBe(a.y);
    expect(a.y).toBeGreaterThanOrEqual(content.y + 28);
    expect(b.width).toBe(a.width);
    if (viewport.width === 1920) {
      // Side by side with a 12 px gap, the pair centred in the content area.
      expect(b.x - (a.x + a.width)).toBe(12);
      expect(Math.abs((a.x - content.x) - (content.x + content.width - (b.x + b.width)))).toBeLessThanOrEqual(1);
    } else {
      // The first one moves to the left edge, the second one opens at the right edge over it.
      expect(a.x).toBeLessThan(b.x);
      expect(b.x).toBeLessThan(a.x + a.width);
      expect(b.x + b.width).toBeGreaterThan(content.x + content.width - 40);
    }
    expect(errors).toEqual([]);
  });
}

test('the window switcher never covers the last content of the dashboard', async ({ page }) => {
  await seed(page, 'classic', 'dark', { windows: true });
  await page.setViewportSize({ width: page.viewportSize()!.width, height: 620 });
  await page.goto('/');
  const lastSections = [page.getByRole('region', { name: 'Starred documents' }), page.getByRole('region', { name: 'Recently opened' })];
  await expect(lastSections[1]).toBeVisible();
  const clearance = () => page.evaluate(() => document.documentElement.style.getPropertyValue('--workspace-dock-clearance'));
  const scrollToEnd = () => page.evaluate(() => { const node = document.querySelector('[data-app-content]')!; node.scrollTo({ top: node.scrollHeight }); });
  const lowestBottom = async () => Math.max(...await Promise.all(lastSections.map(async (section) => { const box = (await section.boundingBox())!; return box.y + box.height; })));

  if (isPhoneViewport(page)) {
    // A phone has modals, no switcher: nothing reserves space, and the end of the page is within reach.
    await expect(page.getByTestId('workspace-dock')).toHaveCount(0);
    await scrollToEnd();
    await page.waitForTimeout(200);
    expect(await lowestBottom()).toBeLessThanOrEqual(page.viewportSize()!.height);
    return;
  }
  await expect(page.getByTestId('workspace-layer')).toBeAttached();
  // The dock is always there on a dashboard, so its room is reserved from the start.
  const dock = page.getByTestId('workspace-dock');
  await expect(dock).toBeVisible();
  await expect.poll(clearance).toMatch(/^[1-9]\d*px$/);
  await agentButton(page, 'vela').click();
  await expect(page.locator('[data-window-key]').first()).toBeVisible();
  await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
  await expect.poll(clearance).toMatch(/^[1-9]\d*px$/);
  // The room is reserved once the dock has settled; from then on the end of the page clears it.
  await expect.poll(async () => {
    await scrollToEnd();
    await page.waitForTimeout(100);
    return (await dock.boundingBox())!.y - await lowestBottom();
  }, { message: `clearance ${await clearance()}` }).toBeGreaterThanOrEqual(0);
});

// What an idle dashboard costs: no blur over the page or moving layers, rings turn only where someone sees
// them, and live changes do not reload what they cannot change.
test('an idle dashboard blurs nothing, turns only rings in view and keeps live changes cheap', async ({ page }) => {
  test.skip(isPhoneViewport(page), 'windows and the switcher are desktop surfaces');
  await seed(page, 'classic', 'dark', { windows: true });
  let socket: WebSocketRoute | undefined;
  await page.routeWebSocket('**/api/ws', (ws) => {
    socket = ws;
    ws.send(JSON.stringify({ type: 'authenticated' }));
    ws.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') ws.send(JSON.stringify({ type: 'pong' })); });
  });
  // Vela starts working: the server says so from then on, and the burst below pushes it.
  let velaWorking = false;
  await page.route('**/api/v1/conversations/background-work**', (route) => {
    if (new URL(route.request().url()).searchParams.get('include_agent_direct') !== 'true') return route.fallback();
    return route.fulfill({ json: {
      background_work: { items: [], active_count: 0, truncated: false, generated_at: new Date().toISOString() },
      background_work_changed: true,
      agent_direct_chats: directChats.map((chat) => ({
        agent: agents.find((item) => item.agent_id === chat.agent_id),
        conversation: chat.conversation_id === 'conv-main-vela' ? { ...chat, has_active_turn: velaWorking } : chat,
      })),
    } });
  });
  const requests: string[] = [];
  page.on('request', (request) => requests.push(new URL(request.url()).pathname));
  await page.setViewportSize({ width: page.viewportSize()!.width, height: 620 });
  await page.goto('/');
  await expect(appButtons(page)).toHaveCount(3);
  const vela = agentButton(page, 'vela');
  await expect(vela).toHaveAttribute('aria-label', /^Vela\b/);
  await expect(vela).not.toHaveAttribute('aria-label', /working/);

  // A burst of live changes from running agents shows at once and reads the project filter's list once, not per change.
  await page.waitForTimeout(500);
  const before = requests.length;
  velaWorking = true;
  for (let index = 0; index < 6; index += 1) {
    socket!.send(JSON.stringify({
      type: 'sidebar_conversation_upsert', conversation_id: 'conv-main-vela', revision: String(index),
      conversation: { conversation_id: 'conv-main-vela', has_active_turn: true },
    }));
    await page.waitForTimeout(150);
  }
  await expect(vela).toHaveAttribute('aria-label', /^Vela, .*working/);
  await page.waitForTimeout(1000);
  expect(requests.slice(before).filter((path) => path === '/api/v1/projects').length, 'project list reads').toBe(1);

  // An open window: no blur over the page beneath it.
  await vela.click();
  await expect(page.locator('[data-window-key]')).toHaveCount(1);
  const blurred = () => page.evaluate(() => [...document.querySelectorAll('[data-testid="workspace-layer"] *')]
    .filter((node) => !['', 'none'].includes(getComputedStyle(node).backdropFilter ?? ''))
    .map((node) => node.getAttribute('data-testid') ?? node.className));
  await expect(page.getByTestId('workspace-veil')).toBeAttached();
  expect(await blurred()).toEqual([]);

  // Minimized into the switcher: nothing inside a hidden window keeps animating.
  await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
  await expect(page.getByTestId('workspace-dock')).toBeVisible();
  expect(await blurred()).toEqual([]);
  // Animations of elements inside the scope; the scope's own minimize/restore transition is not counted.
  const running = (selector: string) => page.evaluate((scope) => document.getAnimations().filter((animation) => {
    const target = (animation.effect as KeyframeEffect | null)?.target as Element | null;
    return animation.playState === 'running' && Boolean(target?.parentElement?.closest(scope));
  }).length, selector);
  await page.locator('[data-window-key][data-minimized="true"]').evaluate((window) => {
    const spinner = document.createElement('span');
    spinner.className = 'block h-4 w-4 animate-spin';
    spinner.dataset.testid = 'minimized-spinner';
    window.append(spinner);
  });
  await expect.poll(() => page.getByTestId('minimized-spinner').evaluate((node) => node.getAnimations().map((animation) => animation.playState)))
    .toEqual(['paused']);
  // Only hidden window contents: a minimized chat's ring in the switcher keeps turning.
  expect(await running('[data-window-key][data-minimized="true"]')).toBe(0);

  // The dock's rings turn while the page shows and stop while it is hidden.
  const dockRunning = () => page.evaluate(() => document.getAnimations().filter((animation) => {
    const target = (animation.effect as KeyframeEffect | null)?.target as Element | null;
    return animation.playState === 'running' && Boolean(target?.closest('[data-testid="workspace-dock"]'));
  }).length);
  await expect.poll(dockRunning).toBeGreaterThan(0);
  const setHidden = (hidden: boolean) => page.evaluate((value) => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (value ? 'hidden' : 'visible') });
    document.dispatchEvent(new Event('visibilitychange'));
  }, hidden);
  await setHidden(true);
  await expect.poll(dockRunning).toBe(0);
  await setHidden(false);
  await expect.poll(dockRunning).toBeGreaterThan(0);
});

test('every control on the dashboard has a name and a target of at least 24px', async ({ page }) => {
  await seed(page, 'classic', 'light');
  await page.goto('/');
  await expect(appButtons(page)).toHaveCount(3);
  if (isPhoneViewport(page)) await page.getByTestId('dashboard-work-strip').click();
  const report = await page.evaluate(() => {
    const visible = (node: Element) => { const box = node.getBoundingClientRect(); return box.width > 0 && box.height > 0 && getComputedStyle(node).visibility !== 'hidden'; };
    const name = (node: Element) => (node.getAttribute('aria-label') || node.getAttribute('title') || node.textContent || '').trim();
    const controls = [...document.querySelector('[data-testid="control-center"]')!.querySelectorAll('a[href], button, [role="button"], select, input')].filter(visible);
    return {
      unnamed: controls.filter((node) => !name(node)).map((node) => node.outerHTML.slice(0, 120)),
      small: controls.filter((node) => { const box = node.getBoundingClientRect(); return box.height < 24 || box.width < 24; })
        .map((node) => `${name(node).slice(0, 40)} ${Math.round(node.getBoundingClientRect().width)}x${Math.round(node.getBoundingClientRect().height)}`),
      headings: document.querySelectorAll('h1').length,
    };
  });
  expect(report).toEqual({ unnamed: [], small: [], headings: 1 });
});

// Captures of the states the feedback is about, for review: DASHBOARD_HOME_SHOTS=<dir> npx playwright test ... -g captures
for (const [family, theme] of [['classic', 'dark'], ['classic', 'light']] as const) {
  test(`captures of the multitasking states (${family} ${theme})`, async ({ page }, info) => {
    test.skip(!SHOTS, 'set DASHBOARD_HOME_SHOTS to write captures');
    const phone = isPhoneViewport(page);
    const shot = (name: string) => page.screenshot({ path: `${SHOTS}/${name}-${info.project.name}-${family}-${theme}.png` });
    const scrollToEnd = () => page.evaluate(() => { const node = document.querySelector('[data-app-content]')!; node.scrollTo({ top: node.scrollHeight }); });
    await seed(page, family, theme, { windows: true });
    await page.setViewportSize({ width: page.viewportSize()!.width, height: phone ? 844 : 760 });
    await page.goto('/');
    await expect(page.getByTestId('workspace-layer')).toBeAttached();
    await expect(appButtons(page)).toHaveCount(3);
    await page.waitForTimeout(500);
    await shot('1-agents-and-top');
    // Lists: scrolling in place from the start on a desktop layout (shown half-scrolled, so the fade shows on
    // both edges); Show more, then the same scrolling, on a phone.
    const recent = page.getByRole('region', { name: 'Recent conversations' });
    if (phone) await recent.getByTestId('dashboard-conversations-more').click();
    await expect(recent.getByTestId('dashboard-conversations-more-scroller')).toBeVisible();
    if (!phone) await recent.getByTestId('dashboard-conversations-more-scroller').evaluate((node) => node.scrollTo({ top: 80 }));
    await recent.scrollIntoViewIfNeeded();
    await page.waitForTimeout(400);
    await shot('2-recent-scrolling');
    const starred = page.getByRole('region', { name: 'Starred documents' });
    if (phone) await starred.getByTestId('dashboard-starred-more').click();
    await starred.scrollIntoViewIfNeeded();
    await page.waitForTimeout(400);
    await shot('3-starred-scrolling');
    if (phone) {
      await page.getByTestId('dashboard-work-strip').click();
      await page.getByTestId('dashboard-work-strip').scrollIntoViewIfNeeded();
      await page.waitForTimeout(300);
      await shot('4-phone-work-open');
      await page.getByTestId('dashboard-task-row-task:t-run-1').getByRole('button', { name: /Checkout review/ }).click();
      await page.waitForTimeout(800);
      await shot('5-phone-task-modal-from-row');
      await page.keyboard.press('Escape');
      await page.evaluate(() => {
        const link = document.createElement('a');
        link.href = '/chat/conv-task-chat';
        link.setAttribute('data-workspace-launch', '');
        document.body.append(link);
        link.click();
        link.remove();
      });
      await page.waitForTimeout(1200);
      await shot('6-phone-chat-modal');
      return;
    }
    // Windows over the dashboard, then minimized into the switcher.
    await agentButton(page, 'vela').click();
    await expect(page.locator('[data-window-key]')).toHaveCount(1);
    // The cockpit fixture has a real task and chat to show; links launch them like a notification would.
    for (const [href, count] of [['/tasks/task-stage39-cockpit', 2]] as const) {
      await page.evaluate((target) => {
        const link = document.createElement('a');
        link.href = target;
        link.setAttribute('data-workspace-launch', '');
        document.body.append(link);
        link.click();
        link.remove();
      }, href);
      await expect(page.locator('[data-window-key]')).toHaveCount(count);
    }
    await page.waitForTimeout(800);
    await shot('4-windows-open');
    await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
    await expect(page.getByTestId('workspace-dock')).toBeVisible();
    await scrollToEnd();
    await page.waitForTimeout(500);
    await shot('5-switcher-last-content-reachable');
    // The same page without the reserved room: the switcher hides the end of it.
    await page.addStyleTag({ content: '[data-testid="control-center"] { padding-bottom: 1rem !important; }' });
    await scrollToEnd();
    await page.waitForTimeout(300);
    await shot('6-switcher-without-the-fix');
  });
}

// Running workers show as the violet ring on a chat's avatar everywhere that chat is shown, at the same moment:
// the agents strip, Recent conversations and the window switcher, and it goes away with the workers.
test('running workers show their ring in the strip, the list and the window switcher, live', async ({ page }, info) => {
  test.skip(isPhoneViewport(page), 'the window switcher is a desktop surface');
  test.setTimeout(90_000);
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  const live = await seed(page, 'classic', 'dark', { windows: true });
  // Workers run on a topic chat and on Vela's direct chat; the test switches them off and on.
  const workers = () => ['conv-apps', 'conv-main-vela'].map((id) => chatWorker(`worker-${id}`, id, minutesAgo(30)));
  live.work.push(...workers());
  let socket: WebSocketRoute | undefined;
  await page.routeWebSocket('**/api/ws', (ws) => {
    socket = ws;
    ws.send(JSON.stringify({ type: 'authenticated' }));
    ws.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') ws.send(JSON.stringify({ type: 'pong' })); });
  });
  const setRunning = (on: boolean) => {
    live.work = live.work.filter((item) => !item.id.startsWith('conv:worker-'));
    if (on) live.work.push(...workers());
    live.revision += 1;
    socket!.send(JSON.stringify({ type: 'work_invalidated', reason: 'work_invalidated', revision: String(live.revision), work_scope_key: '*' }));
  };
  await page.route('**/api/v1/conversations/background-work*', (route) => route.fulfill({ json: {
    background_work: { items: [], active_count: 0, truncated: false, generated_at: new Date().toISOString() },
    background_work_changed: true,
    agent_direct_chats: directChats.map((chat) => ({ agent: agents.find((item) => item.agent_id === chat.agent_id), conversation: chat })),
  } }));
  // An agent window resolves the agent's direct chat when it opens; the switcher then tracks that chat.
  await page.route('**/api/v1/conversations/resolve', (route) => {
    const { agent_id: agentId } = route.request().postDataJSON() as { agent_id: string };
    return route.fulfill({ json: directChats.find((chat) => chat.agent_id === agentId) });
  });
  await page.goto('/');
  await expect(page.getByTestId('workspace-layer')).toBeAttached();

  // The violet ring: around a round avatar, or around a window's tile in the dock.
  const ring = (scope: Locator) => scope.locator('.activity-orbit--background, .dock-orbit--background');
  const strip = agentButton(page, 'vela');
  const row = page.getByTestId('dashboard-conversation-row-conv-apps');
  await expect(ring(strip)).toHaveCount(1);
  await expect(ring(row)).toHaveCount(1);

  // Vela's direct chat opens from the dock (an agent window), the topic chat as a conversation window; then both
  // are minimized. The agent's own tile stands for its main chat window.
  await strip.click();
  await expect(page.locator('[data-window-key]')).toHaveCount(1);
  await page.evaluate(() => {
    const link = document.createElement('a');
    link.href = '/chat/conv-apps';
    link.setAttribute('data-workspace-launch', '');
    document.body.append(link);
    link.click();
    link.remove();
  });
  await expect(page.locator('[data-window-key]')).toHaveCount(2);
  await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
  const dock = page.getByTestId('workspace-dock');
  const apps = dock.getByTestId('workspace-dock-item-conversation:conv-apps');
  const vela = dock.getByTestId('workspace-dock-agent-agent-vela');
  await expect(dock.getByTestId('workspace-dock-item-agent:agent-vela')).toHaveCount(0);
  await expect(apps.locator('[data-dock-shape="bubble"]')).toHaveCount(1);
  await expect(apps).toBeVisible();
  await expect(ring(apps)).toHaveCount(1);
  await expect(ring(vela)).toHaveCount(1);
  if (SHOTS) {
    await page.waitForTimeout(1_000);
    await page.screenshot({ path: `${SHOTS}/8-switcher-workers-running-${info.project.name}.png` });
    await dock.screenshot({ path: `${SHOTS}/8b-switcher-closeup-${info.project.name}.png`, scale: 'device' });
  }

  // The workers finish: every ring goes, without a reload. The work store reads again on its invalidation frame.
  setRunning(false);
  await expect.poll(async () => { return [await ring(strip).count(), await ring(row).count(), await ring(apps).count(), await ring(vela).count()]; },
    { timeout: 30_000 }).toEqual([0, 0, 0, 0]);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/9-switcher-workers-finished-${info.project.name}.png` });

  // And back on again.
  setRunning(true);
  await expect.poll(async () => { return [await ring(strip).count(), await ring(row).count(), await ring(apps).count(), await ring(vela).count()]; },
    { timeout: 30_000 }).toEqual([1, 1, 1, 1]);
  expect(errors).toEqual([]);
});

// A new account: one agent and nothing else. The home keeps its shape and hides what has nothing to say.
test('captures of the empty home', async ({ page }, info) => {
  test.skip(!SHOTS, 'set DASHBOARD_HOME_SHOTS to write captures');
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await seed(page, 'classic', 'light', { windows: true });
  await page.addInitScript(() => window.localStorage.removeItem('cognis.dashboard.recent.v1:owner@cognis.test'));
  const empty = { items: [], has_more: false, next_cursor: null, cursor: null };
  await page.route('**/api/v1/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    const json = (body: unknown) => route.fulfill({ json: body });
    if (path === '/api/v1/agents') return json({ ...empty, items: [agents[0]] });
    if (path === '/api/v1/conversations') return json(empty);
    if (path === '/api/v1/conversations/waiting') return json({ conversations: empty, active_conversation_ids: [] });
    if (path === '/api/v1/conversations/background-work') return json({ background_work: { items: [], active_count: 0, truncated: false, generated_at: new Date().toISOString() }, background_work_changed: true, agent_direct_chats: [] });
    if (path === '/api/v1/tasks/board') return json({ columns: { running: column([]), paused: column([]), done: column([]) } });
    if (path === '/api/v1/library/items') return json({ items: [], next_cursor: null });
    if (path === '/api/v1/package-configurations' || path === '/api/v1/schedules' || path === '/api/v1/provider-monitor') return json([]);
    if (path === '/api/v1/dashboard/issues') return json({ generated_at: minutesAgo(0), summary: { total: 0, critical: 0, warning: 0, info: 0, truncated: false }, issues: [] });
    return route.fallback();
  });
  await page.goto('/');
  await expect(page.getByTestId('workspace-layer')).toBeAttached();
  await expect(agentButton(page, 'atlas')).toBeVisible();
  await page.waitForTimeout(600);
  await page.screenshot({ path: `${SHOTS}/7-empty-${info.project.name}.png` });
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
  expect(errors).toEqual([]);
});

test('a desktop has its agents and apps in the dock; a phone keeps the strips', async ({ page }) => {
  await seed(page, 'classic', 'dark', { windows: true });
  await page.goto('/');
  await expect(page.getByTestId('workspace-layer')).toBeAttached();
  if (isPhoneViewport(page)) {
    await expect(page.getByRole('navigation', { name: 'Agents' })).toBeVisible();
    await expect(page.getByTestId('dashboard-app-strip')).toBeVisible();
    await expect(page.getByTestId('workspace-dock')).toHaveCount(0);
    return;
  }
  await expect(page.getByTestId('workspace-dock')).toBeVisible();
  await expect(page.getByRole('navigation', { name: 'Agents' })).toHaveCount(0);
  await expect(page.getByTestId('dashboard-app-strip')).toHaveCount(0);
  await expect(page.getByTestId('workspace-dock-launcher').locator('[data-dock-kind]')).toHaveCount(7);
  // Left group: the four agents (every one is busy or waits for the person, so all count as active now), the
  // apps with a badge before My Day, never opened here; then Show dashboard and the new chat plus last.
  const keys = await page.getByTestId('workspace-dock').locator('[data-dock-key]')
    .evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-dock-key')));
  expect(keys.slice(0, 4).sort()).toEqual(['agent:agent-atlas', 'agent:agent-forge', 'agent:agent-iris', 'agent:agent-vela']);
  expect(keys.slice(4)).toEqual(['app:pcfg_journal', 'app:pcfg_car', 'app:pcfg_myday', 'dashboard', 'new']);
  // The two columns still start side by side under the header.
  const top = async (name: string) => (await page.getByRole('region', { name }).boundingBox())!.y;
  expect(Math.abs(await top('Needs you') - await top('Recent conversations'))).toBeLessThan(2);
});

test.describe('the desktop dock', () => {
  test.beforeEach(async ({ page }) => {
    test.skip(isPhoneViewport(page), 'the dock is a desktop and tablet surface');
  });

  /** A dashboard whose display preferences remember what the dock keeps, like the server does. */
  async function seedWithPins(page: Page, pins: string[] = [], theme: 'dark' | 'light' = 'dark') {
    await seed(page, 'classic', theme, { windows: true });
    const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
    preferences.display.theme = theme;
    preferences.display.dock_pins = [...pins];
    const saved: string[][] = [];
    await page.route('**/api/v1/user-preferences', (route) => route.fulfill({ json: preferences }));
    await page.route('**/api/v1/user-preferences/dock-pins', async (route) => {
      const { action, item, position } = route.request().postDataJSON() as { action: 'pin' | 'unpin'; item: string; position?: number };
      const rest = preferences.display.dock_pins.filter((pin: string) => pin !== item);
      const at = position ?? rest.length;
      preferences.display.dock_pins = action === 'pin' ? [...rest.slice(0, at), item, ...rest.slice(at)] : rest;
      saved.push(preferences.display.dock_pins);
      return route.fulfill({ json: preferences });
    });
    return saved;
  }

  const leftKeys = (page: Page) => page.getByTestId('workspace-dock-launcher').locator('[data-dock-left-key]')
    .evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-dock-left-key')));
  /** Waits until the dock has taken in Vela's workers, which arrive after the first order is shown, at its next
   *  re-sort (10 s on), and returns the agents in their order. The dock holds its order while it is hovered or
   *  focused, so the pointer and focus leave it first. The other agents all count as active now, so their order
   *  among themselves is not part of the contract. */
  async function settled(page: Page): Promise<string[]> {
    await page.mouse.move(10, 10);
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    await expect.poll(async () => (await leftKeys(page))[0], { timeout: 15_000 }).toBe('agent:agent-vela');
    const keys = (await leftKeys(page)) as string[];
    expect(keys.slice(4)).toEqual(['app:pcfg_journal', 'app:pcfg_car', 'app:pcfg_myday']);
    return keys.slice(0, 4);
  }

  test('every kind of tile has its own shape', async ({ page }) => {
    await seed(page, 'classic', 'dark', { windows: true });
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock')).toBeVisible();
    for (const [href, key] of [['/chat/conv-sync', 'conversation:conv-sync'], ['/tasks/task-stage39-cockpit', 'task:task-stage39-cockpit'],
      [`/d/${reportDocId}`, `deliverable:${reportDocId}`], ['/schedules/s1', 'schedule:s1']]) {
      await launch(page, href);
      await expect(page.locator(`[data-window-key="${key}"]`)).toBeVisible();
      await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
    }
    const dock = page.getByTestId('workspace-dock');
    const shape = (testId: string) => dock.getByTestId(testId).locator('[data-dock-shape]').first().getAttribute('data-dock-shape');
    expect(await shape('workspace-dock-restore-conversation:conv-sync')).toBe('bubble');
    expect(await shape('workspace-dock-restore-task:task-stage39-cockpit')).toBe('task');
    expect(await shape(`workspace-dock-restore-deliverable:${reportDocId}`)).toBe('page');
    expect(await shape('workspace-dock-restore-schedule:s1')).toBe('schedule');
    expect(await shape('workspace-dock-app-pcfg_car')).toBe('app');
    await expect(dock.getByTestId('workspace-dock-agent-agent-vela').getByTestId('activity-avatar')).toBeVisible();
    // A topic chat is tinted with its agent's colour and wears the agent's badge.
    const bubble = dock.getByTestId('workspace-dock-restore-conversation:conv-sync').locator('[data-dock-shape="bubble"]');
    await expect(bubble).toHaveText(/SP/);
    expect(await bubble.evaluate((node) => getComputedStyle(node).borderBottomLeftRadius)).toBe('4px');
    // Four distinct outlines: the bubble, the card, the narrower page and the round avatar.
    const box = async (testId: string) => (await dock.getByTestId(testId).locator('[data-dock-shape], [data-testid="activity-avatar"]').first().boundingBox())!;
    expect((await box(`workspace-dock-restore-deliverable:${reportDocId}`)).width).toBeLessThan((await box('workspace-dock-restore-schedule:s1')).width);
  });

  test('an app tile shows its open window, minimises it when focused and restores it', async ({ page }) => {
    await seed(page, 'classic', 'dark', { windows: true });
    // The window shows the app's newest revision, not the entry document the app lists.
    const revision = docId('car-service-revision-2');
    await page.route(`**/api/v1/deliverables/${entryId('pcfg_car')}/revisions`, (route) => route.fulfill({
      json: { revisions: [{ deliverable_id: entryId('pcfg_car'), revision: 1 }, { deliverable_id: revision, revision: 2 }] },
    }));
    await page.route(`**/api/v1/library/items/deliverable/${revision}`, (route) => route.fulfill({
      json: { ...favourites[0], id: revision, lineage_id: entryId('pcfg_car'), revision: 2, title: 'Car service', app_configuration_id: 'pcfg_car' },
    }));
    await page.goto('/');
    const tile = page.getByTestId('workspace-dock-app-pcfg_car');
    const win = page.locator(`[data-window-key="deliverable:${revision}"]`);
    await expect(tile).toBeVisible();
    await expect(tile.locator('.dock-ind')).toHaveCount(0);

    await tile.click();
    await expect(win).toBeVisible();
    await expect(tile.getByTestId('dock-focus-indicator')).toBeVisible();

    await tile.click();
    await expect(win).toHaveAttribute('data-minimized', 'true');
    await expect(tile.getByTestId('dock-open-indicator')).toBeVisible();

    await tile.click();
    await expect(win).toHaveAttribute('data-minimized', 'false');
    await expect(tile.getByTestId('dock-focus-indicator')).toBeVisible();
  });

  test('the tooltip shows at once, slides between tiles and comes back at once', async ({ page }) => {
    await seed(page, 'classic', 'dark', { windows: true });
    await page.goto('/');
    const dock = page.getByTestId('workspace-dock');
    await expect(dock).toBeVisible();
    await launch(page, '/chat/conv-sync');
    await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
    const agents = await settled(page);
    const name = (key: string) => key.replace('agent:agent-', '').replace(/^./, (c) => c.toUpperCase());
    const label = page.getByTestId('workspace-dock-label');

    // No short label first and no native tooltip: the one tooltip is there at once.
    await page.getByTestId('workspace-dock-agent-agent-vela').hover();
    await expect(label).toHaveText('Vela', { timeout: 100 });
    expect(await dock.locator('[title]').count()).toBe(0);
    // One label: moving to the next tile renames and moves it without another pause.
    const before = (await label.boundingBox())!.x;
    await page.locator(`[data-dock-key="${agents[1]}"]`).hover();
    await expect(label).toHaveText(name(agents[1]), { timeout: 100 });
    await expect(label).toHaveCount(1);
    await expect.poll(async () => (await label.boundingBox())!.x).toBeGreaterThan(before);
    // Leaving hides it shortly after; coming back within a second shows it at once.
    await page.mouse.move(10, 10);
    await expect(label).toHaveCount(0, { timeout: 400 });
    await page.locator(`[data-dock-key="${agents[2]}"]`).hover();
    await expect(label).toHaveText(name(agents[2]), { timeout: 100 });
    // A window tile shows its rich preview at once, instead of a label.
    await page.getByTestId('workspace-dock-restore-conversation:conv-sync').hover();
    const preview = page.getByTestId('workspace-dock-preview');
    await expect(preview).toBeVisible({ timeout: 100 });
    await expect(label).toHaveCount(0);
    await expect(preview).toContainText('Topic chat');
    await expect(preview).toContainText('Vela');
  });

  test('the keyboard reaches, moves through and opens the dock', async ({ page }) => {
    await seed(page, 'classic', 'dark', { windows: true });
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock')).toBeVisible();
    const agents = await settled(page);
    await page.keyboard.press('Control+Backquote');
    await expect(page.getByTestId('workspace-dock-agent-agent-vela')).toBeFocused();
    await page.keyboard.press('ArrowRight');
    await expect(page.locator(`[data-dock-key="${agents[1]}"]`)).toBeFocused();
    await expect(page.getByTestId('workspace-dock-label')).toHaveText(new RegExp(agents[1].replace('agent:agent-', ''), 'i'));
    await page.keyboard.press('End');
    await expect(page.getByTestId('workspace-dock-new-chat')).toBeFocused();
    await page.keyboard.press('Home');
    await page.keyboard.press('Shift+F10');
    const menu = page.getByTestId('workspace-dock-menu');
    await expect(menu.getByRole('menuitem')).toHaveText(['Open main chat', 'New topic chat', 'Show running work', 'Keep in Dock']);
    // Vela's workers run, so its running work is one step away.
    await expect(menu.getByRole('menuitem', { name: 'Show running work' })).toBeEnabled();
    await page.keyboard.press('Escape');
    await expect(menu).toHaveCount(0);
    await page.keyboard.press('Enter');
    await expect(page.locator('[data-window-key="agent:agent-vela"]')).toBeVisible();
  });

  test('window menus and the +N stack', async ({ page }) => {
    await seed(page, 'classic', 'dark', { windows: true });
    await page.setViewportSize({ width: 900, height: 760 });
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock')).toBeVisible();
    for (const id of ['conv-sync', 'conv-tiles', 'conv-tax', 'conv-trip', 'conv-router', 'conv-recipes', 'conv-garden', 'conv-release']) {
      await launch(page, `/chat/${id}`);
      await expect(page.locator(`[data-window-key="conversation:${id}"]`)).toBeVisible();
      await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
    }
    // The windows that do not fit go into one stack, which carries the most urgent state: the release chat waits.
    const stack = page.getByTestId('workspace-dock-stack');
    await expect(stack).toBeVisible();
    const hidden = Number((await stack.textContent())!.replace(/\D/g, ''));
    expect(hidden).toBeGreaterThan(0);
    await expect(stack).toHaveAttribute('data-urgent', 'attention');
    await stack.click();
    const menu = page.getByTestId('workspace-dock-menu');
    await expect(menu.getByRole('menuitem')).toHaveCount(hidden);
    // A stack row's right-click gives its window's own menu.
    await menu.getByRole('menuitem', { name: /Release 0.26/ }).click({ button: 'right' });
    await expect(menu.getByRole('menuitem')).toHaveText(['Show', 'Open full page', 'Close']);
    await expect(menu.getByRole('menuitemcheckbox')).toHaveText('Keep in Dock');
    await page.keyboard.press('Escape');
    await stack.click();
    await menu.getByRole('menuitem', { name: /Release 0.26/ }).click();
    await expect(page.locator('[data-window-key="conversation:conv-release"]')).toBeVisible();
    await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });

    // A window's menu: Show, Open full page, Keep in Dock, Close.
    await page.getByTestId('workspace-dock-restore-conversation:conv-sync').click({ button: 'right' });
    await expect(menu.locator('[data-dock-menu]')).toHaveText(['Show', 'Open full page', 'Keep in Dock', 'Close']);
    await menu.getByRole('menuitem', { name: 'Close' }).click();
    await expect(page.getByTestId('workspace-dock-item-conversation:conv-sync')).toHaveCount(0);
  });

  test('menus keep and remove dock items', async ({ page }) => {
    const saved = await seedWithPins(page);
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock')).toBeVisible();
    const agents = await settled(page);
    // Pin My Day, the least recent app: it leads the apps and shows as kept.
    await page.getByTestId('workspace-dock-app-pcfg_myday').click({ button: 'right' });
    await page.getByTestId('workspace-dock-menu').getByRole('menuitem', { name: 'Keep in Dock' }).click();
    await expect.poll(() => saved.at(-1)).toEqual(['app:pcfg_myday']);
    await expect.poll(() => leftKeys(page)).toEqual([...agents, 'app:pcfg_myday', 'app:pcfg_journal', 'app:pcfg_car']);
    // An agent's menu keeps and removes it the same way.
    await page.mouse.move(10, 10);
    await page.getByTestId('workspace-dock-agent-agent-forge').click({ button: 'right' });
    await page.getByTestId('workspace-dock-menu').getByRole('menuitem', { name: 'Keep in Dock' }).click();
    await expect.poll(() => saved.at(-1)).toEqual(['app:pcfg_myday', 'agent:agent-forge']);
    await page.mouse.move(10, 10);
    await expect.poll(() => leftKeys(page)).toEqual([
      'agent:agent-forge', ...agents.filter((key) => key !== 'agent:agent-forge'),
      'app:pcfg_myday', 'app:pcfg_journal', 'app:pcfg_car',
    ]);
    await page.getByTestId('workspace-dock-agent-agent-forge').click({ button: 'right' });
    await page.getByTestId('workspace-dock-menu').getByRole('menuitem', { name: 'Remove from Dock' }).click();
    await expect.poll(() => saved.at(-1)).toEqual(['app:pcfg_myday']);
  });

  test('many kept agents scroll inside the left group and leave Show dashboard in place', async ({ page }) => {
    await page.setViewportSize({ width: 820, height: 1000 });
    await seed(page, 'classic', 'dark', { windows: true });
    const many = Array.from({ length: 16 }, (_, index) => ({
      ...agents[index % agents.length], agent_id: `agent-extra-${index}`, name: `Extra ${index}`, display_name: `Extra ${index}`,
    }));
    await page.route((url) => url.pathname === '/api/v1/agents', (route) => route.fulfill({ json: { items: [...agents, ...many], has_more: false, next_cursor: null } }));
    await page.route('**/api/v1/user-preferences', (route) => {
      const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
      preferences.display.theme = 'dark';
      preferences.display.dashboard_workspace_windows = true;
      preferences.display.dock_pins = many.map((agent) => `agent:${agent.agent_id}`);
      return route.fulfill({ json: preferences });
    });
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock-agent-agent-extra-15')).toBeAttached();
    const left = page.getByTestId('workspace-dock-left');
    expect(await left.evaluate((node) => node.scrollWidth > node.clientWidth)).toBe(true);
    const viewport = page.viewportSize()!;
    const leftBox = (await left.boundingBox())!;
    for (const id of ['workspace-dock-dashboard']) {
      const box = (await page.getByTestId(id).boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(leftBox.x + leftBox.width - 1);
      expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
    }
    // The keyboard reaches the last kept agent; the scroller brings it into view.
    await page.keyboard.press('Control+Backquote');
    await page.keyboard.press('Home');
    for (let step = 0; step < 15; step++) await page.keyboard.press('ArrowRight');
    await expect(page.locator(':focus')).toHaveAttribute('data-dock-key', 'agent:agent-extra-15');
    await expect(page.locator(':focus')).toBeInViewport({ ratio: 1 });
  });

  test('Escape closes a dock menu first and leaves the window open', async ({ page }) => {
    await seed(page, 'classic', 'dark', { windows: true });
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock')).toBeVisible();
    await launch(page, `/d/${reportDocId}`);
    const window = page.locator(`[data-window-key="deliverable:${reportDocId}"]`);
    await expect(window).toBeVisible();
    await page.getByTestId('workspace-dock-agent-agent-vela').click({ button: 'right' });
    await expect(page.getByTestId('workspace-dock-menu')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.getByTestId('workspace-dock-menu')).toHaveCount(0);
    await expect(window).toBeVisible();
  });

  // Captures for review against the design mockups: DASHBOARD_HOME_SHOTS=<dir> npx playwright test ... -g 'dock captures'
  for (const theme of ['dark', 'light'] as const) {
    test(`dock captures (${theme})`, async ({ page }, info) => {
      test.skip(!SHOTS, 'set DASHBOARD_HOME_SHOTS to write captures');
      await seed(page, 'classic', theme, { windows: true });
      await page.routeWebSocket('**/api/ws', (ws) => {
        ws.send(JSON.stringify({ type: 'authenticated' }));
        ws.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') ws.send(JSON.stringify({ type: 'pong' })); });
      });
      const shot = (name: string) => page.screenshot({ path: `${SHOTS}/dock-${name}-${info.project.name}-${theme}.png` });
      await page.goto('/');
      await expect(page.getByTestId('workspace-dock')).toBeVisible();
      // Every kind of window, minimized into the dock: two topic chats (one with its generated icon), a task,
      // a document and a schedule.
      for (const [href, key] of [['/chat/conv-trip', 'conversation:conv-trip'], ['/chat/conv-sync', 'conversation:conv-sync'],
        ['/tasks/task-stage39-cockpit', 'task:task-stage39-cockpit'], [`/d/${reportDocId}`, `deliverable:${reportDocId}`], ['/schedules/s1', 'schedule:s1']]) {
        await launch(page, href);
        await expect(page.locator(`[data-window-key="${key}"]`)).toBeVisible();
        await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
      }
      await settled(page);
      const dock = page.getByTestId('workspace-dock');
      await expect(dock.getByTestId('workspace-dock-restore-conversation:conv-trip').getByTestId('topic-icon')).toHaveAttribute('data-icon', 'plane');
      await shot('dashboard');
      await dock.getByTestId('workspace-dock-restore-task:task-stage39-cockpit').hover();
      await expect(page.getByTestId('workspace-dock-preview')).toBeVisible();
      await shot('preview');
      await page.mouse.move(10, 10);
      await dock.getByTestId('workspace-dock-agent-agent-vela').click({ button: 'right' });
      await expect(page.getByTestId('workspace-dock-menu')).toBeVisible();
      await shot('agent-menu');
      await page.keyboard.press('Escape');
    });

    test(`dock captures with projects and an expanded stack (${theme})`, async ({ page }, info) => {
      test.skip(!SHOTS, 'set DASHBOARD_HOME_SHOTS to write captures');
      await seedWithProjects(page);
      await page.routeWebSocket('**/api/ws', (ws) => {
        ws.send(JSON.stringify({ type: 'authenticated' }));
        ws.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') ws.send(JSON.stringify({ type: 'pong' })); });
      });
      await page.goto('/');
      const dock = page.getByTestId('workspace-dock');
      await expect(dock).toBeVisible();
      await launch(page, '/chat/conv-trip');
      await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
      await page.mouse.move(10, 10);
      await dock.getByTestId('workspace-dock-more-project').click();
      await expect(page.getByTestId('workspace-dock-more-panel')).toBeVisible();
      await page.screenshot({ path: `${SHOTS}/dock-projects-stack-${info.project.name}-${theme}.png` });
    });
  }

  /** The dock with eight agents and five projects, more than its caps show, so agents and projects have stacks. */
  async function seedWithProjects(page: Page) {
    const saved = await seedWithPins(page);
    const extra = Array.from({ length: 4 }, (_, index) => ({
      ...agents[index % agents.length], agent_id: `agent-extra-${index}`, name: `Extra ${index}`, display_name: `Extra ${index}`,
    }));
    await page.route((url) => url.pathname === '/api/v1/agents', (route) => route.fulfill({ json: { items: [...agents, ...extra], has_more: false, next_cursor: null } }));
    // Newest activity first, as the server lists them.
    const projects = [['apollo', 'Apollo', '#38bdf8', 'rocket'], ['borealis', 'Borealis', '#34d399', 'leaf'], ['cinder', 'Cinder', '#f97316', 'flame'],
      ['dune', 'Dune', '#eab308', 'sun'], ['ember', 'Ember', '#f43f5e', 'heart']].map(([id, name, color, icon]) => ({
      project_id: `proj-${id}`, owner_email: 'owner@cognis.test', name, description: null, status: 'active', color, metadata: { icon },
      avatar_url: null, sources: [], workflow_ids: [], grants: [], active_schedule_count: 0,
    }));
    await page.route((url) => url.pathname === '/api/v1/projects', (route) => route.fulfill({ json: projects }));
    return saved;
  }

  test('projects follow the apps, a click opens that project, and a stack opens upward with pin buttons', async ({ page }) => {
    const saved = await seedWithProjects(page);
    await page.goto('/');
    const dock = page.getByTestId('workspace-dock');
    await expect(dock).toBeVisible();
    await expect(dock.getByTestId('workspace-dock-more-project')).toBeVisible();
    const kinds = await dock.locator('[data-dock-left-key]').evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-dock-kind')));
    expect(kinds.join(',')).toMatch(/^(agent,)+(app,)+(project,)+project$/);
    // Separated: agents | apps | projects.
    await expect(dock.getByTestId('workspace-dock-left').locator('.dock-sep')).toHaveCount(2);
    await expect(dock.getByTestId('workspace-dock-project-proj-apollo')).toHaveAccessibleName('Apollo');

    // The stack of agents shows the count, and its list opens above the dock.
    const stack = dock.getByTestId('workspace-dock-more-agent');
    await expect(stack).toHaveAccessibleName('4 more agents');
    const stackTop = (await stack.boundingBox())!.y;
    await stack.click();
    const panel = page.getByTestId('workspace-dock-more-panel');
    const rows = panel.locator('[data-testid^="workspace-dock-more-row-"]');
    await expect(rows).toHaveCount(4);
    const box = (await panel.boundingBox())!;
    expect(box.y + box.height).toBeLessThanOrEqual(stackTop + 2);
    await panel.locator('[data-testid^="workspace-dock-more-pin-"]').first().click();
    await expect.poll(() => saved.at(-1)?.length).toBe(1);
    // The row stays in the list, kept, with its Remove button.
    await expect(rows).toHaveCount(4);
    await expect(rows.first()).toHaveAttribute('data-pinned', 'true');
    await page.keyboard.press('Escape');
    await expect(panel).toHaveCount(0);

    await page.mouse.move(10, 10);
    await dock.getByTestId('workspace-dock-project-proj-apollo').click();
    await expect(page).toHaveURL(/\/projects\/proj-apollo$/);
  });

  test('a chat kept from its Recent row swipe becomes a dock tile after the projects, and a click opens it', async ({ page }) => {
    const saved = await seedWithPins(page);
    await page.goto('/');
    const dock = page.getByTestId('workspace-dock');
    await expect(dock).toBeVisible();
    const row = page.getByRole('region', { name: 'Recent conversations' }).getByTestId('dashboard-conversation-row-conv-trip');
    await expect(row).toBeVisible();
    const face = row.getByTestId('swipe-row').first().locator('.face').first();
    const box = (await face.boundingBox())!;
    await face.evaluate((node, { x, y }) => {
      const fire = (type: string, clientX: number) => node.dispatchEvent(new PointerEvent(type, {
        pointerId: 7, pointerType: 'touch', clientX, clientY: y, bubbles: true, cancelable: true,
      }));
      fire('pointerdown', x); fire('pointermove', x - 75); fire('pointermove', x - 150); fire('pointerup', x - 150);
    }, { x: box.x + box.width / 2, y: box.y + box.height / 2 });
    const sheet = page.getByTestId('row-menu');
    if (await sheet.isVisible().catch(() => false)) await sheet.getByRole('button', { name: 'Keep in Dock' }).click();
    // The chat itself is kept, not its agent.
    await expect.poll(() => saved.at(-1)).toEqual(['conversation:conv-trip']);
    const tile = dock.getByTestId('workspace-dock-chat-conv-trip');
    await expect(tile).toBeVisible();
    await expect(tile).toHaveAttribute('data-dock-kind', 'chat');
    await expect(tile.locator('[data-dock-shape="bubble"]')).toBeVisible();
    await expect(dock.getByTestId('workspace-dock-chats')).toHaveAccessibleName('Pinned chats');
    // Last on the left, after the apps.
    await expect.poll(async () => (await leftKeys(page)).at(-1)).toBe('conversation:conv-trip');
    await expect(row.getByText('Pinned')).toBeVisible();

    await page.mouse.move(10, 10);
    await tile.click();
    await expect(page.locator('[data-window-key="conversation:conv-trip"]')).toBeVisible();
    // The open window is shown on the kept tile, not as a second tile.
    await expect(dock.getByTestId('workspace-dock-restore-conversation:conv-trip')).toHaveCount(0);
    await expect(tile.getByTestId('dock-focus-indicator')).toBeVisible();
  });

  test('the chat header menu keeps the chat in the dock and takes it out', async ({ page }) => {
    const saved = await seedWithPins(page);
    // A wide chat page has the button in its header.
    await page.goto('/chat/conv-sync');
    await page.getByRole('button', { name: 'Keep in Dock' }).click();
    await expect.poll(() => saved.at(-1)).toEqual(['conversation:conv-sync']);
    await expect(page.getByRole('button', { name: 'Remove from Dock' })).toBeVisible();
    // A narrow one has it in the header menu.
    await page.setViewportSize({ width: 390, height: 844 });
    const menuButton = page.getByRole('button', { name: 'More conversation options' });
    const menu = page.getByRole('menu', { name: 'Conversation options' });
    await menuButton.click();
    await menu.getByRole('menuitem', { name: 'Remove from Dock' }).click();
    await expect.poll(() => saved.at(-1)).toEqual([]);
    await menuButton.click();
    await menu.getByRole('menuitem', { name: 'Keep in Dock' }).click();
    await expect.poll(() => saved.at(-1)).toEqual(['conversation:conv-sync']);
    // Back on the dashboard the chat is a dock tile.
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock-chat-conv-sync')).toBeVisible();
  });

  test('pinned chats reorder by drag', async ({ page }) => {
    const saved = await seedWithPins(page, ['conversation:conv-sync', 'conversation:conv-trip', 'conversation:conv-tax']);
    await page.goto('/');
    const dock = page.getByTestId('workspace-dock');
    const chats = () => dock.getByTestId('workspace-dock-chats').locator('[data-dock-key]')
      .evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-dock-key')));
    await expect.poll(chats).toEqual(['conversation:conv-sync', 'conversation:conv-trip', 'conversation:conv-tax']);
    await dock.getByTestId('workspace-dock-chat-conv-tax').dragTo(dock.getByTestId('workspace-dock-chat-conv-sync'), { targetPosition: { x: 4, y: 20 } });
    await expect.poll(() => saved.at(-1)).toEqual(['conversation:conv-tax', 'conversation:conv-sync', 'conversation:conv-trip']);
    await page.mouse.move(10, 10);
    await expect.poll(chats).toEqual(['conversation:conv-tax', 'conversation:conv-sync', 'conversation:conv-trip']);
  });

  test('dock capture with pinned chats (dark)', async ({ page }, info) => {
    test.skip(!SHOTS || info.project.name !== 'chromium-1440', 'set DASHBOARD_HOME_SHOTS to write captures');
    await seedWithPins(page, ['agent:agent-vela', 'conversation:conv-trip', 'conversation:conv-sync']);
    await page.routeWebSocket('**/api/ws', (ws) => {
      ws.send(JSON.stringify({ type: 'authenticated' }));
      ws.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') ws.send(JSON.stringify({ type: 'pong' })); });
    });
    await page.goto('/');
    const dock = page.getByTestId('workspace-dock');
    await expect(dock.getByTestId('workspace-dock-chat-conv-trip')).toBeVisible();
    await expect(dock.getByTestId('workspace-dock-chat-conv-sync')).toBeVisible();
    await page.mouse.move(10, 10);
    await page.screenshot({ path: `${SHOTS}/dock-pinned-chat-1440-dark.png` });
    await dock.getByTestId('workspace-dock-chat-conv-trip').hover();
    await page.screenshot({ path: `${SHOTS}/dock-pinned-chat-hover-1440-dark.png` });
  });

  test('dragging reorders the kept items, and an unkept item dropped among them is kept', async ({ page }) => {
    const saved = await seedWithPins(page);
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock')).toBeVisible();
    const agents = await settled(page);
    const tile = (key: string) => page.locator(`[data-dock-key="${key}"]`);

    await tile(agents[2]).dragTo(tile(agents[0]), { targetPosition: { x: 4, y: 20 } });
    await expect.poll(() => saved.at(-1)).toEqual([agents[2]]);
    await expect.poll(async () => (await leftKeys(page)).slice(0, 3)).toEqual([agents[2], agents[0], agents[1]]);

    await tile(agents[3]).dragTo(tile(agents[2]), { targetPosition: { x: 4, y: 20 } });
    await expect.poll(() => saved.at(-1)).toEqual([agents[3], agents[2]]);
    await expect.poll(async () => (await leftKeys(page)).slice(0, 2)).toEqual([agents[3], agents[2]]);
  });
});

// A phone has no windows: those kept from a larger screen are counted by a pill above the bottom nav, which lists
// them with their live state. The phone keeps its agents and apps strips.
for (const theme of ['dark', 'light'] as const) {
  test(`a phone lists the open windows from its switcher pill (${theme})`, async ({ page }, info) => {
    test.skip(info.project.name !== 'chromium-390', 'the test sets its own sizes; one run is enough');
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await page.setViewportSize({ width: 1440, height: 900 });
    await seed(page, 'classic', theme, { windows: true });
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock')).toBeVisible();
    // The release chat and the paused task wait for the person; the other two do not.
    for (const [href, key] of [['/chat/conv-release', 'conversation:conv-release'], ['/chat/conv-sync', 'conversation:conv-sync'],
      ['/chat/conv-trip', 'conversation:conv-trip'], ['/tasks/task-stage39-cockpit', 'task:task-stage39-cockpit']]) {
      await launch(page, href);
      await expect(page.locator(`[data-window-key="${key}"]`)).toBeVisible();
      await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
    }

    await page.setViewportSize({ width: 390, height: 844 });
    const pill = page.getByTestId('workspace-switcher-pill');
    await expect(pill).toBeVisible();
    // The release chat waits at a gate; the paused task asks a question.
    await expect(pill).toHaveAccessibleName(/^4 open · [12] waits? for you$/);
    await expect(pill.locator('.switcher-pill-text')).toHaveText(/^4 open · [12] waits? for you$/);
    await expect(page.getByTestId('workspace-dock')).toHaveCount(0);
    await expect(page.getByRole('navigation', { name: 'Agents' })).toBeVisible();
    await expect(page.getByTestId('dashboard-app-strip')).toBeAttached();
    // Above the bottom nav, and the page's end stays clear of it.
    const offset = await page.evaluate(() => parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--app-shell-bottom-offset')) || 0);
    const box = (await pill.boundingBox())!;
    expect(box.y + box.height).toBeLessThanOrEqual(844 - offset);
    await expect.poll(() => page.evaluate(() => document.documentElement.style.getPropertyValue('--workspace-dock-clearance'))).not.toBe('0px');
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/phone-pill-390-${theme}.png` });

    await pill.click();
    const sheet = page.getByTestId('workspace-switcher-sheet');
    await expect(sheet.locator('[data-testid^="workspace-switcher-row-"]')).toHaveCount(4);
    await expect(sheet.getByTestId('workspace-switcher-row-conversation:conv-release')).toHaveAttribute('data-waiting', 'true');
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/phone-pill-sheet-390-${theme}.png` });

    // Closing a row closes its window; choosing one opens it the way the phone opens a chat.
    await sheet.getByTestId('workspace-switcher-close-conversation:conv-trip').click();
    await expect(sheet.getByTestId('workspace-switcher-row-conversation:conv-trip')).toHaveCount(0);
    // A swipe to the left closes a row too (touch pointer events dispatched on the row; not a browser gesture).
    const task = sheet.getByTestId('workspace-switcher-row-task:task-stage39-cockpit').getByRole('group');
    const row = (await task.boundingBox())!;
    const y = row.y + row.height / 2;
    await task.dispatchEvent('pointerdown', { pointerId: 7, pointerType: 'touch', isPrimary: true, clientX: row.x + row.width - 20, clientY: y });
    await task.dispatchEvent('pointermove', { pointerId: 7, pointerType: 'touch', isPrimary: true, clientX: row.x + row.width - 160, clientY: y });
    await task.dispatchEvent('pointerup', { pointerId: 7, pointerType: 'touch', isPrimary: true, clientX: row.x + row.width - 160, clientY: y });
    await expect(sheet.getByTestId('workspace-switcher-row-task:task-stage39-cockpit')).toHaveCount(0);

    // A phone opens a chat as the chat page; Back returns to the dashboard with its windows.
    await sheet.getByTestId('workspace-switcher-row-conversation:conv-sync').getByRole('button').first().click();
    await expect(page).toHaveURL(/\/chat\/conv-sync$/);
    await page.goBack();
    await expect(page).toHaveURL(/\/$/);
    await expect(pill).toHaveAccessibleName(/^2 open\b/);
    expect(errors).toEqual([]);
  });
}

test('a phone lists the chats kept in the dock and opens one as the chat page', async ({ page }, info) => {
  test.skip(info.project.name !== 'chromium-390', 'a phone flow');
  await seed(page, 'classic', 'dark', { windows: true });
  await page.route('**/api/v1/user-preferences', (route) => {
    const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
    preferences.display.theme = 'dark';
    preferences.display.dashboard_workspace_windows = true;
    preferences.display.dock_pins = ['conversation:conv-trip'];
    return route.fulfill({ json: preferences });
  });
  await page.goto('/');
  const pill = page.getByTestId('workspace-switcher-pill');
  await expect(pill).toHaveAccessibleName(/^1 pinned\b/);
  await pill.click();
  const row = page.getByTestId('workspace-switcher-pinned-conv-trip');
  await expect(row).toContainText('Trip');
  await row.getByRole('button').first().click();
  await expect(page).toHaveURL(/\/chat\/conv-trip$/);
});

// One live list of work feeds every surface: work an action starts shows in Work in flight and on the board
// at once, moves to Needs you (and the board's waiting column) when it waits, and an inline answer moves it back.
test('started work shows on the dashboard and the board at once, waits for you and is answered in place', async ({ page }) => {
  test.skip((page.viewportSize()?.width ?? 0) < 1024, 'desktop lists and board');
  const TITLE = 'Plan the Lisbon itinerary';
  const live = await seed(page, 'classic', 'dark');
  let socket: WebSocketRoute | undefined;
  await page.routeWebSocket('**/api/ws', (ws) => {
    socket = ws;
    ws.send(JSON.stringify({ type: 'authenticated' }));
    ws.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') ws.send(JSON.stringify({ type: 'pong' })); });
  });
  const announce = async () => {
    live.revision += 1;
    socket!.send(JSON.stringify({ type: 'work_invalidated', reason: 'work_invalidated', revision: String(live.revision), work_scope_key: '*' }));
  };
  const setBoard = (status: string, extra: Record<string, unknown> = {}) => {
    for (const column of Object.values(live.board.columns) as Array<{ items: Array<{ task_id: string }>; total_count: number }>) {
      column.items = column.items.filter((item) => item.task_id !== 't-new');
      column.total_count = column.items.length;
    }
    const target = status === 'running' ? live.board.columns.running : live.board.columns.paused;
    target.items.unshift(task('t-new', TITLE, status, extra));
    target.total_count = target.items.length;
  };
  await page.goto('/');
  const flight = page.getByRole('region', { name: 'Work in flight' });
  const needs = page.getByRole('region', { name: 'Needs you' });
  await expect(flight).toContainText('Checkout review');
  await expect(page.locator('body')).not.toContainText(TITLE);

  // An action starts the work: the server stamps it and announces it. No reload, no polling.
  live.work.unshift(workItem('t-new', TITLE, 'running', { updated_at: new Date().toISOString() }));
  setBoard('running');
  await announce();
  await expect(flight.getByTestId('dashboard-task-row-task:t-new')).toContainText('Running');
  await flight.getByTestId('dashboard-tasks-see-all').click();
  await expect(page.getByRole('region', { name: 'Running' })).toContainText(TITLE);
  const waitingColumn = page.getByTestId('task-board-waiting').locator('xpath=ancestor::div[contains(@class, "primitive-card")]');
  await expect(waitingColumn).toContainText('Hotfix branch question');

  // It needs an answer: the board's waiting column takes it from Running, at once.
  Object.assign(live.work.find((item) => item.id === 'task:t-new')!, {
    state: 'waiting_for_you', actions: ['answer', 'open', 'cancel'], updated_at: new Date().toISOString(),
    waiting: { kind: 'question', prompt: 'Which neighbourhood should we stay in?', options: ['Alfama', 'Baixa'], since: new Date().toISOString() },
  });
  setBoard('paused', { attention_type: 'step_question' });
  await announce();
  const waiting = page.locator('[data-work-item="task:t-new"][data-work-state="waiting_for_you"]');
  await expect(waiting).toHaveCount(1);
  await expect(waitingColumn).toContainText(TITLE);
  await expect(page.getByRole('region', { name: 'Running' })).not.toContainText(TITLE);
  await expect(page.getByRole('region', { name: 'Paused' })).not.toContainText(TITLE);

  // The dashboard has it in Needs you, not in Work in flight.
  await page.goBack();
  await expect(needs.getByTestId('dashboard-needs-you-work:task:t-new')).toContainText('Which neighbourhood should we stay in?');
  await expect(flight).not.toContainText(TITLE);
  if (SHOTS) {
    await page.setViewportSize({ width: 1440, height: 1100 });
    await page.waitForTimeout(500);
    await page.screenshot({ path: `${SHOTS}/work-dashboard-1440-dark.png` });
  }

  // An inline answer sends once, and the item is back in Work in flight with no frame in between.
  await needs.getByTestId('dashboard-needs-you-work:task:t-new').getByRole('button', { name: 'Baixa' }).click();
  await expect(flight.getByTestId('dashboard-task-row-task:t-new')).toContainText('Running');
  await expect(needs).not.toContainText('Which neighbourhood should we stay in?');
  expect(live.answers).toEqual([{ option: 'Baixa' }]);
});

// Content that does not fit scrolls sideways under a hidden scrollbar instead of being cut off with an ellipsis,
// and a vertical gesture over such a row still scrolls the page.
test('a long row scrolls sideways, not into an ellipsis, and the page still scrolls vertically', async ({ page }) => {
  test.skip(!isPhoneViewport(page), 'the phone is where rows run out of width');
  const TITLE = 'Reconcile the quarterly invoices with the bank statements and chase every missing receipt';
  const live = await seed(page, 'classic', 'dark');
  live.work.unshift(workItem('t-long', TITLE, 'waiting_for_you', {
    actions: ['open', 'cancel', 'retry'],
    waiting: { kind: 'credential', prompt: null, options: [], since: minutesAgo(3) },
  }));
  await page.goto('/');

  const text = page.locator('[data-work-item="task:t-long"] .work-text');
  await expect(text).toHaveAttribute('data-hscroll', 'end');
  const metrics = await text.evaluate((node) => {
    const title = node.querySelector('.work-open-title')!;
    return {
      scrollable: node.scrollWidth > node.clientWidth,
      overflowX: getComputedStyle(node).overflowX,
      scrollbarWidth: getComputedStyle(node).scrollbarWidth,
      mask: getComputedStyle(node).maskImage,
      ellipsis: getComputedStyle(title).textOverflow === 'ellipsis',
      titleWidth: title.getBoundingClientRect().width,
      boxWidth: node.clientWidth,
    };
  });
  expect(metrics).toMatchObject({ scrollable: true, overflowX: 'auto', scrollbarWidth: 'none', ellipsis: false });
  expect(metrics.mask).not.toBe('none');
  expect(metrics.titleWidth).toBeGreaterThan(metrics.boxWidth);

  // The actions stay inside the screen while the title scrolls.
  const box = (await page.locator('[data-work-item="task:t-long"] .work-actions').boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(390);

  // Scrolling sideways reveals the rest, and the fade follows.
  await text.evaluate((node) => { node.scrollLeft = 40; });
  await expect(text).toHaveAttribute('data-hscroll', 'both');
  await text.evaluate((node) => { node.scrollLeft = node.scrollWidth; });
  await expect(text).toHaveAttribute('data-hscroll', 'start');

  // A recent conversation with a long title scrolls too.
  const recent = page.getByTestId('dashboard-conversation-row-conv-apps').locator('[data-hscroll]');
  expect(await recent.evaluate((node) => node.scrollWidth > node.clientWidth)).toBe(true);

  // A vertical wheel over the long row moves the page: the row is no scroll trap.
  const scroller = await text.evaluateHandle((node) => {
    for (let element = node.parentElement; element; element = element.parentElement) {
      const { overflowY } = getComputedStyle(element);
      if ((overflowY === 'auto' || overflowY === 'scroll') && element.scrollHeight > element.clientHeight) return element;
    }
    return document.scrollingElement!;
  });
  const before = await scroller.evaluate((node) => node.scrollTop);
  const row = (await text.boundingBox())!;
  await page.mouse.move(row.x + row.width / 2, row.y + row.height / 2);
  await page.mouse.wheel(0, 240);
  await expect.poll(() => scroller.evaluate((node) => node.scrollTop)).toBeGreaterThan(before);
  if (SHOTS) {
    await page.evaluate(() => { for (const node of document.querySelectorAll('[data-hscroll]')) node.scrollLeft = 0; });
    await scroller.evaluate((node) => { node.scrollTop = 0; });
    await page.screenshot({ path: `${SHOTS}/hscroll-390-dark.png` });
  }
});
