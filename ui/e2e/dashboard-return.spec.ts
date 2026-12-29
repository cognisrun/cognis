import { expect, test, type Locator, type Page } from '@playwright/test';

import { installTaskCockpitFixture } from './task-cockpit-fixture';
import { DEFAULT_USER_PREFERENCES } from '../src/lib/user-preferences';

/**
 * Coming back to the dashboard from a chat on a phone (Back), and what the phone does with its rows:
 * the return paints at once from the last picture with no shift and no reorder jump, a notice the person
 * dismissed stays dismissed, rows swipe. Run at 390 wide (chromium-390). With DASHBOARD_RETURN_METRICS=<file>
 * the measured numbers are written there as JSON.
 */
test.use({ serviceWorkers: 'block' });
test.beforeEach(({}, info) => test.skip(info.project.name !== 'chromium-390', 'a phone flow'));

const LATENCY_MS = Number(process.env.DASHBOARD_RETURN_LATENCY_MS ?? 500);
// Slow reads make the first load slow too.
test.setTimeout(90_000);
const slow = { timeout: 20_000 };
const minutesAgo = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();
const initials = (name: string) => `data:image/svg+xml,${encodeURIComponent(
  `<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="64" fill="#6b4f3a"/><text x="32" y="42" font-size="30" text-anchor="middle" fill="#fff" font-family="sans-serif">${name[0]}</text></svg>`)}`;

const agents = ['Atlas', 'Forge', 'Vela', 'Iris'].map((name) => ({
  agent_id: `agent-${name.toLowerCase()}`, name, display_name: name, avatar_url: initials(name), status: 'active', agent_type: 'primary', profiles: [],
}));
const conversation = (id: string, title: string, agent: string, minutes: number, overrides: Record<string, unknown> = {}) => ({
  conversation_id: id, agent_id: `agent-${agent}`, title, title_source: 'manual', project_id: null, status: 'active',
  user_email: 'owner@cognis.test', context: { type: 'web', ref: null, platform_data: {}, memory_labels: {} },
  active_session_id: null, pending_notification_types: [], starred_at: null, has_unread: false, has_active_turn: false,
  last_read_at: null, last_message_at: minutesAgo(minutes), attention_actions: [], ...overrides,
});
const directChat = (agent: string, minutes: number) => conversation(`conv-main-${agent}`, agent, agent, minutes, {
  context: { type: 'web', ref: `web:agent_direct:owner@cognis.test:agent-${agent}`, platform_data: { kind: 'agent_direct' }, memory_labels: {} },
});
const appTile = (id: string, title: string, icon: string) => ({
  id, package_id: `pkg-${id}`, package_name: title, package_version: '1.0.0', title, status: 'active', status_detail: null,
  app: { icon: { name: icon }, accent: 'blue', category: 'work', entry: 'dashboard' }, icon_url: null,
  entry: { kind: 'deliverable', id: `dlv_${id.padEnd(32, '0').slice(0, 32)}`, title: null }, badge: null, updated_at: minutesAgo(100),
  health_status: 'ok', health_issue_count: 0, needs_owner_approval: false, project_id: null, owner_email: 'owner@cognis.test', owner_name: null, can_manage: true,
});
const limit = (used: number) => ({ used_percent: used, window_duration_mins: 300, resets_at: new Date(Date.now() + 90 * 60_000).toISOString() });
const monitor = (id: string, name: string, used: number) => ({
  provider_id: id, display_name: name, monitoring: { enabled: true, interval_minutes: 15, warning_percent: 20, critical_percent: 0 },
  health_status: 'healthy', health_detail: '', health_checked_at: minutesAgo(1), checked_at: minutesAgo(1),
  next_refresh_at: new Date(Date.now() + 14 * 60_000).toISOString(),
  usage: { provider_id: id, ok: true, source: 'api', usage_url: null, fetched_at: minutesAgo(1), plan_type: 'pro', primary: limit(used), secondary: null,
    credits: null, rate_limit_reached_type: null, allowed: true, limit_reached: false, additional_rate_limits: [] },
  error: null, alert_severity: null, stale: false,
});
const workItem = (id: string, title: string, state: string, overrides: Record<string, unknown> = {}) => ({
  id: `task:${id}`, kind: 'task', title, agent_id: 'agent-atlas', project_id: null, origin: { type: 'chat', id: 'conv-release', anchor: null },
  external: null, state, waiting: null, step: null, last_result: null, failure: null, open_url: `/tasks/${id}`, started_at: minutesAgo(12),
  updated_at: minutesAgo(10), actions: ['open', 'cancel'], ...overrides,
});

