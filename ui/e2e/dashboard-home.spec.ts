import { expect, test, type Locator, type Page, type WebSocketRoute } from '@playwright/test';

import { drag } from './ios-fixture';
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
  id, kind, title, format, updated_at: minutesAgo(10 + index * 400),
  created_at: minutesAgo(900), owner_email: 'owner@cognis.test', is_favorite: true, size_bytes: 10, status: 'approved', origin: 'agent',
  is_readonly: false, revision: index % 2 ? 1 : 3, agent_id: null, agent_name: index % 3 === 2 ? 'Forge' : 'Atlas', project_id: null, project_name: null, conversation_id: null,
  conversation_title: null, task_id: null, task_title: null, lineage_id: id,
}));

async function seed(page: Page, family: string, theme: 'light' | 'dark', { windows = false, pins = [] }: { windows?: boolean; pins?: string[] } = {}) {
  await installTaskCockpitFixture(page, { dashboardWorkspaceWindows: windows });
  // What the server holds now; a test changes it and announces the change with a work_invalidated frame.
  const live = { work: structuredClone(workItems) as Array<Record<string, any>>, board: structuredClone(board), revision: 1, answers: [] as unknown[] };
  const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
  preferences.display.theme = theme;
  preferences.display.theme_family = family as typeof preferences.display.theme_family;
  preferences.display.dashboard_workspace_windows = windows;
  preferences.display.dock_pins = [...pins];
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
    const openedRegion = page.getByRole('region', { name: 'Recent documents' });
    await expect(starredRegion.getByTestId('dashboard-starred-item')).toHaveCount(onDesktop ? 6 : 5);
    await expect(openedRegion).toBeVisible();
    if (isPhone) {
      // Phone order: Needs you first, then agents and Apps, work, recent conversations, usage, recent documents, starred.
      const top = async (locator: Locator) => (await locator.boundingBox())!.y;
      const order = [
        page.getByTestId('dashboard-launcher'),
        page.getByRole('region', { name: 'Needs you' }),
        page.getByRole('navigation', { name: 'Agents' }),
        page.getByRole('navigation', { name: 'Apps' }),
        page.getByTestId('dashboard-work-strip'),
        recent,
        page.getByTestId('dashboard-providers'),
        openedRegion,
        starredRegion,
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

    // 3: recent documents are one card with two segments. This device has opened documents, so Opened shows first;
    // apps and an app's own document are not repeated there.
    const recentDocs = page.getByRole('region', { name: 'Recent documents' });
    await expect(recentDocs.getByRole('radio', { name: 'Opened' })).toBeChecked();
    await expect(recentDocs.getByTestId('dashboard-recent-document')).toHaveCount(2);
    await expect(recentDocs).toContainText('Checkout redesign — design report');
    await expect(recentDocs).toContainText('Budget review');
    await expect(recentDocs.getByRole('link').first()).toHaveAttribute('data-workspace-launch', '');
    // Updated lists what was created or changed lately, newest first, from the Library, with who did it.
    await recentDocs.getByRole('radio', { name: 'Updated' }).check();
    const updatedRows = recentDocs.getByTestId('dashboard-updated-document');
    await expect(updatedRows).toHaveCount(6);
    await expect(updatedRows.first()).toContainText('Checkout redesign — design report');
    await expect(updatedRows.first()).toContainText(/Updated .*· by Atlas/);
    await expect(recentDocs.getByTestId('dashboard-recent-documents-library')).toHaveAttribute('href', '/library?sort=updated');
    await expect(recentDocs).not.toContainText('Journal — this week');
    if (SHOTS) {
      const size = page.viewportSize()!;
      await page.setViewportSize({ width: size.width, height: size.width >= 1024 ? 1100 : 2100 });
      await page.waitForTimeout(400);
      await recentDocs.scrollIntoViewIfNeeded();
      await recentDocs.screenshot({ path: `${SHOTS}/recent-documents-updated-${info.project.name}-${family}-${theme}.png` });
      await page.setViewportSize(size);
    }
    await recentDocs.getByRole('radio', { name: 'Opened' }).check();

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
  ['a recently updated document', async (page) => {
    await page.getByRole('region', { name: 'Recent documents' }).getByRole('radio', { name: 'Updated' }).check();
    await page.getByTestId('dashboard-updated-document').first().click();
  }],
  ['an app', (page) => appButton(page, 'pcfg_car', 'Car service').click()],
];

for (const [name, open] of opens) {
  test(`${name} opens over the dashboard and does not navigate away`, async ({ page }) => {
    test.skip(isPhoneViewport(page), 'a phone has no windows: what a desktop opens as one opens as its page (see the tests below)');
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

test('the recent documents card lists what changed, opens a window from a row and is captured at 1366 light', async ({ page }, info) => {
  test.skip(info.project.name !== 'chromium-1440', 'the 1366 desktop capture');
  await page.setViewportSize({ width: 1366, height: 1000 });
  await seed(page, 'classic', 'light', { windows: true });
  await page.goto('/');
  await expect(page.getByTestId('workspace-layer')).toBeAttached();
  const card = page.getByRole('region', { name: 'Recent documents' });
  await card.getByRole('radio', { name: 'Updated' }).check();
  await expect(card.getByTestId('dashboard-updated-document')).toHaveCount(6);
  await expect(card.getByTestId('dashboard-updated-document').first()).toContainText(/Updated .* · by Atlas/);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/recent-documents-dashboard-1366-light.png` });
  const navigations: string[] = [];
  page.on('framenavigated', (frame) => { if (frame === page.mainFrame()) navigations.push(new URL(frame.url()).pathname); });
  await page.route('**/api/v1/library/items/deliverable/doc-report', (route) => route.fulfill({ json: { ...favourites[0], format: 'markdown' } }));
  await page.route('**/api/v1/library/deliverables/doc-report/content', (route) => route.fulfill({ json: {
    deliverable_id: 'doc-report', title: favourites[0].title, format: 'markdown', revision: 3, created_at: favourites[0].created_at,
    content: '# Checkout redesign\n\nThe new flow keeps the cart on one screen. Payment details are asked once.\n\n- Guest checkout stays\n- Saved cards move to the account page\n',
  } }));
  await card.getByTestId('dashboard-updated-document').first().click();
  await expect(surface(page).first()).toBeVisible();
  await page.waitForTimeout(800);
  expect(new URL(page.url()).pathname, 'the dashboard is still the page').toBe('/');
  expect(navigations.filter((path) => path !== '/')).toEqual([]);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/recent-documents-window-1366-light.png` });
});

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

// Whatever the desktop dashboard opens as a window, the phone opens as a page of the dashboard's context: the dock bar under it, the item
// current in it, and its Dashboard tile back to the dashboard.
for (const [kind, href, key] of [
  ['a topic chat', '/chat/conv-release', 'conversation:conv-release'],
  ['a task', '/tasks/task-stage39-cockpit', 'task:task-stage39-cockpit'],
  ['a schedule', '/schedules/s1', 'schedule:s1'],
  ['a document', `/d/${reportDocId}`, `deliverable:${reportDocId}`],
  ['an app', `/d/${entryId('pcfg_car')}?from=apps`, `deliverable:${entryId('pcfg_car')}`],
] as const) {
  test(`a phone opens ${kind} from the dashboard as its page with the dock bar, and the Dashboard tile goes back`, async ({ page }, info) => {
    test.skip(info.project.name !== 'chromium-390', 'the phone dock is the 390 px run');
    await seed(page, 'classic', 'dark', { windows: true });
    await page.goto('/');
    await expect(page.getByTestId('workspace-layer')).toBeAttached();
    await launch(page, href);
    await expect(page).toHaveURL(new RegExp(`${href.replace(/[?]/g, '\\?')}$`));
    await expect(page.locator('[data-testid="dashboard-entity-modal"], [data-testid="library-resource-modal"]')).toHaveCount(0);
    const bar = page.getByTestId('phone-dock-bar');
    await expect(bar).toBeVisible();
    await expect(bar.locator(`[data-workspace-switcher-key="${key}"] [data-current="true"], [data-workspace-switcher-key="${key}"][data-current="true"]`)).toHaveCount(1);
    await bar.getByTestId('phone-dock-dashboard').click();
    await expect(page).toHaveURL(/\/$/);
    await expect(bar).toBeVisible();
  });
}

test('a phone lists recent documents in the dashboard and opens a row as a page of the dashboard context (390 dark)', async ({ page }, info) => {
  test.skip(info.project.name !== 'chromium-390', 'the phone run');
  await seed(page, 'classic', 'dark', { windows: true });
  await page.goto('/');
  const card = page.getByRole('region', { name: 'Recent documents' });
  await expect(card.getByRole('radio', { name: 'Opened' })).toBeChecked();
  await expect(card.getByTestId('dashboard-recent-document')).toHaveCount(2);
  await card.getByRole('radio', { name: 'Updated' }).check();
  await expect(card.getByTestId('dashboard-updated-document')).toHaveCount(6);
  await expect(card.getByTestId('dashboard-updated-document').first()).toContainText(/Updated .* \u00b7 by Atlas/);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), 'no sideways overflow').toBe(true);
  await card.scrollIntoViewIfNeeded();
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/recent-documents-dashboard-390-dark.png` });
  // The Opened segment opens a document like every other row: its page, the dock bar under it.
  await card.getByRole('radio', { name: 'Opened' }).check();
  await card.getByTestId('dashboard-recent-document').filter({ hasText: 'Checkout redesign' }).click();
  await expect(page).toHaveURL(new RegExp(`/d/${reportDocId}$`));
  await expect(page.getByTestId('phone-dock-bar')).toBeVisible();
});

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
    await expect(window.getByTestId(`workspace-window-chat-controls-${key}`).getByTestId('chat-header-info')).toBeVisible();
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
    // The dock bar reserves its own height, so the end of the page stops above it.
    expect(await lowestBottom()).toBeLessThanOrEqual((await page.getByTestId('phone-dock-bar').boundingBox())!.y + 1);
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

// The dismiss × is the last control of a Needs you row, on its right edge, whatever actions the row has; and the desktop
// dock keeps its tiles apart so no badge reaches a neighbour. DASHBOARD_HOME_SHOTS writes one capture of each.
for (const width of [1440, 1366]) {
  for (const theme of ['dark', 'light'] as const) {
    test(`the dismiss × ends a Needs you row and dock tiles keep clear of each other (${width} ${theme})`, async ({ page }, info) => {
      test.skip(isPhoneViewport(page), 'a desktop dock and its two-column home');
      test.setTimeout(90_000);
      await page.setViewportSize({ width, height: 1000 });
      await seed(page, 'classic', theme, { windows: true });
      const many = Array.from({ length: 6 }, (_, index) => ({
        ...agents[index % agents.length], agent_id: `agent-extra-${index}`, name: `Extra ${index}`, display_name: `Extra ${index}`,
      }));
      await page.route((url) => url.pathname === '/api/v1/agents', (route) => route.fulfill({ json: { items: [...agents, ...many], has_more: false, next_cursor: null } }));
      await page.goto('/');
      await expect(page.getByTestId('workspace-dock')).toBeVisible({ timeout: 20_000 });

      const row = page.getByTestId('dashboard-issue-exec-1');
      const dismiss = row.getByTestId('dashboard-issue-dismiss-exec-1');
      await expect(dismiss).toBeVisible();
      await expect(row.getByRole('button', { name: 'View' })).toBeVisible();
      const rects = await row.evaluate((node) => {
        const box = (element: Element) => { const rect = element.getBoundingClientRect(); return { left: rect.left, right: rect.right, width: rect.width, height: rect.height }; };
        const controls = [...node.querySelectorAll('button, a')];
        const last = controls[controls.length - 1];
        return { row: box(node), controls: controls.map(box), lastIsDismiss: last.getAttribute('data-testid') === 'dashboard-issue-dismiss-exec-1' };
      });
      expect(rects.lastIsDismiss).toBe(true);
      const target = rects.controls[rects.controls.length - 1];
      expect(target.width).toBeGreaterThanOrEqual(44);
      expect(target.height).toBeGreaterThanOrEqual(44);
      expect(rects.row.right - target.right).toBeLessThanOrEqual(12);
      for (const control of rects.controls.slice(0, -1)) expect(control.right).toBeLessThanOrEqual(target.left);
      if (SHOTS) await page.getByTestId('dashboard-issues-list').screenshot({ path: `${SHOTS}/needs-you-${width}-${theme}.png` });

      for (const id of ['conv-sync', 'conv-tiles', 'conv-tax', 'conv-trip', 'conv-router', 'conv-recipes', 'conv-garden', 'conv-release']) {
        await launch(page, `/chat/${id}`);
        await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
      }
      const dock = page.getByTestId('workspace-dock');
      await expect(dock.locator('[data-workspace-switcher-key]')).toHaveCount(8);
      const scroller = dock.getByTestId('workspace-dock-left');
      expect(await scroller.evaluate((node) => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
      const spacing = await dock.evaluate((node) => {
        const tiles = [...node.querySelectorAll('.dock-it')].map((tile) => ({ tile, rect: tile.getBoundingClientRect() }))
          .filter(({ rect }) => rect.width > 0).sort((a, b) => a.rect.left - b.rect.left);
        let gap = Infinity;
        for (let index = 1; index < tiles.length; index++) gap = Math.min(gap, tiles[index].rect.left - tiles[index - 1].rect.right);
        // A badge that hangs off its tile must not touch any other tile.
        let badges = 0;
        let touching = 0;
        for (const { tile } of tiles) {
          for (const badge of tile.querySelectorAll('.dock-pile-count, .dock-owner, .dock-project, [data-testid="dock-app-badge"]')) {
            badges++;
            const b = badge.getBoundingClientRect();
            for (const other of tiles) {
              if (other.tile === tile) continue;
              const o = other.rect;
              if (b.left < o.right && b.right > o.left && b.top < o.bottom && b.bottom > o.top) touching++;
            }
          }
        }
        return { gap, badges, touching };
      });
      expect(spacing.gap).toBeGreaterThanOrEqual(12);
      expect(spacing.badges).toBeGreaterThan(0);
      expect(spacing.touching).toBe(0);
      if (SHOTS) await page.screenshot({ path: `${SHOTS}/dock-spacing-${width}-${theme}.png`, clip: { x: 0, y: 1000 - 140, width, height: 140 } });
    });
  }
}

// Opening never fails for the number of windows kept. Only what is shown at once is bounded (six at 1366 px): the least
// recently used shown window is minimized instead, with no error.
test('an iPad opens another window with ten minimized and six shown by minimizing the oldest shown one', async ({ page }) => {
  test.skip(isPhoneViewport(page), 'a desktop or tablet workspace');
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 1366, height: 1024 });
  await seed(page, 'classic', 'dark', { windows: true });
  await page.goto('/');
  await expect(page.getByTestId('workspace-dock')).toBeVisible({ timeout: 20_000 });
  const ids = Array.from({ length: 17 }, (_, index) => `conv-limit-${index}`);
  const shown = page.locator('[data-window-key][data-minimized="false"]');
  const minimized = page.locator('[data-window-key][data-minimized="true"]');
  for (const id of ids.slice(0, 16)) {
    await launch(page, `/chat/${id}`);
    await expect(page.locator(`[data-window-key="conversation:${id}"]`)).toHaveCount(1);
  }
  await page.waitForTimeout(1500);
  // Sixteen opened: the screen keeps six, the other ten are minimized.
  await expect(shown).toHaveCount(6);
  await expect(minimized).toHaveCount(10);
  // The six shown are the six opened last; the one opened longest ago of them is next to give way.
  const oldestShown = 'conversation:conv-limit-10';
  await expect(page.locator(`[data-window-key="${oldestShown}"]`)).toHaveAttribute('data-minimized', 'false');

  await launch(page, `/chat/${ids[16]}`);
  await expect(page.locator(`[data-window-key="conversation:${ids[16]}"]`)).toHaveAttribute('data-minimized', 'false');
  await expect(shown).toHaveCount(6);
  await expect(minimized).toHaveCount(11);
  await expect(page.locator(`[data-window-key="${oldestShown}"]`)).toHaveAttribute('data-minimized', 'true');
  await expect(page.getByText(/Retained window limit/)).toHaveCount(0);
});

// Ctrl+` stands for Ctrl+Tab here: a browser tab never hands Ctrl+Tab to the page.
for (const theme of ['light', 'dark'] as const) {
  test(`the window switcher previews, steps through and opens windows by recency (${theme})`, async ({ page }, info) => {
    test.skip(isPhoneViewport(page), 'a phone has no windows');
    await seed(page, 'classic', theme, { windows: true });
    const paragraphs = Array.from({ length: 400 }, (_, index) => `Paragraph ${index + 1}. The new flow keeps the cart on one screen.`);
    await page.route('**/api/v1/library/items/deliverable/doc-report', (route) => route.fulfill({ json: { ...favourites[0], format: 'markdown' } }));
    await page.route('**/api/v1/library/deliverables/doc-report/content', (route) => route.fulfill({ json: {
      deliverable_id: 'doc-report', title: favourites[0].title, format: 'markdown', revision: 3, created_at: favourites[0].created_at,
      content: `# Checkout redesign\n\n${paragraphs.join('\n\n')}\n`,
    } }));
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock')).toBeVisible({ timeout: 20_000 });
    const card = page.getByRole('region', { name: 'Recent documents' });
    await card.getByRole('radio', { name: 'Updated' }).check();
    await card.getByTestId('dashboard-updated-document').first().click();
    const document = page.locator('[data-window-key="deliverable:doc-report"]');
    const far = document.getByText('Paragraph 200.', { exact: false });
    await far.scrollIntoViewIfNeeded();
    for (const id of ['conv-release', 'conv-trip', 'conv-checkout']) {
      await launch(page, `/chat/${id}`);
      await expect(page.locator(`[data-window-key="conversation:${id}"]`)).toBeVisible();
    }
    const front = () => page.locator('.workspace-dock-item[data-active="true"]').getAttribute('data-workspace-switcher-key');
    await expect.poll(front).toBe('conversation:conv-checkout');

    // A quick press toggles the last two windows and shows nothing.
    await page.keyboard.press('Control+Backquote');
    expect(await front()).toBe('conversation:conv-trip');
    await expect(page.getByTestId('window-switcher')).toHaveCount(0);
    await page.keyboard.press('Control+Backquote');
    expect(await front()).toBe('conversation:conv-checkout');

    // Moving by keyboard first makes the browser draw focus rings.
    await page.keyboard.press('Tab');
    await page.keyboard.down('Control');
    for (let step = 0; step < 3; step++) await page.keyboard.press('Backquote');
    const switcher = page.getByTestId('window-switcher');
    await expect(switcher.getByRole('option')).toHaveCount(4);
    await expect(page.getByTestId('window-switcher-title')).toHaveText(String(favourites[0].title));
    // Only the selected window is marked, not the row that holds the focus.
    const row = switcher.getByRole('listbox');
    await expect(row).toBeFocused();
    expect(await row.evaluate((node) => node.matches(':focus-visible'))).toBe(true);
    await expect(row).toHaveCSS('box-shadow', 'none');
    // The preview shows the part of the document the window shows, and only that part.
    const preview = page.getByTestId('window-switcher-preview');
    await expect(preview).toHaveAttribute('data-live', 'true');
    const stage = (await preview.boundingBox())!;
    const line = (await preview.getByText('Paragraph 200.', { exact: false }).boundingBox())!;
    expect(line.y).toBeGreaterThan(stage.y);
    expect(line.y + line.height).toBeLessThan(stage.y + stage.height);
    // At the same place as in the window, to within a line.
    const [shot, source, sourceLine] = await Promise.all([preview.locator('.switcher-shot').boundingBox(), document.boundingBox(), far.boundingBox()]);
    expect(Math.abs((line.y - shot!.y) / shot!.height - (sourceLine!.y - source!.y) / source!.height)).toBeLessThan(0.02);
    await expect(preview.getByText('Paragraph 1.', { exact: false })).toHaveCount(0);
    expect(await page.locator('[data-window-key="deliverable:doc-report"]').count()).toBe(1);
    await page.waitForTimeout(300);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/window-switcher-${info.project.name}-${theme}.png` });

    await page.keyboard.press('Escape');
    await expect(switcher).toHaveCount(0);
    expect(await front()).toBe('conversation:conv-checkout');
    await page.keyboard.up('Control');

    // A minimized window comes last and is restored.
    await page.evaluate(() => (document.querySelector('[data-testid="workspace-window-minimize-conversation:conv-checkout"]') as HTMLElement).click());
    await expect.poll(front).toBe('conversation:conv-trip');
    await page.keyboard.down('Control');
    await page.keyboard.press('Shift+Backquote');
    await expect(page.getByTestId('window-switcher-title')).toHaveText('Checkout redesign');
    await page.waitForTimeout(300);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/window-switcher-minimized-${info.project.name}-${theme}.png` });
    await page.keyboard.up('Control');
    await expect.poll(front).toBe('conversation:conv-checkout');
  });
}

/** Opens a chat and, beside or over it, an app whose first page is a split with these two columns. */
async function openSplitApp(page: Page, columns: (list: (key: string, names: string[]) => unknown) => unknown[]) {
  await seed(page, 'porcelain', 'light', { windows: true });
  const id = docId('half-window-app');
  const list = (key: string, names: string[]) => ({ type: 'data_table', id: key, title: key, hide_when_empty: true, columns: [{ key: 'name', label: 'Name' }], rows: names.map((name) => ({ name })) });
  const content = {
    type: 'dashboard', title: 'Work board', blocks: [],
    pages: ['Today', 'Board', 'Updates', 'Recap', 'Areas', 'Agents', 'Sources'].map((title) => ({
      id: title.toLowerCase(), title, header: 'compact',
      blocks: [
        ...(title === 'Today' ? [{ type: 'hero', title: 'Work board' }] : []),
        { type: 'grid', layout: 'split-2-1', blocks: columns(list) },
      ],
    })),
  };
  await page.route((url) => url.pathname === '/api/v1/package-configurations', (route) => route.fulfill({ json: [
    { ...appTile('pcfg_board', 'Work board', 0, 'briefcase', 'blue'), entry: { kind: 'deliverable', id, title: null } },
  ] }));
  await page.route(`**/api/v1/library/items/deliverable/${id}`, (route) => route.fulfill({ json: { ...favourites[0], id, lineage_id: id, title: 'Work board', format: 'rich', app_configuration_id: 'pcfg_board' } }));
  await page.route(`**/api/v1/library/deliverables/${id}/content`, (route) => route.fulfill({ json: {
    deliverable_id: id, title: 'Work board', format: 'rich', status: 'final', lineage_id: id, revision: 1, latest_deliverable_id: id, latest_revision: 1, revision_count: 1, is_latest: true,
    content: 'Work board', rich_payload: content,
  } }));
  await page.goto('/');
  await expect(page.getByTestId('workspace-dock')).toBeVisible({ timeout: 20_000 });
  await launch(page, '/chat/conv-release');
  await expect(page.locator('[data-window-key="conversation:conv-release"]')).toBeVisible();
  await launch(page, `/d/${id}`);
  const app = page.locator(`[data-window-key="deliverable:${id}"]`);
  const grid = app.locator('.rich-grid');
  const [main, side] = [0, 1].map((index) => grid.locator('> .rich-block-list > .rich-block-anchor').nth(index));
  await expect(grid).toBeVisible();
  return { app, grid, main, side };
}
const box = async (target: Locator) => (await target.boundingBox())!;

for (const [name, block] of [
  ['a list', (list) => ({ type: 'section', id: 'side', blocks: [list('Meetings', ['Planning at 10'])] })],
  ['a closed detail', () => ({ type: 'modal', id: 'side', title: 'Planning at 10', blocks: [{ type: 'markdown', content: 'Agenda' }] })],
] satisfies [string, (list: (key: string, names: string[]) => unknown) => unknown][]) {
  test(`an app keeps its side column in a wide window when it shows ${name}`, async ({ page }, info) => {
    test.skip(info.project.name !== 'chromium-1440', 'one project covers the layout');
    const { main, side } = await openSplitApp(page, (list) => [{ type: 'section', id: 'main', blocks: [list('Tasks', ['Review the export'])] }, block(list)]);
    await expect(side.getByText('Planning at 10').first()).toBeVisible();
    expect((await box(side)).x).toBeGreaterThan((await box(main)).x + (await box(main)).width);
  });
}

test.describe('an app in a window on half an iPad', () => {
  // A touch screen of this size tiles its windows in halves.
  test.use({ viewport: { width: 1366, height: 1024 }, hasTouch: true, isMobile: true });

  test('keeps its title whole, uses the width of an empty side column and is an app in the window switcher', async ({ page }, info) => {
    test.skip(info.project.name !== 'chromium-1440', 'one project covers the fixed viewport');
    const { app, grid, main } = await openSplitApp(page, (list) => [{ type: 'section', id: 'main', blocks: [list('Tasks', ['Review the export'])] }, { type: 'section', id: 'side', blocks: [list('Meetings', [])] }]);
    await expect(main.getByText('Review the export')).toBeVisible();
    const title = app.locator('.rich-app-band.compact :is(h1, h2)');
    await expect(title).toBeVisible();
    expect((await app.boundingBox())!.width).toBeLessThan(600);
    // The title has the row to itself, with the tabs below it, and fits.
    const tabs = app.locator('.rich-app-band .rich-page-navigation');
    await expect.poll(async () => (await box(tabs)).y - (await box(title)).y - (await box(title)).height).toBeGreaterThanOrEqual(0);
    expect(await title.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);

    expect((await box(main)).width).toBeCloseTo((await box(grid)).width, 0);

    // The switcher names the app, and only the selected tile is outlined.
    await page.locator('[data-window-key="conversation:conv-release"] textarea').focus();
    await page.keyboard.down('Control');
    await page.keyboard.press('Backquote');
    await page.waitForTimeout(400);
    const switcher = page.getByTestId('window-switcher');
    await expect(switcher).toBeVisible();
    // The first step is the chat below; the next one is back at the app.
    await page.keyboard.press('Backquote');
    await expect(page.getByTestId('window-switcher-title')).toHaveText('Work board');
    await expect(switcher.locator('.switcher-meta')).toHaveText(/^App/);
    const strip = switcher.getByRole('listbox');
    await expect(strip).toBeFocused();
    expect(await strip.evaluate((node) => getComputedStyle(node).boxShadow)).toBe('none');
    await page.keyboard.press('Escape');
    await page.keyboard.up('Control');
  });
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

  test('the hover card and the dock stay in front of the windows, however many are open', async ({ page }, info) => {
    await seed(page, 'classic', 'dark', { windows: true });
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock')).toBeVisible();
    const windowOf = (id: string) => page.locator(`[data-window-key="conversation:${id}"]`);
    for (const { conversation_id: id } of topics) {
      await launch(page, `/chat/${id}`);
      await expect(windowOf(id)).toBeVisible();
    }
    const front = windowOf('conv-photos');
    await expect(front).toHaveAttribute('data-focused', 'true');
    const tile = page.getByTestId('workspace-dock-restore-conversation:conv-photos');
    await tile.hover();
    const card = page.locator('[data-dock-label-key]');
    await expect(card).toBeVisible();
    // The front window over the whole page, and a card that takes part in the hit test (it lets the pointer through).
    await page.addStyleTag({ content: `[data-dock-label-key] { pointer-events: auto !important; }
      [data-window-key="conversation:conv-photos"] { left: 0 !important; top: 0 !important; width: 100vw !important; height: 100vh !important; }` });
    await expect.poll(async () => (await front.boundingBox())!.height).toBe(page.viewportSize()!.height);
    await page.screenshot({ path: info.outputPath('dock-card-over-windows.png') });
    const inFront = (item: Locator) => item.evaluate((node) => {
      const box = node.getBoundingClientRect();
      return node.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
    });
    expect(await inFront(card), 'the hover card is in front').toBe(true);
    expect(await inFront(tile), 'the dock is in front').toBe(true);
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
    // The windows come first and the launcher gives way, so only a dock of windows alone wider than the row needs the stack.
    await page.setViewportSize({ width: 768, height: 760 });
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock')).toBeVisible();
    for (const id of ['conv-sync', 'conv-tiles', 'conv-tax', 'conv-trip', 'conv-router', 'conv-recipes', 'conv-garden', 'conv-bike', 'conv-photos', 'conv-release']) {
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

  test('a scrolled-away dock edge shows a faint chevron on that side only, without moving the dock', async ({ page }, info) => {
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
    const left = page.getByTestId('workspace-dock-left');
    await expect(page.getByTestId('workspace-dock-agent-agent-extra-15')).toBeAttached();
    await page.mouse.move(10, 10);
    const dock = page.getByTestId('workspace-dock');
    const start = page.getByTestId('hscroll-hint-start');
    const end = page.getByTestId('hscroll-hint-end');
    const opacity = (hint: Locator) => hint.evaluate((node) => Number(getComputedStyle(node).opacity));
    const geometry = () => dock.evaluate((node) => [node, ...node.querySelectorAll('[data-dock-key]')].map((item) => {
      const rect = item.getBoundingClientRect();
      return [Math.round(rect.x), Math.round(rect.y), Math.round(rect.width), Math.round(rect.height)];
    }));

    // At the start only the end is scrolled away: its chevron shows, the start one does not.
    await expect.poll(() => opacity(end)).toBeGreaterThan(0.3);
    expect(await opacity(end)).toBeLessThanOrEqual(0.45);
    expect(await opacity(start)).toBe(0);
    await dock.screenshot({ path: info.outputPath('dock-overflow-start.png') });
    // The chevrons are overlays: hiding them leaves the dock and every tile where they were.
    const withHints = await geometry();
    await page.addStyleTag({ content: '.hscroll-hint { display: none !important; }' });
    expect(await geometry()).toEqual(withHints);

    // Paging toward the end swaps the sides.
    await page.addStyleTag({ content: '.hscroll-hint { display: grid !important; }' });
    await left.evaluate((node) => { node.scrollLeft = node.scrollWidth; });
    await expect.poll(() => opacity(start)).toBeGreaterThan(0.3);
    expect(await opacity(end)).toBe(0);
    // A press on the start chevron scrolls one page back.
    const before = await left.evaluate((node) => node.scrollLeft);
    await start.click();
    await expect.poll(() => left.evaluate((node) => node.scrollLeft)).toBeLessThan(before - 100);
    await dock.screenshot({ path: info.outputPath('dock-overflow-scrolled.png') });
  });

  test('an overflowing dock scrolls as one strip: every group moves together and the system controls stay in place', async ({ page }) => {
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
      preferences.display.dock_pins = [...many.map((agent) => `agent:${agent.agent_id}`), 'conversation:conv-trip'];
      return route.fulfill({ json: preferences });
    });
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock-agent-agent-extra-15')).toBeAttached();
    await launch(page, '/chat/conv-sync');
    await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
    const dock = page.getByTestId('workspace-dock');
    const scroller = dock.getByTestId('workspace-dock-left');
    const lastWindow = dock.getByTestId('workspace-dock-restore-conversation:conv-sync');
    const firstAgent = dock.getByTestId('workspace-dock-agent-agent-extra-0');
    await expect(lastWindow).toBeAttached();
    // One scroller for the whole row: nothing inside it scrolls on its own, and it holds every group.
    await expect(dock.locator('[data-hscroll]')).toHaveCount(1);
    await expect(scroller.getByTestId('workspace-dock-chats')).toBeAttached();
    await expect(scroller.getByTestId('workspace-dock-strip')).toBeAttached();
    expect(await scroller.evaluate((node) => node.scrollWidth > node.clientWidth)).toBe(true);
    const inside = async (item: Locator) => {
      const [box, frame] = [(await item.boundingBox())!, (await scroller.boundingBox())!];
      return box.x >= frame.x - 1 && box.x + box.width <= frame.x + frame.width + 1;
    };
    expect(await inside(firstAgent)).toBe(true);
    expect(await inside(lastWindow)).toBe(false);

    // Scrolling moves the agents, the pinned chat and the window by the same distance.
    const lefts = async () => Promise.all([firstAgent, dock.getByTestId('workspace-dock-chat-conv-trip'), lastWindow].map(async (item) => (await item.boundingBox())!.x));
    const before = await lefts();
    await scroller.evaluate((node) => { node.scrollLeft = 100; });
    const after = await lefts();
    expect(after.map((x, index) => Math.round(before[index] - x))).toEqual([100, 100, 100]);

    // At the end the last window is in view and the first agent is scrolled out.
    await scroller.evaluate((node) => { node.scrollLeft = node.scrollWidth; });
    await expect.poll(() => inside(lastWindow)).toBe(true);
    expect(await inside(firstAgent)).toBe(false);
    const frame = (await scroller.boundingBox())!;
    for (const id of ['workspace-dock-dashboard']) {
      const box = (await dock.getByTestId(id).boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(frame.x + frame.width - 1);
    }
  });

  test('a dock at iPad landscape width stacks what is not in use and fans a stack out on one backing', async ({ page }, info) => {
    await page.setViewportSize({ width: 1366, height: 1024 });
    await seed(page, 'classic', 'dark', { windows: true });
    const many = Array.from({ length: 6 }, (_, index) => ({
      ...agents[index % agents.length], agent_id: `agent-extra-${index}`, name: `Extra ${index}`, display_name: `Extra ${index}`,
    }));
    await page.route((url) => url.pathname === '/api/v1/agents', (route) => route.fulfill({ json: { items: [...agents, ...many], has_more: false, next_cursor: null } }));
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock')).toBeVisible();
    for (const id of ['conv-sync', 'conv-tiles', 'conv-tax', 'conv-trip', 'conv-router', 'conv-recipes', 'conv-garden', 'conv-release']) {
      await launch(page, `/chat/${id}`);
      await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
    }
    const dock = page.getByTestId('workspace-dock');
    // All eight windows show, with no +N stack and no scrolling; the agents collapse into their stack, which carries no text label.
    await expect(dock.locator('[data-workspace-switcher-key]')).toHaveCount(8);
    await expect(dock.getByTestId('workspace-dock-stack')).toHaveCount(0);
    const scroller = dock.getByTestId('workspace-dock-left');
    expect(await scroller.evaluate((node) => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
    const stack = dock.getByTestId('workspace-dock-more-agent');
    await expect(stack).toBeVisible();
    await expect(dock).not.toContainText(/more/i);
    await stack.click();
    const fan = page.getByTestId('workspace-dock-more-fan');
    await expect(fan).toBeVisible();
    await page.waitForTimeout(700);
    const rows = page.locator('[data-testid^="workspace-dock-more-row-"]');
    const boxes = await rows.evaluateAll((nodes) => nodes.map((node) => { const rect = node.getBoundingClientRect(); return [rect.height, rect.top, rect.bottom]; }));
    expect(boxes.length).toBeGreaterThan(1);
    for (const [height] of boxes) expect(height).toBeGreaterThanOrEqual(44);
    for (let index = 1; index < boxes.length; index++) {
      const gap = Math.abs(boxes[index][1] - boxes[index - 1][2]);
      expect(gap).toBeGreaterThanOrEqual(3);
      expect(gap).toBeLessThanOrEqual(7);
    }
    // The column has one opaque backing, so nothing behind reads through between the rows.
    expect(await fan.evaluate((node) => getComputedStyle(node).backgroundColor)).not.toMatch(/rgba\(.*, 0\)$|transparent/);
    await page.screenshot({ path: info.outputPath('dock-ipad-landscape.png'), clip: { x: 0, y: 600, width: 1366, height: 424 } });
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/dock-ipad-landscape-${info.project.name}.png`, clip: { x: 0, y: 600, width: 1366, height: 424 } });
  });

  test('a dragged window snaps to a side only when the pointer rests at the edge for a moment, so it can be placed near it', async ({ page }) => {
    await seed(page, 'classic', 'dark', { windows: true });
    await page.goto('/');
    await expect(page.getByTestId('workspace-dock')).toBeVisible();
    await launch(page, '/chat/conv-sync');
    const title = page.getByTestId('workspace-window-drag-conversation:conv-sync');
    await expect(title).toBeVisible();
    const box = (await title.boundingBox())!;
    const y = box.y + box.height / 2;
    const preview = page.getByTestId('workspace-snap-preview');
    await page.mouse.move(box.x + 120, y);
    await page.mouse.down();
    // Reaching the edge itself shows the snap at once; its place is the left edge of the work area.
    await page.mouse.move(0, y, { steps: 12 });
    await expect(preview).toBeVisible();
    const edge = (await preview.boundingBox())!.x;
    // 20 px in is just placing the window: no preview, however long the pointer stays.
    await page.mouse.move(edge + 20, y, { steps: 4 });
    await expect(preview).toHaveCount(0);
    await page.waitForTimeout(400);
    await expect(preview).toHaveCount(0);
    // Within 8 px the snap waits for the pointer to rest, with no further movement.
    await page.mouse.move(edge + 5, y, { steps: 2 });
    await expect(preview).toHaveCount(0);
    await expect(preview).toBeVisible({ timeout: 1500 });
    await page.mouse.up();
    const box2 = (await page.locator('[data-window-key="conversation:conv-sync"]').boundingBox())!;
    expect(Math.abs(box2.x - edge)).toBeLessThanOrEqual(2);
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

// A phone has no windows. Its dock bar draws the open items by recency in labelled slots, and its drawer shows each
// dock section as a row. What was open on a larger screen follows the person here and opens as a page.
async function openWindowsOnDesktopThenPhone(page: Page, theme: 'light' | 'dark', family = 'classic', { manyAgents = false, pins = [] as string[] } = {}) {
  await page.setViewportSize({ width: 1440, height: 900 });
  await seed(page, family, theme, { windows: true, pins });
  if (manyAgents) {
    // More agents than the dock's cap shows, so the agents have a stack.
    const extra = Array.from({ length: 4 }, (_, index) => ({
      ...agents[index % agents.length], agent_id: `agent-extra-${index}`, name: `Extra ${index}`, display_name: `Extra ${index}`,
    }));
    await page.route((url) => url.pathname === '/api/v1/agents', (route) => route.fulfill({ json: { items: [...agents, ...extra], has_more: false, next_cursor: null } }));
  }
  await page.goto('/');
  await expect(page.getByTestId('workspace-dock')).toBeVisible();
  await page.getByTestId('workspace-dock').locator('[data-dock-kind="agent"]').first().click();
  await expect(page.locator('[data-window-key]').first()).toBeVisible();
  await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
  for (const [href, key] of [['/chat/conv-release', 'conversation:conv-release'], ['/chat/conv-sync', 'conversation:conv-sync'],
    ['/tasks/task-stage39-cockpit', 'task:task-stage39-cockpit']]) {
    await launch(page, href);
    await expect(page.locator(`[data-window-key="${key}"]`)).toBeVisible();
    await page.getByTestId('workspace-dismiss-backdrop').click({ position: { x: 4, y: 4 } });
  }
  await page.setViewportSize({ width: 390, height: 844 });
}

for (const [family, theme] of [['paper', 'dark'], ['classic', 'light']] as const) {
  test(`the phone dock bar scrolls the pinned chats then every open item; the drawer is the launcher (${family} ${theme})`, async ({ page }, info) => {
    test.skip(info.project.name !== 'chromium-390', 'the test sets its own sizes; one run is enough');
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await openWindowsOnDesktopThenPhone(page, theme, family, { pins: ['conversation:conv-trip', 'conversation:conv-sync', 'conversation:conv-tax'] });
    const bar = page.getByTestId('phone-dock-bar');
    await expect(bar).toBeVisible();
    await expect(page.getByRole('navigation', { name: 'Primary' })).toHaveCount(0);
    // No stacks, no launcher tiles. The pinned chats come first in pin order (conv-sync is open and shown once, as its pinned
    // tile), then every open item by recency, whatever the kind, none capped.
    await expect(bar.locator('[data-dock-kind="more"], [data-dock-kind="app"]')).toHaveCount(0);
    // On the dashboard there is no home icon: the row starts at the left edge.
    await expect(bar.getByTestId('phone-dock-dashboard')).toHaveCount(0);
    expect((await bar.locator('.dock-it').first().boundingBox())!.x).toBeLessThan(16);
    const keys = await bar.locator('.dock-it').evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-dock-key')));
    expect(keys.slice(0, 5)).toEqual(['conversation:conv-trip', 'conversation:conv-sync', 'conversation:conv-tax', 'win:task:task-stage39-cockpit', 'win:conversation:conv-release']);
    await expect(bar.locator('.dock-it').nth(5)).toHaveAttribute('data-dock-kind', 'agent');
    // Every slot keeps its width: a long title is cut to its label, not stretched over its neighbours.
    for (const width of await bar.locator('.dock-it').evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect().width))) expect(width).toBeLessThanOrEqual(64.5);
    // The row scrolls sideways; the chevrons stay put at the right edge, outside it.
    const row = bar.locator('[data-hscroll]');
    expect(await row.evaluate((node) => node.scrollWidth > node.clientWidth)).toBe(true);
    const allBefore = (await bar.getByTestId('phone-dock-all').boundingBox())!;
    await row.evaluate((node) => { node.scrollLeft = 120; });
    expect(await row.evaluate((node) => node.scrollLeft)).toBeGreaterThan(0);
    expect((await bar.getByTestId('phone-dock-all').boundingBox())!.x).toBe(allBefore.x);
    await row.evaluate((node) => { node.scrollLeft = 0; });
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/phone-dock-bar-390-${family}-${theme}.png` });

    await bar.getByTestId('phone-dock-all').click();
    const drawer = page.getByTestId('phone-dock-drawer');
    await expect(drawer).toBeVisible();
    // The launcher only: a New chat button, then the agents row. The pinned chats and the open items are the bar's.
    await expect(drawer.getByTestId('phone-dock-new-chat')).toBeVisible();
    await expect(drawer.getByTestId('phone-dock-section-agents').locator('[data-hscroll]')).toHaveCount(1);
    await expect(drawer.getByTestId('phone-dock-section-recent')).toHaveCount(0);
    await expect(drawer.getByTestId('phone-dock-section-chats')).toHaveCount(0);
    await expect(drawer.locator('[data-workspace-switcher-key], [data-dock-kind="chat"]')).toHaveCount(0);
    if (SHOTS) {
      await page.waitForTimeout(500);
      await page.screenshot({ path: `${SHOTS}/phone-dock-drawer-390-${family}-${theme}.png` });
    }

    // New chat closes the drawer and opens the quick composer.
    await drawer.getByTestId('phone-dock-new-chat').click();
    await expect(page.getByTestId('quick-chat')).toBeVisible();
    await expect(page.getByTestId('phone-dock-drawer-panel')).toHaveCount(0);
    await page.getByTestId('quick-chat-close').click();
    await expect(page.getByTestId('quick-chat')).toHaveCount(0);

    // Tapping an item opens its page; it is the item on screen and moves to the front of the open items.
    await bar.getByTestId('workspace-dock-restore-conversation:conv-release').click();
    await expect(page).toHaveURL(/\/chat\/conv-release$/);
    await expect(bar).toBeVisible();
    await expect(bar.locator('[data-current="true"]')).toHaveCount(1);
    await expect(bar.locator('[data-workspace-switcher-key]').first()).toHaveAttribute('data-workspace-switcher-key', 'conversation:conv-release');
    // Away from the dashboard the home icon stands beside the chevrons.
    await expect(bar.getByTestId('phone-dock-dashboard')).toBeVisible();
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/phone-dock-bar-item-390-${family}-${theme}.png` });
    // A pinned chat that is open opens its page from its pinned tile and is the current one.
    await bar.getByTestId('workspace-dock-chat-conv-sync').click();
    await expect(page).toHaveURL(/\/chat\/conv-sync$/);
    await expect(bar.getByTestId('workspace-dock-chat-conv-sync')).toHaveAttribute('data-current', 'true');
    // The fixture has no timeline for this chat; only the page's own errors count.
    expect(errors.filter((message) => !message.startsWith('Unmocked cockpit fixture API'))).toEqual([]);
  });
}

test('a sideways swipe on the phone dock bar scrolls it and a swipe up pulls up the drawer', async ({ page }, info) => {
  test.skip(info.project.name !== 'chromium-390', 'the test sets its own sizes; one run is enough');
  await openWindowsOnDesktopThenPhone(page, 'dark', 'classic', { pins: ['conversation:conv-trip', 'conversation:conv-sync', 'conversation:conv-tax'] });
  const bar = page.getByTestId('phone-dock-bar');
  const box = (await bar.boundingBox())!;
  const at = { x: box.x + box.width / 2 - 40, y: box.y + box.height / 2 };
  // A sideways touch drag is the row's: the bar does not take it and the page does not change.
  const sideways = await drag(page, { from: at, dx: -120, dy: 0, steps: 6, stepMs: 16 });
  expect(sideways.prevented, 'the bar leaves the sideways pan to the row').toBe(false);
  await expect(page).toHaveURL(/\/$/);
  // A swipe up takes the drawer with the finger.
  const up = await drag(page, { from: at, dx: 0, dy: -300, steps: 8, stepMs: 40, holdMs: 120, follow: { selector: '[data-testid="phone-dock-drawer-panel"]', axis: 'y' } });
  expect(up.prevented).toBe(true);
  await expect.poll(() => page.getByTestId('phone-dock-drawer-panel').evaluate((node) => new DOMMatrix(getComputedStyle(node).transform).m42)).toBe(0);
});

// A finger held on a bar slot: the pointer events a touch screen sends, for the dock's long press.
async function longPress(page: Page, slot: Locator): Promise<void> {
  await slot.evaluate((node) => {
    const box = node.getBoundingClientRect();
    node.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerType: 'touch', pointerId: 5, isPrimary: true, clientX: box.x + box.width / 2, clientY: box.y + box.height / 2 }));
  });
  await page.waitForTimeout(650);
}

test('an agent\'s main chat is its avatar in the phone bar, and a long press menu stays on screen', async ({ page }, info) => {
  test.skip(info.project.name !== 'chromium-390', 'the test sets its own sizes; one run is enough');
  await openWindowsOnDesktopThenPhone(page, 'dark');
  const bar = page.getByTestId('phone-dock-bar');
  // A link to an agent's main chat, followed in the app: its page, a conversation of the open set.
  await page.evaluate(() => {
    const link = Object.assign(document.createElement('a'), { href: '/chat/conv-main-vela', id: 'to-main', textContent: 'main' });
    link.style.cssText = 'position:fixed;top:60px;left:10px;z-index:1';
    document.body.append(link);
  });
  await page.locator('#to-main').click();
  await expect(page).toHaveURL(/\/chat\/conv-main-vela$/);
  // Its slot is the agent's round avatar with the agent's name, not a letter tile with a badge.
  const main = bar.locator('.dock-it[data-current="true"]');
  await expect(main).toHaveAttribute('data-dock-kind', 'agent');
  await expect(main.locator('img').first()).toBeVisible();
  await expect(main.locator('[data-dock-shape="bubble"]')).toHaveCount(0);
  await expect(main.locator('.dock-cap')).toHaveText('Vela');

  // The menu of the first and of the last slot stays inside the screen.
  const slots = bar.locator('[data-workspace-switcher-key] .dock-it');
  for (const slot of [slots.first(), slots.last()]) {
    await longPress(page, slot);
    const menu = page.getByTestId('workspace-dock-menu');
    await expect(menu).toBeVisible();
    if (SHOTS) { await page.waitForTimeout(500); await page.screenshot({ path: `${SHOTS}/phone-dock-menu-${await slot.getAttribute('data-dock-kind')}.png` }); }
    const box = (await menu.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(390);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.y + box.height).toBeLessThanOrEqual(844);
    await page.keyboard.press('Escape');
    await expect(menu).toHaveCount(0);
  }

  // The menu of an agent's tile in the drawer (the longest one) fits as well.
  await bar.getByTestId('phone-dock-all').click();
  await expect.poll(() => page.getByTestId('phone-dock-drawer-panel').evaluate((node) => new DOMMatrix(getComputedStyle(node).transform).m42)).toBe(0);
  const tiles = page.getByTestId('phone-dock-drawer').getByTestId('phone-dock-section-agents').locator('.dock-it[data-dock-kind="agent"]');
  for (const tile of [tiles.first(), tiles.last()]) {
    await longPress(page, tile);
    const menu = page.getByTestId('workspace-dock-menu');
    await expect(menu).toBeVisible();
    const box = (await menu.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(390);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.y + box.height).toBeLessThanOrEqual(844);
    await page.keyboard.press('Escape');
    await expect(menu).toHaveCount(0);
  }
});

test('an app opened from the drawer or the bar is the app\'s page with the bar under it', async ({ page }, info) => {
  test.skip(info.project.name !== 'chromium-390', 'the test sets its own sizes; one run is enough');
  await openWindowsOnDesktopThenPhone(page, 'dark');
  const bar = page.getByTestId('phone-dock-bar');
  await bar.getByTestId('phone-dock-all').click();
  await page.getByTestId('phone-dock-drawer').getByTestId('workspace-dock-app-pcfg_myday').click();
  // The app's own address, not the bare document page, and no modal over the dashboard.
  await expect(page).toHaveURL(new RegExp(`/d/${entryId('pcfg_myday')}\\?from=apps$`));
  await expect(bar).toBeVisible();
  // It is the item on screen, shown by the app's icon and name.
  const app = bar.locator('.dock-it[data-current="true"]');
  await expect(app).toHaveAttribute('data-dock-kind', 'app');
  await expect(app.locator('.dock-cap')).toHaveText('My Day');
  await expect(bar.locator('[data-workspace-switcher-key]').first()).toHaveAttribute('data-workspace-switcher-key', `deliverable:${entryId('pcfg_myday')}`);

  // Away and back from the bar: the same app address.
  await bar.locator('[data-workspace-switcher-key]').nth(1).locator('.dock-it').click();
  await expect(page).not.toHaveURL(/\/d\//);
  await bar.locator(`[data-workspace-switcher-key="deliverable:${entryId('pcfg_myday')}"] .dock-it`).click();
  await expect(page).toHaveURL(new RegExp(`/d/${entryId('pcfg_myday')}\\?from=apps$`));
  await expect(bar).toBeVisible();

  // A reload straight into the app page keeps its dashboard context and its identity: the bar loads the app list itself.
  await page.reload();
  await expect(bar).toBeVisible();
  const reloaded = bar.locator('.dock-it[data-current="true"]');
  await expect(reloaded).toHaveAttribute('data-dock-kind', 'app');
  await expect(reloaded.locator('.dock-cap')).toHaveText('My Day');

  // The strip's tile on the dashboard opens the same page.
  await page.goto('/');
  await page.getByTestId('dashboard-app-strip').getByTestId('app-tile').filter({ hasText: 'Journal' }).click();
  await expect(page).toHaveURL(new RegExp(`/d/${entryId('pcfg_journal')}\\?from=apps$`));
  await expect(bar).toBeVisible();
});

test('the phone drawer lists every agent in its sideways row, with no stack, and opens the one picked', async ({ page }, info) => {
  test.skip(info.project.name !== 'chromium-390', 'the test sets its own sizes; one run is enough');
  // More agents than the desktop dock's cap shows.
  await openWindowsOnDesktopThenPhone(page, 'dark', 'classic', { manyAgents: true });
  await page.getByTestId('phone-dock-bar').getByTestId('phone-dock-all').click();
  const drawer = page.getByTestId('phone-dock-drawer');
  await expect(drawer.getByTestId('phone-dock-section-agents')).toBeVisible();
  await expect(drawer.locator('[data-dock-kind="more"], [data-testid^="workspace-dock-more-"]')).toHaveCount(0);
  const row = drawer.getByTestId('phone-dock-section-agents');
  for (const index of [0, 1, 2, 3]) await expect(row.getByTestId(`workspace-dock-agent-agent-extra-${index}`)).toHaveCount(1);
  expect(await row.locator('[data-hscroll]').evaluate((node) => node.scrollWidth > node.clientWidth)).toBe(true);

  const last = row.getByTestId('workspace-dock-agent-agent-extra-3');
  await last.scrollIntoViewIfNeeded();
  await last.click();
  await expect(page).toHaveURL(/\/chat\//);
  await expect(page.getByTestId('workspace-dock-more-fan')).toHaveCount(0);
  await expect(page.getByTestId('phone-dock-drawer-panel')).toHaveCount(0);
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
  await expect(flight.getByTestId('dashboard-task-row-task:t-new')).toContainText('In progress');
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
  await expect(flight.getByTestId('dashboard-task-row-task:t-new')).toContainText('In progress');
  await expect(needs).not.toContainText('Which neighbourhood should we stay in?');
  expect(live.answers).toEqual([{ option: 'Baixa' }]);
});

// Content that does not fit scrolls sideways under a hidden scrollbar instead of being cut off with an ellipsis,
// and a vertical gesture over such a row still scrolls the page. A work row's title is the exception: it wraps
// to two lines and its row is the tap target, so its actions never push it off the screen.
test('a long work title wraps, a long row elsewhere scrolls sideways, and the page still scrolls vertically', async ({ page }) => {
  test.skip(!isPhoneViewport(page), 'the phone is where rows run out of width');
  const TITLE = 'Reconcile the quarterly invoices with the bank statements and chase every missing receipt';
  const live = await seed(page, 'classic', 'dark');
  live.work.unshift(workItem('t-long', TITLE, 'waiting_for_you', {
    actions: ['open', 'cancel', 'retry'],
    waiting: { kind: 'credential', prompt: null, options: [], since: minutesAgo(3) },
  }));
  await page.goto('/');

  const title = page.locator('[data-work-item="task:t-long"] .work-title');
  await expect(title).toBeVisible();
  const metrics = await title.evaluate((node) => {
    const style = getComputedStyle(node);
    return {
      lines: Math.round(node.getBoundingClientRect().height / parseFloat(style.lineHeight)),
      fits: node.scrollWidth <= node.clientWidth + 1,
      ellipsis: style.webkitLineClamp,
    };
  });
  expect(metrics.lines).toBeLessThanOrEqual(2);
  expect(metrics.lines).toBeGreaterThan(1);
  expect(metrics.fits).toBe(true);

  // The row has no inline Open or Cancel and fits the screen.
  await expect(page.locator('[data-work-item="task:t-long"]').getByRole('button', { name: /^(Open|Cancel|Retry)$/ })).toHaveCount(0);
  const box = (await page.locator('[data-work-item="task:t-long"]').boundingBox())!;
  expect(box.x + box.width).toBeLessThanOrEqual(390);

  // A recent conversation with a long title scrolls sideways.
  const recent = page.getByTestId('dashboard-conversation-row-conv-apps').locator('[data-hscroll]');
  expect(await recent.evaluate((node) => node.scrollWidth > node.clientWidth)).toBe(true);
  await expect(recent).toHaveAttribute('data-hscroll', 'end');

  // A vertical wheel over the long row moves the page: the row is no scroll trap.
  const scroller = await title.evaluateHandle((node) => {
    for (let element = node.parentElement; element; element = element.parentElement) {
      const { overflowY } = getComputedStyle(element);
      if ((overflowY === 'auto' || overflowY === 'scroll') && element.scrollHeight > element.clientHeight) return element;
    }
    return document.scrollingElement!;
  });
  const before = await scroller.evaluate((node) => node.scrollTop);
  const row = (await title.boundingBox())!;
  await page.mouse.move(row.x + row.width / 2, row.y + row.height / 2);
  await page.mouse.wheel(0, 240);
  await expect.poll(() => scroller.evaluate((node) => node.scrollTop)).toBeGreaterThan(before);
  if (SHOTS) {
    await page.evaluate(() => { for (const node of document.querySelectorAll('[data-hscroll]')) node.scrollLeft = 0; });
    await scroller.evaluate((node) => { node.scrollTop = 0; });
    await page.screenshot({ path: `${SHOTS}/hscroll-390-dark.png` });
  }
});

// A work row is the action; its secondary actions are the "…" on a pointer device, and only those that apply.
test('work rows open on tap and keep only the applicable actions behind the more button', async ({ page }, info) => {
  test.skip(info.project.name !== 'chromium-1440', 'a pointer flow');
  const live = await seed(page, 'classic', 'dark');
  live.work.push(chatWorker('w1', 'conv-apps', minutesAgo(90)));
  live.work.find((item) => item.id === 'conv:w1')!.todos = [{ content: 'Plan', status: 'completed' }, { content: 'Build', status: 'in_progress' }];
  const cancels: string[] = [];
  page.on('request', (request) => { if (request.url().endsWith('/cancel')) cancels.push(request.url()); });
  await page.goto('/');
  const work = page.getByRole('region', { name: 'Work in flight' });

  // Kind, no inline Open or Cancel, the ring only where the work has todos.
  await expect(work.getByTestId('dashboard-task-row-task:t-run-1').getByTestId('work-kind')).toHaveText('· Task');
  const conversationRow = work.getByTestId('dashboard-task-row-conv:w1');
  await expect(conversationRow.getByTestId('work-kind')).toHaveText('· Agent conversation');
  await expect(conversationRow.getByRole('button', { name: /todo progress: 75% complete/ })).toBeVisible();
  await expect(work.getByRole('button', { name: /^(Open|Cancel)$/ })).toHaveCount(0);
  await expect(work.getByRole('button', { name: /todo progress/ })).toHaveCount(1);

  // The "…" shows on hover only. A running task can be cancelled, which asks first; nothing else applies.
  const running = work.getByTestId('dashboard-task-row-task:t-run-1');
  const more = running.getByRole('button', { name: 'More actions for Checkout review' });
  await expect(more).toHaveCSS('opacity', '0');
  await running.hover();
  await expect(more).toHaveCSS('opacity', '1');
  await more.click();
  const menu = page.getByTestId('row-menu');
  await expect(menu.getByRole('button', { name: 'Retry' })).toHaveCount(0);
  await menu.getByRole('button', { name: 'Cancel…' }).click();
  const confirm = page.getByRole('alertdialog').or(page.getByRole('dialog')).filter({ hasText: 'Cancel this work?' });
  await expect(confirm).toBeVisible();
  expect(cancels).toEqual([]);
  await confirm.getByRole('button', { name: 'Keep it running' }).click();
  expect(cancels).toEqual([]);

  // Failed work can be retried but not cancelled.
  const failed = work.getByTestId('dashboard-task-row-task:t-bad');
  await failed.hover();
  await failed.getByRole('button', { name: 'More actions for Export invoices' }).click();
  await expect(page.getByTestId('row-menu').getByRole('button', { name: 'Cancel…' })).toHaveCount(0);
  await expect(page.getByTestId('row-menu').getByRole('button', { name: 'Retry' })).toBeVisible();
  await page.keyboard.press('Escape');

  // Tapping the row opens the work in place of the dashboard.
  await running.getByRole('button', { name: 'Checkout review', exact: true }).click();
  await expect(page.getByRole('dialog').or(page.locator('[data-window-key]')).first()).toBeVisible();
});

// Captures of the Work card for the before/after board.
test('captures of the Work card', async ({ page }, info) => {
  test.skip(!process.env.DASHBOARD_WORK_SHOTS, 'only when a directory is given');
  const live = await seed(page, 'classic', 'dark');
  live.work.push(chatWorker('w1', 'conv-apps', minutesAgo(90)));
  live.work.find((item) => item.id === 'conv:w1')!.todos = [{ content: 'Plan', status: 'completed' }, { content: 'Build', status: 'in_progress' }];
  await page.goto('/');
  if (isPhoneViewport(page)) await page.getByTestId('dashboard-work-strip').click();
  const card = page.getByTestId('dashboard-tasks-section');
  await expect(card.getByTestId('dashboard-task-row-task:t-run-1')).toBeVisible();
  await card.scrollIntoViewIfNeeded();
  await card.screenshot({ path: `${process.env.DASHBOARD_WORK_SHOTS}/work-${info.project.name}-${process.env.DASHBOARD_WORK_LABEL ?? 'after'}.png` });
});

test('an app opened from the dashboard closes for good: Close leaves to the dashboard and nothing opens it again, back keeps it open', async ({ page }, info) => {
  test.skip(info.project.name !== 'chromium-390', 'the test sets its own sizes; one run is enough');
  await openWindowsOnDesktopThenPhone(page, 'dark');
  await page.route(`**/api/v1/library/items/deliverable/${entryId('pcfg_myday')}`, (route) => route.fulfill({
    json: { ...favourites[0], id: entryId('pcfg_myday'), lineage_id: entryId('pcfg_myday'), title: 'My Day', app_configuration_id: 'pcfg_myday' },
  }));
  const bar = page.getByTestId('phone-dock-bar');
  const appPage = new RegExp(`/d/${entryId('pcfg_myday')}\\?from=apps$`);
  const inBar = bar.locator(`[data-workspace-switcher-key="deliverable:${entryId('pcfg_myday')}"]`);
  const openApp = async () => {
    await bar.getByTestId('phone-dock-all').click();
    await page.getByTestId('phone-dock-drawer').getByTestId('workspace-dock-app-pcfg_myday').click();
    await expect(page).toHaveURL(appPage);
  };
  const stays = async () => {
    await page.waitForTimeout(1000);
    expect(page.url()).toMatch(/\/$/);
  };

  await openApp();
  await expect(inBar).toHaveCount(1);
  await page.getByRole('button', { name: 'Close', exact: true }).click();
  await expect(page).toHaveURL(/\/$/);
  await stays();
  await expect(inBar).toHaveCount(0);

  // Back keeps the app open, and the dashboard stays put.
  await openApp();
  await expect(inBar).toHaveCount(1);
  // The open set is saved before the person goes back.
  await expect.poll(() => page.evaluate((id) => Object.entries(localStorage).some(([key, value]) => key.includes('dashboard.workspace') && value.includes(id)), entryId('pcfg_myday'))).toBe(true);
  await page.goBack();
  await expect(page).toHaveURL(/\/$/);
  await stays();
  await expect(inBar).toHaveCount(1);

  // A reload of the dashboard opens nothing.
  await page.reload();
  await stays();
});

// Read state. A chat counts as read when its latest message is visible in the foreground, on any surface. The
// read is the server's cursor: the fake server below keeps it in the fixtures, so a reload shows what was kept.
const FORGE = 'conv-main-vela';
async function seedReadState(page: Page, pins: string[] = []) {
  const saved = [...directChats, ...topics].map((chat) => ({ chat, copy: { ...chat } }));
  // Nothing waits in Vela's main chat, so an unread reply is what her tile shows.
  Object.assign(directChats.find((chat) => chat.conversation_id === FORGE)!, { has_unread: true, last_message_at: minutesAgo(4) });
  await seed(page, 'classic', 'dark', { windows: true, pins });
  const state = { reads: [] as string[], socket: undefined as WebSocketRoute | undefined, echo: true };
  await page.routeWebSocket('**/api/ws', (ws) => {
    state.socket = ws;
    ws.send(JSON.stringify({ type: 'authenticated' }));
    ws.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') ws.send(JSON.stringify({ type: 'pong' })); });
  });
  let revision = 0;
  const send = (frame: Record<string, unknown>) => state.socket!.send(JSON.stringify(frame));
  await page.route('**/api/v1/conversations/resolve', (route) => {
    const { agent_id: agentId } = route.request().postDataJSON() as { agent_id: string };
    return route.fulfill({ json: directChats.find((chat) => chat.agent_id === agentId) });
  });
  // The server records the read and tells the account's other clients, like POST /conversations/{id}/read.
  await page.route('**/api/v1/conversations/*/read', (route) => {
    const id = /conversations\/([^/]+)\/read/.exec(route.request().url())![1];
    state.reads.push(id);
    const row = [...directChats, ...topics].find((chat) => chat.conversation_id === id);
    if (row) Object.assign(row, { has_unread: false, last_read_at: new Date().toISOString() });
    if (state.echo) send({ type: 'conversation_updated', conversation_id: id, has_unread: false, last_read_at: row?.last_read_at, last_message_at: row?.last_message_at });
    return route.fulfill({ json: { ok: true, last_read_at: row?.last_read_at } });
  });
  // The chat itself: an empty history. A chat counts as read once its snapshot has loaded.
  await page.route('**/api/v1/chat/v2/conversations/*/snapshot**', (route) => {
    const id = /conversations\/([^/]+)\/snapshot/.exec(route.request().url())![1];
    const row = [...directChats, ...topics, ...conversations].find((chat) => chat.conversation_id === id);
    if (!row) return route.fallback();
    return route.fulfill({ json: {
      schema_version: 2, projection_version: 'read-state',
      scope: { key: `conversation:${id}`, kind: 'conversation', conversation_id: id },
      conversation: row, timeline: { items: [], has_more_before: false, before_cursor: null },
      runtime: { active_session_id: null, active_turn_id: null, active_turn_state: null, has_active_turn: false, volatile_items: [] },
      cursor: 'read-state', server_time: new Date().toISOString(),
    } });
  });
  // What the rail counts: unread topic chats from the chats, the issues the dashboard lists for the Dashboard.
  await page.route('**/api/v1/dashboard/navigation-summary', (route) => {
    const unread = topics.filter((chat) => chat.has_unread && chat.pending_notification_types.length === 0).length;
    return route.fulfill({ json: {
      chat_groups: unread ? [{ count: unread, is_active: false, has_unread: true, session_observed: false, pending_notification_types: [], active_session_status: null, active_session_completion_reason: null }] : [],
      dashboard: { total: 1, critical: 0, warning: 1, info: 0, truncated: false }, schedules: 0, tasks: 0,
    } });
  });
  return Object.assign(state, {
    /** A reply arrives: the server holds it unread and announces it. */
    reply(id: string) {
      const row = [...directChats, ...topics].find((chat) => chat.conversation_id === id)!;
      Object.assign(row, { has_unread: true, last_message_at: new Date().toISOString() });
      send({ type: 'conversation_updated', conversation_id: id, has_unread: true, last_message_at: row.last_message_at });
      // The server also pushes the sidebar row of a finished reply.
      send({ type: 'sidebar_conversation_upsert', conversation_id: id, revision: String(++revision), conversation: row });
    },
    restore: () => saved.forEach(({ chat, copy }) => Object.assign(chat, copy)),
  });
}
const unreadDot = (scope: Locator) => scope.getByTestId('activity-avatar-unread');
/** Records whether the dot was ever drawn: a flash that is gone again by the next check still counts. */
const watchDot = (page: Page, testId: string) => page.evaluate((id) => {
  const w = window as unknown as { __dotSeen: boolean };
  w.__dotSeen = false;
  const look = () => { if (document.querySelector(`[data-testid="${id}"] [data-testid="activity-avatar-unread"]`)) w.__dotSeen = true; };
  new MutationObserver(look).observe(document.body, { childList: true, subtree: true, attributes: true });
  look();
}, testId);
const dotWasSeen = (page: Page) => page.evaluate(() => (window as unknown as { __dotSeen: boolean }).__dotSeen);

test.describe('read state of a chat shown in a dashboard window', () => {
  test('reading an unread chat in a window clears its dock dot for good, here and after a reload', async ({ page }) => {
    test.skip(isPhoneViewport(page), 'a phone has no windows (see the phone case below)');
    const server = await seedReadState(page);
    try {
      await page.goto('/');
      const forge = page.getByTestId('workspace-dock-agent-agent-vela');
      await expect(unreadDot(forge)).toBeVisible();
      await forge.click();
      const win = page.locator('[data-window-key^="agent:"]');
      await expect(win).toBeVisible();
      await expect.poll(() => server.reads).toContain(FORGE);
      // Out of the way, the chat is no longer shown: the dot must not come back for what was read.
      await forge.click();
      await expect(win).toHaveAttribute('data-minimized', 'true');
      await page.waitForTimeout(500);
      await expect(unreadDot(forge)).toHaveCount(0);
      await page.reload();
      await expect(forge).toBeVisible();
      await page.waitForTimeout(500);
      await expect(unreadDot(forge)).toHaveCount(0);
    } finally { server.restore(); }
  });

  test('a chat read in a window clears its dock dot at once, before the server says anything', async ({ page }) => {
    test.skip(isPhoneViewport(page), 'a phone has no windows (see the phone case below)');
    const server = await seedReadState(page);
    server.echo = false;
    try {
      await page.goto('/');
      const forge = page.getByTestId('workspace-dock-agent-agent-vela');
      await expect(unreadDot(forge)).toBeVisible();
      await forge.click();
      await expect.poll(() => server.reads).toContain(FORGE);
      await forge.click();
      await expect(page.locator('[data-window-key^="agent:"]')).toHaveAttribute('data-minimized', 'true');
      await page.waitForTimeout(500);
      await expect(unreadDot(forge)).toHaveCount(0);
    } finally { server.restore(); }
  });

  test('an unread topic chat puts no dot on its agent in the dock, whose main chat is read', async ({ page }) => {
    test.skip(isPhoneViewport(page), 'the dock is a desktop surface');
    const server = await seedReadState(page);
    Object.assign(directChats.find((chat) => chat.conversation_id === FORGE)!, { has_unread: false });
    Object.assign(topics.find((chat) => chat.conversation_id === 'conv-sync')!, { has_unread: true, last_message_at: minutesAgo(1) });
    try {
      await page.goto('/');
      const vela = page.getByTestId('workspace-dock-agent-agent-vela');
      await expect(vela).toBeVisible();
      await expect(unreadDot(page.getByTestId('dashboard-conversation-row-conv-sync'))).toBeVisible();
      await expect(unreadDot(vela)).toHaveCount(0);
      // The main chat's own reply does show.
      server.reply(FORGE);
      await expect(unreadDot(vela)).toBeVisible();
    } finally { server.restore(); }
  });

  test('reading a topic chat in a window clears the Chat rail badge, and the Dashboard badge keeps counting issues', async ({ page }) => {
    test.skip(isPhoneViewport(page), 'the rail is a desktop surface');
    const server = await seedReadState(page);
    const sync = topics.find((chat) => chat.conversation_id === 'conv-sync')!;
    Object.assign(sync, { has_unread: true, last_message_at: minutesAgo(1) });
    try {
      await page.goto('/');
      const rail = page.locator('nav').filter({ has: page.locator('a[href="/schedules"]') }).filter({ visible: true });
      const badge = (href: string) => rail.locator(`a[href="${href}"] [data-testid^="navigation-attention"]`);
      await expect(badge('/chat')).toHaveCount(1);
      await launch(page, '/chat/conv-sync');
      await expect(page.locator('[data-window-key="conversation:conv-sync"]')).toBeVisible();
      await expect.poll(() => server.reads).toContain('conv-sync');
      await expect(badge('/chat')).toHaveCount(0, { timeout: 15_000 });
      await page.reload();
      await expect(badge('/')).toHaveCount(1);
      await expect(badge('/chat')).toHaveCount(0);
      // The Dashboard badge is the issues the dashboard lists (and unread notices), not chats: reading changes nothing there.
      await expect(badge('/')).toHaveCount(1);
    } finally { server.restore(); }
  });

  test('a reply that arrives while the window is open and focused never shows a dot, and is read', async ({ page }) => {
    test.skip(isPhoneViewport(page), 'a phone has no windows (see the phone case below)');
    const server = await seedReadState(page);
    try {
      await page.goto('/');
      const forge = page.getByTestId('workspace-dock-agent-agent-vela');
      await forge.click();
      await expect(page.locator('[data-window-key^="agent:"]')).toBeVisible();
      await expect.poll(() => server.reads.length).toBe(1);
      await watchDot(page, 'workspace-dock-agent-agent-vela');
      server.reply(FORGE);
      await expect.poll(() => server.reads.length).toBe(2);
      await page.waitForTimeout(500);
      expect(await dotWasSeen(page), 'no dot was drawn for the reply').toBe(false);
      await expect(unreadDot(forge)).toHaveCount(0);
    } finally { server.restore(); }
  });

  test('a reply that arrives while the window is minimised shows the dot and is not read', async ({ page }) => {
    test.skip(isPhoneViewport(page), 'a phone has no windows (see the phone case below)');
    const server = await seedReadState(page);
    try {
      await page.goto('/');
      const forge = page.getByTestId('workspace-dock-agent-agent-vela');
      await forge.click();
      const win = page.locator('[data-window-key^="agent:"]');
      await expect(win).toBeVisible();
      await expect.poll(() => server.reads.length).toBe(1);
      await forge.click();
      await expect(win).toHaveAttribute('data-minimized', 'true');
      server.reply(FORGE);
      await expect(unreadDot(forge)).toBeVisible();
      await page.waitForTimeout(500);
      expect(server.reads.length, 'a chat nobody sees is not read').toBe(1);
      // Opening it again reads it.
      await forge.click();
      await expect(win).toHaveAttribute('data-minimized', 'false');
      await expect.poll(() => server.reads.length).toBe(2);
      await expect(unreadDot(forge)).toHaveCount(0);
    } finally { server.restore(); }
  });

  test('a list read before the chat was read and answered after it does not bring the dot back', async ({ page }) => {
    test.skip(isPhoneViewport(page), 'a phone has no windows (see the phone case below)');
    const server = await seedReadState(page);
    server.echo = false;
    try {
      await page.goto('/');
      const forge = page.getByTestId('workspace-dock-agent-agent-vela');
      await expect(unreadDot(forge)).toBeVisible();
      // The next list still says unread, and its answer is slow.
      const before = structuredClone(directChats);
      let answer!: () => void;
      const slow = new Promise<void>((resolve) => { answer = resolve; });
      let asked = false;
      await page.route('**/api/v1/conversations/background-work**', async (route) => {
        asked = true;
        await slow;
        await route.fulfill({ json: {
          background_work: { items: [], active_count: 0, truncated: false, generated_at: new Date().toISOString() },
          background_work_changed: true,
          agent_direct_chats: before.map((chat) => ({ agent: agents.find((item) => item.agent_id === chat.agent_id), conversation: chat })),
        } });
      });
      server.socket!.send(JSON.stringify({ type: 'scope_invalidated', reason: 'sidebar_changed', revision: 'late' }));
      await expect.poll(() => asked).toBe(true);
      await forge.click();
      await expect.poll(() => server.reads).toContain(FORGE);
      const answered = page.waitForResponse('**/api/v1/conversations/background-work**');
      answer();
      await answered;
      await forge.click();
      await expect(page.locator('[data-window-key^="agent:"]')).toHaveAttribute('data-minimized', 'true');
      await page.waitForTimeout(500);
      await expect(unreadDot(forge)).toHaveCount(0);
    } finally { server.restore(); }
  });

  test('a chat kept in the dock and read on the chat page has no dot when the dashboard returns', async ({ page }) => {
    test.skip(isPhoneViewport(page), 'the dock is a desktop surface');
    const server = await seedReadState(page, ['conversation:conv-sync']);
    const sync = topics.find((chat) => chat.conversation_id === 'conv-sync')!;
    Object.assign(sync, { has_unread: true, last_message_at: minutesAgo(1) });
    try {
      await page.goto('/');
      const kept = page.getByTestId('workspace-dock-chat-conv-sync');
      const keptDot = kept.getByTestId('dock-tile-unread');
      await expect(keptDot).toBeVisible();
      const rail = (href: string) => page.locator(`nav a[href="${href}"]`).filter({ visible: true }).first();
      await rail('/chat').click();
      await expect(page).toHaveURL(/\/chat/);
      await page.evaluate(() => {
        const link = document.createElement('a');
        link.href = '/chat/conv-sync';
        document.body.append(link);
        link.click();
        link.remove();
      });
      await expect.poll(() => server.reads).toContain('conv-sync');
      await rail('/').click();
      await expect(kept).toBeVisible();
      await page.waitForTimeout(500);
      await expect(keptDot).toHaveCount(0);
    } finally { server.restore(); }
  });

  test('a read made on another device clears the dot here at once', async ({ page }) => {
    test.skip(isPhoneViewport(page), 'the dock is a desktop surface');
    const server = await seedReadState(page);
    try {
      await page.goto('/');
      const forge = page.getByTestId('workspace-dock-agent-agent-vela');
      // The chat was read here, then minimised; a reply leaves it unread on every device.
      await forge.click();
      const win = page.locator('[data-window-key^="agent:"]');
      await expect.poll(() => server.reads.length).toBe(1);
      await forge.click();
      await expect(win).toHaveAttribute('data-minimized', 'true');
      server.reply(FORGE);
      await expect(unreadDot(forge)).toBeVisible();
      // Another device reads it: the server tells this one, which clears without reading anything itself.
      const row = directChats.find((chat) => chat.conversation_id === FORGE)!;
      Object.assign(row, { has_unread: false, last_read_at: new Date().toISOString() });
      server.socket!.send(JSON.stringify({ type: 'conversation_updated', conversation_id: FORGE, has_unread: false, last_read_at: row.last_read_at, last_message_at: row.last_message_at }));
      await expect(unreadDot(forge)).toHaveCount(0);
      expect(server.reads.length).toBe(1);
    } finally { server.restore(); }
  });

  const setHidden = (page: Page, hidden: boolean) => page.evaluate((value) => {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => value });
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (value ? 'hidden' : 'visible') });
    document.dispatchEvent(new Event('visibilitychange'));
  }, hidden);

  test('on the chat page: a reply that arrived while the tab was hidden is read on return', async ({ page }) => {
    const server = await seedReadState(page);
    try {
      await page.goto('/chat/conv-sync');
      await expect.poll(() => server.reads).toContain('conv-sync');
      await page.waitForTimeout(500);
      const before = server.reads.length;
      await setHidden(page, true);
      server.reply('conv-sync');
      await page.waitForTimeout(500);
      expect(server.reads.length, 'a reply nobody sees is not read').toBe(before);
      await setHidden(page, false);
      await expect.poll(() => server.reads.length).toBeGreaterThan(before);
    } finally { server.restore(); }
  });

  test('on the chat page: a finished reply is read without waiting for its list row', async ({ page }) => {
    const server = await seedReadState(page);
    try {
      await page.goto('/chat/conv-sync');
      await expect.poll(() => server.reads).toContain('conv-sync');
      await page.waitForTimeout(500);
      const before = server.reads.length;
      const at = new Date().toISOString();
      server.socket!.send(JSON.stringify({ type: 'conversation_updated', conversation_id: 'conv-sync', has_active_turn: false, has_unread: true, last_message_at: at, updated_at: at }));
      await expect.poll(() => server.reads.length).toBeGreaterThan(before);
    } finally { server.restore(); }
  });

  test('on the chat page: a late row for a message the read already covered does not bring unread back', async ({ page }) => {
    const server = await seedReadState(page);
    server.echo = false;
    const row = topics.find((chat) => chat.conversation_id === 'conv-sync')!;
    try {
      await page.goto('/chat/conv-sync');
      await expect.poll(() => server.reads).toContain('conv-sync');
      await page.waitForTimeout(500);
      const before = server.reads.length;
      const covered = new Date(Date.parse(row.last_read_at!) - 5).toISOString();
      server.socket!.send(JSON.stringify({ type: 'sidebar_conversation_upsert', conversation_id: 'conv-sync', revision: '1',
        conversation: { ...row, has_unread: true, last_message_at: covered, last_read_at: minutesAgo(60) } }));
      await page.waitForTimeout(700);
      expect(server.reads.length).toBe(before);
    } finally { server.restore(); }
  });

  test('on the chat page: a read the server did not take is sent again on return', async ({ page }) => {
    const server = await seedReadState(page);
    let failed = 0;
    await page.route('**/api/v1/conversations/conv-sync/read', (route) => {
      failed += 1;
      return route.fulfill({ status: 503, json: { detail: 'unavailable' } });
    });
    try {
      await page.goto('/chat/conv-sync');
      await expect.poll(() => failed).toBeGreaterThan(0);
      await page.waitForTimeout(500);
      await page.unroute('**/api/v1/conversations/conv-sync/read');
      await setHidden(page, true);
      await setHidden(page, false);
      await expect.poll(() => server.reads).toContain('conv-sync');
    } finally { server.restore(); }
  });

  test('at 390: the chat page reads the chat, a reply on the dashboard shows the dot, and the read stays after a reload', async ({ page }) => {
    test.skip(!isPhoneViewport(page), 'a desktop opens chats as windows');
    const server = await seedReadState(page);
    try {
      await page.goto('/');
      const forge = page.getByTestId('dashboard-agent-avatar-agent-vela');
      await expect(unreadDot(forge)).toBeVisible();
      await forge.click();
      await expect(page).toHaveURL(new RegExp(`/chat/${FORGE}$`));
      await expect.poll(() => server.reads).toContain(FORGE);
      await page.getByTestId('chat-return').click();
      await expect(page).toHaveURL(/\/$/);
      await expect(forge).toBeVisible();
      await page.waitForTimeout(500);
      await expect(unreadDot(forge)).toHaveCount(0);
      // The chat is not in front: a reply is unread.
      server.reply(FORGE);
      await expect(unreadDot(forge)).toBeVisible();
      await page.reload();
      await expect(unreadDot(forge)).toBeVisible();
      // Read again, it stays read after a reload.
      await forge.click();
      await expect.poll(() => server.reads.length).toBe(2);
      await page.getByTestId('chat-return').click();
      await expect(page).toHaveURL(/\/$/);
      await page.reload();
      await expect(forge).toBeVisible();
      await page.waitForTimeout(500);
      await expect(unreadDot(forge)).toHaveCount(0);
    } finally { server.restore(); }
  });

  test('at 390: a reply that arrives while the chat page is open shows no dot and is read', async ({ page }) => {
    test.skip(!isPhoneViewport(page), 'a desktop opens chats as windows');
    const server = await seedReadState(page);
    try {
      await page.goto(`/chat/${FORGE}`);
      await expect.poll(() => server.reads).toContain(FORGE);
      await expect(page.getByRole('textbox', { name: /message/i })).toBeVisible({ timeout: 15_000 });
      const before = server.reads.length;
      await watchDot(page, 'phone-dock-bar');
      server.reply(FORGE);
      await expect.poll(() => server.reads.length).toBeGreaterThan(before);
      await page.waitForTimeout(500);
      expect(await dotWasSeen(page), 'no dot was drawn for the reply').toBe(false);
    } finally { server.restore(); }
  });
});