const SEVERITY_RANK: Record<string, number> = { critical: 0, warning: 1, info: 2 };

/** A dashboard API with latency, whose data a test changes between visits and whose dismissals persist. */
async function seed(page: Page, latency = 0) {
  await installTaskCockpitFixture(page, { dashboardWorkspaceWindows: false });
  const live = {
    // `conv-task-chat` is the conversation the cockpit fixture can open as a chat page.
    topics: [
      conversation('conv-task-chat', 'Release 0.26 — architect', 'forge', 5),
      conversation('conv-checkout', 'Checkout redesign', 'iris', 12),
      conversation('conv-sync', 'Sync protocol v3', 'vela', 90),
      conversation('conv-tiles', 'Renovation tile quotes', 'atlas', 240),
      conversation('conv-tax', 'Tax return questions', 'forge', 32 * 60),
      conversation('conv-trip', 'Trip planning: Lisbon in March', 'vela', 3 * 24 * 60),
    ],
    direct: [directChat('vela', 1), directChat('atlas', 3), directChat('forge', 9), directChat('iris', 50)],
    quota: 'warning' as 'warning' | 'critical',
    memoryDown: false,
    work: [
      workItem('t-ask', 'Hotfix branch question', 'waiting_for_you', {
        agent_id: 'agent-forge', actions: ['answer', 'open', 'cancel'],
        waiting: { kind: 'question', prompt: 'Which branch should the hotfix target?', options: ['main', 'release/0.26'], since: minutesAgo(8) },
      }),
      workItem('t-run', 'Checkout review', 'running', { agent_id: 'agent-forge', step: { name: 'Review', index: 1, count: 3 } }),
    ] as Array<Record<string, any>>,
    revision: 1,
    posts: [] as unknown[],
    dockPosts: [] as unknown[],
    reads: [] as string[],
  };
  const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
  preferences.display.dismissed_notices ??= {};
  preferences.display.theme = 'dark';
  preferences.display.theme_family = 'classic';
  preferences.display.dashboard_workspace_windows = false;
  await page.route('**/api/v1/user-preferences', (route) => route.fulfill({ json: preferences }));
  // The server keeps a person's dismissals and applies the same rule to its issues.
  await page.route('**/api/v1/user-preferences/dismissed-notices', (route) => {
    const body = route.request().postDataJSON() as { action: string; key: string; level: 'critical' | 'warning' | 'info'; until: string | null };
    live.posts.push(body);
    if (body.action === 'dismiss') preferences.display.dismissed_notices[body.key] = { level: body.level, until: body.until ?? null };
    else delete preferences.display.dismissed_notices[body.key];
    return route.fulfill({ json: preferences });
  });
  await page.route('**/api/v1/user-preferences/dock-pins', (route) => {
    const body = route.request().postDataJSON() as { action: 'pin' | 'unpin'; item: string };
    live.dockPosts.push(body);
    const rest = preferences.display.dock_pins.filter((pin: string) => pin !== body.item);
    preferences.display.dock_pins = body.action === 'pin' ? [...rest, body.item] : rest;
    return route.fulfill({ json: preferences });
  });
  await page.route('**/api/v1/conversations/*/read', (route) => {
    live.reads.push(route.request().url().split('/').slice(-2)[0]);
    return route.fulfill({ json: { ok: true } });
  });
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { email: 'owner@cognis.test', role: 'user', name: 'Owner' } }));
  await page.route('**/api/health**', (route) => route.fulfill({
    json: { status: 'ok', providers: live.memoryDown ? { memory: { status: 'unavailable' } } : {} },
  }));
  await page.route('**/api/v1/**', (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (route.request().method() !== 'GET') return route.fallback();
    const json = (body: unknown) => route.fulfill({ json: body });
    const all = [...live.topics, ...live.direct];
    if (path === '/api/v1/agents') return json({ items: agents, has_more: false, next_cursor: null });
    if (path === '/api/v1/tasks/board') {
      return json({ columns: { running: { items: [], groups: [], cursor: null, has_more: false, total_count: 0 } } });
    }
    if (path === '/api/v1/work-items') return json({ items: live.work, next_cursor: null, revision: live.revision });
    if (path === '/api/v1/conversations') {
      const items = url.searchParams.get('include_agent_direct') === 'true' ? all : live.topics;
      return json({ items, has_more: false, cursor: null });
    }
    if (path === '/api/v1/conversations/waiting') return json({ conversations: { items: [], has_more: false, cursor: null }, active_conversation_ids: [] });
    if (path === '/api/v1/schedules') return json([]);
    if (path === '/api/v1/projects') return json([]);
    if (path === '/api/v1/package-configurations') return json([appTile('pcfg_myday', 'My Day', 'sun'), appTile('pcfg_car', 'Car service', 'car')]);
    if (path === '/api/v1/provider-monitor') return json([monitor('claude', 'Claude', 78), monitor('codex', 'Codex', 23)]);
    if (path === '/api/v1/library/items') return json({ items: [], next_cursor: null });
    if (path === '/api/v1/dashboard/issues') {
      const issues = [
        { id: 'provider-monitor:claude', severity: live.quota, kind: 'provider_quota', title: 'Claude: low available quota',
          detail: 'Remaining usage is at or below the configured threshold.', resource: { type: 'llm_provider', id: 'claude', label: 'Claude' },
          observed_at: null, action_url: '/settings?tab=providers', action_label: 'Provider' },
      ].filter((issue) => {
        const entry = preferences.display.dismissed_notices[`${issue.kind}:${issue.id}`];
        return !entry || (entry.until !== null && Date.parse(entry.until) <= Date.now()) || SEVERITY_RANK[issue.severity] < SEVERITY_RANK[entry.level];
      });
      return json({ generated_at: minutesAgo(0), summary: { total: issues.length, critical: 0, warning: issues.length, info: 0, truncated: false }, issues });
    }
    if (path === '/api/v1/conversations/background-work') {
      return json({
        background_work: { items: [], active_count: 0, truncated: false, generated_at: new Date().toISOString() },
        background_work_changed: true,
        agent_direct_chats: live.direct.map((chat) => ({ agent: agents.find((item) => item.agent_id === chat.agent_id), conversation: chat })),
      });
    }
    const detail = /^\/api\/v1\/conversations\/([^/]+)$/.exec(path);
    const known = detail && all.find((item) => item.conversation_id === detail[1]);
    if (known) return json(known);
    return route.fallback();
  });
  // Every read of the dashboard takes a moment, like a real connection.
  await page.route('**/api/v1/**', async (route) => {
    // The agents' direct chats (what orders the agents) are the slowest read, as on a real connection.
    const lag = route.request().url().includes('/conversations/background-work') ? latency * 4 : latency;
    if (lag && route.request().method() === 'GET') await new Promise((resolve) => setTimeout(resolve, lag));
    await route.fallback();
  });
  // Back from the chat: when it started, when every section was on screen, what moved meanwhile.
  await page.addInitScript(() => {
    const w = window as unknown as Record<string, any>;
    w.__shift = 0;
    w.__shifts = [] as unknown[];
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries() as unknown as Array<{ value: number; hadRecentInput: boolean; startTime: number; sources?: Array<{ node: Element | null }> }>) {
        if (entry.hadRecentInput) continue;
        w.__shift += entry.value;
        w.__shifts.push({
          value: entry.value, at: Math.round(entry.startTime),
          nodes: (entry.sources ?? []).map((source) => {
            const node = source.node as HTMLElement | null;
            return node?.closest?.('[data-testid]')?.getAttribute('data-testid')
              ?? `${node?.nodeName}.${String(node?.getAttribute?.('class') ?? '').slice(0, 70)}`;
          }),
        });
      }
    }).observe({ type: 'layout-shift', buffered: false });
    const ids = (selector: string) => [...document.querySelectorAll(selector)].map((node) => node.getAttribute('data-testid'));
    const complete = () => {
      const visible = (selector: string) => {
        const node = document.querySelector(selector);
        return node !== null && getComputedStyle(node).visibility !== 'hidden';
      };
      return document.querySelectorAll('[data-testid^="dashboard-conversation-row-"]').length >= 5
        && document.querySelectorAll('[data-testid^="dashboard-agent-avatar-"]').length === 4
        && document.querySelectorAll('[data-testid="dashboard-usage-provider"]').length >= 2
        && document.querySelectorAll('[data-testid="app-tile"]').length === 2
        && visible('[data-testid="dashboard-conversations-section"]') && visible('[data-testid="dashboard-providers"]')
        && document.querySelector('[data-testid="dashboard-needs-you"]') !== null;
    };
    window.addEventListener('popstate', () => {
      const state = { at: performance.now(), painted: null as number | null, orders: [] as Array<{ t: number; agents: unknown; rows: unknown }>, shiftAtStart: w.__shift };
      w.__back = state;
      let last = '';
      const tick = () => {
        if (w.__back !== state) return;
        const now = performance.now();
        if (state.painted === null && complete()) requestAnimationFrame(() => { state.painted ??= performance.now(); });
        const snapshot = { agents: ids('[data-testid^="dashboard-agent-avatar-"]'), rows: ids('[data-testid^="dashboard-conversation-row-"]') };
        const key = JSON.stringify(snapshot);
        if (key !== last) { last = key; state.orders.push({ t: now - state.at, ...snapshot }); }
        if (now - state.at < 4000) requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    });
  });
  return live;
}

async function swipe(row: Locator, dx: number): Promise<void> {
  const face = row.getByTestId('swipe-row').first().locator('.face').first();
  const box = (await face.boundingBox())!;
  await face.evaluate((node, { x, y, dx }) => {
    const fire = (type: string, clientX: number) => node.dispatchEvent(new PointerEvent(type, {
      pointerId: 7, pointerType: 'touch', clientX, clientY: y, bubbles: true, cancelable: true,
    }));
    fire('pointerdown', x);
    fire('pointermove', x + dx / 2);
    fire('pointermove', x + dx);
    fire('pointerup', x + dx);
  }, { x: box.x + box.width / 2, y: box.y + box.height / 2, dx });
}

const backState = (page: Page) => page.evaluate(() => (window as unknown as Record<string, any>).__back);

test('back from a chat repaints the dashboard at once, with no layout shift and no reorder jump', async ({ page }, info) => {
  const live = await seed(page, LATENCY_MS);
  await page.goto('/');
  const recent = page.getByRole('region', { name: 'Recent conversations' });
  await expect(recent.getByTestId('dashboard-conversation-row-conv-task-chat')).toBeVisible(slow);
  await expect(page.getByTestId('dashboard-agent-avatar-agent-vela')).toBeVisible(slow);
  await expect(page.getByTestId('dashboard-usage-provider')).toHaveCount(2, slow);
  // The agents settle in the order of their last message once their direct chats have answered (the slowest read).
  await expect.poll(async () => (await page.getByRole('navigation', { name: 'Agents' }).getByRole('button').first().getAttribute('data-testid')), { timeout: 30_000 }).toBe('dashboard-agent-avatar-agent-vela');
  await page.waitForTimeout(2_000);
  const firstAgents = await page.getByRole('navigation', { name: 'Agents' }).getByRole('button').evaluateAll((nodes) => nodes.map((n) => n.getAttribute('data-testid')));
  const firstRows = await recent.getByRole('listitem').evaluateAll((nodes) => nodes.map((n) => n.getAttribute('data-testid')));

  await recent.getByTestId('dashboard-conversation-row-conv-task-chat').click();
  await expect(page).toHaveURL(/\/chat\/conv-task-chat/);
  await page.waitForTimeout(600);

  // While the person was in the chat the server's order changed: Forge spoke last, and tile quotes moved up.
  live.direct = [directChat('forge', 0), directChat('vela', 4), directChat('atlas', 6), directChat('iris', 50)];
  live.topics = [live.topics[0], conversation('conv-tiles', 'Renovation tile quotes', 'atlas', 2), ...live.topics.filter((item) => !['conv-task-chat', 'conv-tiles'].includes(item.conversation_id))];

  await page.goBack();
  await expect(page).toHaveURL(/\/$/);
  await expect.poll(async () => (await backState(page))?.painted ?? null, { timeout: 10_000 }).not.toBeNull();
  const afterPaint = await backState(page);
  const paintMs = afterPaint.painted - afterPaint.at;
  // Every read has answered (the direct chats last) and the held order is due a moment later.
  await page.waitForTimeout(4 * LATENCY_MS + 1_500 + 1_200);
  const done = await backState(page);
  const allShifts = await page.evaluate(() => (window as unknown as Record<string, any>).__shifts) as Array<{ value: number; at: number; nodes: string[] }>;
  const afterBack = allShifts.filter((entry) => entry.at >= done.at);
  // The app shell (header, content frame) changes between the chat and the dashboard whatever the dashboard does.
  const dashboardShift = afterBack.filter((entry) => entry.nodes.some((node) => /^(dashboard-|control-center|app-tile)/.test(node)))
    .reduce((sum, entry) => sum + entry.value, 0);
  const shift = afterBack.reduce((sum, entry) => sum + entry.value, 0);
  // What was on screen, ignoring the moment before the lists existed; until a held order may be taken.
  const shown = done.orders.filter((entry: { agents: unknown[]; rows: unknown[] }) => entry.agents.length > 0 && entry.rows.length > 0);
  // Each list holds its order for 1.5 s after the read that changes it answers (the conversations after LATENCY_MS,
  // the agents' direct chats, which order the agents, after four times that).
  const early = shown.filter((entry: { t: number }) => entry.t < 4 * LATENCY_MS + 1_400);
  const earlyAgentOrders = new Set(early.map((entry: { agents: unknown }) => JSON.stringify(entry.agents)));
  const earlyRowOrders = new Set(shown.filter((entry: { t: number }) => entry.t < LATENCY_MS + 1_400)
    .map((entry: { rows: unknown }) => JSON.stringify(entry.rows)));
  const finalAgents = shown[shown.length - 1].agents;

  const shifts = afterBack;
  const metrics = { shifts, early: early.map((entry: { t: number; agents: unknown[]; rows: unknown[] }) => ({ t: Math.round(entry.t), agents: entry.agents.length, rows: entry.rows })), paintMs: Math.round(paintMs * 10) / 10, layoutShift: Math.round(shift * 10000) / 10000, dashboardShift: Math.round(dashboardShift * 10000) / 10000,
    earlyAgentOrders: earlyAgentOrders.size, earlyRowOrders: earlyRowOrders.size, orderChanges: shown.length - 1, firstListsMs: Math.round(shown[0].t), latencyMs: LATENCY_MS };
  console.log(`DASHBOARD_RETURN_METRICS ${JSON.stringify(metrics)}`);
  if (process.env.DASHBOARD_RETURN_METRICS) {
    const { writeFileSync } = await import('node:fs');
    writeFileSync(process.env.DASHBOARD_RETURN_METRICS, JSON.stringify(metrics, null, 2));
  }
  if (process.env.DASHBOARD_RETURN_SHOT) await page.screenshot({ path: process.env.DASHBOARD_RETURN_SHOT });
  await info.attach('metrics', { body: JSON.stringify(metrics), contentType: 'application/json' });

  // Every read takes LATENCY_MS here, so a paint in under half of that cannot be waiting for the network.
  if (!process.env.DASHBOARD_RETURN_REPORT) expect(paintMs, 'tap Back to a fully painted dashboard').toBeLessThan(LATENCY_MS / 2);
  expect(dashboardShift, 'layout shift of the dashboard after Back').toBe(0);
  // The picture of the last visit is what appears first, and it does not reorder under the person's eyes.
  expect([...earlyAgentOrders]).toEqual([JSON.stringify(firstAgents)]);
  expect([...earlyRowOrders]).toEqual([JSON.stringify(firstRows)]);
  // Once nobody is using the list, the server's order is taken.
  expect(finalAgents[0]).toBe('dashboard-agent-avatar-agent-forge');
});

test('a dismissed quota notice stays dismissed after a reload and returns when it gets worse', async ({ page }) => {
  const live = await seed(page);
  await page.goto('/');
  const needsYou = page.getByRole('region', { name: 'Needs you' });
  const notice = needsYou.getByTestId('dashboard-issue-provider-monitor:claude');
  await expect(notice).toContainText('low available quota');
  await needsYou.getByTestId('dashboard-issue-dismiss-provider-monitor:claude').click();
  await expect(notice).toHaveCount(0);
  expect(live.posts).toEqual([{ action: 'dismiss', key: 'provider_quota:provider-monitor:claude', level: 'warning', until: null }]);
  await expect(page.getByText('Dismissed Claude: low available quota')).toBeVisible();

  await page.reload();
  await expect(page.getByTestId('dashboard-providers')).toBeVisible();
  await expect(page.getByTestId('dashboard-issue-provider-monitor:claude')).toHaveCount(0);

  live.quota = 'critical';
  await page.reload();
  await expect(page.getByTestId('dashboard-issue-provider-monitor:claude')).toContainText('low available quota');
});

test('a notice only the page computes dismisses by swipe, stays dismissed, and returns with its next incident', async ({ page }) => {
  const live = await seed(page);
  live.memoryDown = true;
  await page.goto('/');
  const row = page.getByTestId('dashboard-issue-provider-memory');
  await expect(row).toContainText('Mnemory unavailable');
  await swipe(row, -150);
  await expect(row).toHaveCount(0);
  expect(live.posts).toEqual([{ action: 'dismiss', key: 'provider_unavailable:provider-memory', level: 'warning', until: null }]);

  // Still down after a reload: still dismissed.
  await page.reload();
  await expect(page.getByTestId('dashboard-providers')).toBeVisible();
  await expect(page.getByTestId('dashboard-issue-provider-memory')).toHaveCount(0);

  // It recovers; the dismissal is forgotten, so the next outage shows.
  live.memoryDown = false;
  await page.reload();
  await expect.poll(() => live.posts.map((post) => (post as { action: string }).action)).toEqual(['dismiss', 'restore']);
  live.memoryDown = true;
  await page.reload();
  await expect(page.getByTestId('dashboard-issue-provider-memory')).toBeVisible();
});

test('swiping a notice dismisses it and Undo brings it back', async ({ page }) => {
  const live = await seed(page);
  await page.goto('/');
  const row = page.getByTestId('dashboard-issue-provider-monitor:claude');
  await expect(row).toBeVisible();
  await swipe(row, -150);
  await expect(row).toHaveCount(0);
  await page.getByRole('button', { name: 'Undo' }).click();
  await expect(page.getByTestId('dashboard-issue-provider-monitor:claude')).toBeVisible();
  expect(live.posts.map((post) => (post as { action: string }).action)).toEqual(['dismiss', 'restore']);
});

test('a row that waits for you snoozes from a left swipe, and Undo brings it back', async ({ page }) => {
  const live = await seed(page);
  await page.goto('/');
  const row = page.getByTestId('dashboard-needs-you-work:task:t-ask');
  await expect(row).toBeVisible();
  await swipe(row, -150);
  await page.getByTestId('row-menu-hour').click();
  await expect(row).toHaveCount(0);
  await expect.poll(() => live.posts.length).toBe(1);
  const [post] = live.posts as Array<{ key: string; until: string }>;
  expect(post.key).toBe('work:task:t-ask');
  const hour = Date.parse(post.until) - Date.now();
  expect(hour).toBeGreaterThan(55 * 60_000);
  expect(hour).toBeLessThanOrEqual(66 * 60_000);
  await page.getByRole('button', { name: 'Undo' }).click();
  await expect(page.getByTestId('dashboard-needs-you-work:task:t-ask')).toBeVisible();
});

test('a work row names its kind, opens on tap, and keeps Cancel behind a left swipe that asks first', async ({ page }) => {
  await seed(page);
  const cancelled: string[] = [];
  await page.route('**/api/v1/work-items/*/cancel', (route) => { cancelled.push(route.request().url()); return route.fulfill({ json: workItem('t-run', 'Checkout review', 'cancelled') }); });
  await page.goto('/');
  await page.getByTestId('dashboard-work-strip').click();
  const row = page.getByTestId('dashboard-task-row-task:t-run');
  await expect(row.getByTestId('work-kind')).toHaveText('· Task');
  // The row is the action: no inline Open or Cancel, and a right swipe does nothing.
  await expect(row.getByRole('button', { name: /^(Open|Cancel)$/ })).toHaveCount(0);
  await swipe(row, 150);
  await expect(page).toHaveURL(/\/$/);

  await swipe(row, -150);
  // Open full page and Cancel apply (a phone opens work in a modal); only Cancel is destructive.
  const sheet = page.getByTestId('row-menu');
  await expect(sheet.getByRole('button', { name: 'Open full page' })).toBeVisible();
  await expect(sheet.getByRole('button', { name: 'Retry' })).toHaveCount(0);
  await sheet.getByRole('button', { name: 'Cancel…' }).click();
  const confirm = page.getByRole('alertdialog').or(page.getByRole('dialog')).filter({ hasText: 'Cancel this work?' });
  await expect(confirm).toBeVisible();
  expect(cancelled).toEqual([]);
  await confirm.getByRole('button', { name: 'Cancel work' }).click();
  await expect.poll(() => cancelled.length).toBe(1);
});

test('tapping a work row opens the work', async ({ page }) => {
  await seed(page);
  await page.goto('/');
  await page.getByTestId('dashboard-work-strip').click();
  await page.getByTestId('dashboard-task-row-task:t-run').getByRole('button', { name: 'Checkout review' }).click();
  // A phone has no windows: the task is its own page, in the dashboard's context with the dock bar under it.
  await expect(page).toHaveURL(/\/tasks\/t-run$/);
  await expect(page.getByTestId('phone-dock-bar')).toBeVisible();
});

test('a read conversation is kept in the dock straight from a left swipe, and Undo takes it out', async ({ page }) => {
  const live = await seed(page);
  await page.goto('/');
  const row = page.getByTestId('dashboard-conversation-row-conv-sync');
  await expect(row).toBeVisible();
  await swipe(row, -150);
  // One applicable action: no sheet, the action runs and the undo bar says what happened.
  await expect(page.getByTestId('row-menu')).toHaveCount(0);
  await expect(page.getByText('Kept Sync protocol v3 in the dock')).toBeVisible();
  // The chat is kept, not its agent; its row says so.
  expect(live.dockPosts).toEqual([{ action: 'pin', item: 'conversation:conv-sync' }]);
  await expect(row.getByText('Pinned')).toBeVisible();
  await page.getByRole('button', { name: 'Undo' }).click();
  await expect.poll(() => live.dockPosts).toEqual([{ action: 'pin', item: 'conversation:conv-sync' }, { action: 'unpin', item: 'conversation:conv-sync' }]);
  await expect(row.getByText('Pinned')).toHaveCount(0);

  // The row is the way in: tapping it opens the chat, and there is no swipe-right Open.
  await swipe(row, 150);
  await expect(page).toHaveURL(/\/$/);
  await row.getByRole('button').first().click();
  await expect(page).toHaveURL(/\/chat\/conv-sync/);
});

test('an unread conversation offers Keep in Dock and Mark as read in a sheet that can be cancelled', async ({ page }) => {
  const live = await seed(page);
  live.topics.find((item) => item.conversation_id === 'conv-tiles')!.has_unread = true;
  await page.goto('/');
  const row = page.getByTestId('dashboard-conversation-row-conv-tiles');
  await expect(row).toBeVisible();
  await swipe(row, -150);
  const sheet = page.getByTestId('row-menu');
  await expect(sheet.getByRole('button', { name: 'Keep in Dock' })).toBeVisible();
  await expect(sheet.getByRole('button', { name: 'Mark as read' })).toBeVisible();
  await expect(page.getByTestId('row-menu-subtitle')).toHaveText('Renovation tile quotes');
  await sheet.getByRole('button', { name: 'Cancel' }).click();
  await expect(sheet).toHaveCount(0);
  expect(live.dockPosts).toEqual([]);
  expect(live.reads).toEqual([]);

  await swipe(row, -150);
  await page.getByRole('button', { name: 'Mark as read' }).click();
  await expect.poll(() => live.reads).toEqual(['conv-tiles']);
  expect(live.dockPosts).toEqual([]);
});
