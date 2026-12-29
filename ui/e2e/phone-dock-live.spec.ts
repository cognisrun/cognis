import { expect, test, type Page, type WebSocketRoute } from '@playwright/test';

import { setup } from './ios-fixture';
import { newWorkspaceWindow, serializeWorkspaceWindows } from '../src/lib/dashboard/workspace';

/**
 * The phone's dock bar keeps its tiles current on every page of the dashboard's context: what the dashboard knew when it
 * went off screen is only the start. Running turns, unread replies and requests that wait for the person arrive as the
 * socket's conversation events and move the tiles of the open items, the one on screen included. Tasks and schedules
 * follow the work store, which refetches when the socket announces new work.
 */
test.use({ serviceWorkers: 'block' });

const bar = (page: Page) => page.getByTestId('phone-dock-bar');
const tile = (page: Page, id: string) => bar(page).locator(`[data-workspace-switcher-key="conversation:${id}"]`);
const taskTile = (page: Page) => bar(page).locator('[data-workspace-switcher-key="task:task-stage39-cockpit"]');
const OTHER = 'conv-task-chat-b';
const CURRENT = 'conv-task-chat';
const TASK = 'task-stage39-cockpit';

const taskWork = (state: string) => ({
  id: `task:${TASK}`, kind: 'task', title: 'Cockpit task', agent_id: null, project_id: null,
  origin: { type: 'chat', id: CURRENT, anchor: null }, external: null, state, waiting: null, step: null,
  last_result: null, failure: null, open_url: `/tasks/${TASK}`, started_at: null, updated_at: new Date().toISOString(), actions: ['open'],
});

interface Live {
  send: (frame: Record<string, unknown>) => void;
  /** What the work store reads next, announced to the page as a new Work revision. */
  setWork: (items: unknown[]) => void;
}

async function openChatWithAnotherOpen(page: Page): Promise<Live> {
  let socket: WebSocketRoute | null = null;
  let work: unknown[] = [];
  let revision = 1;
  const send = (frame: Record<string, unknown>) => socket!.send(JSON.stringify(frame));
  await setup(page, async (target) => {
    await target.routeWebSocket('**/api/ws', (route) => {
      socket = route;
      route.send(JSON.stringify({ type: 'authenticated' }));
      route.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') route.send(JSON.stringify({ type: 'pong' })); });
    });
    await target.route('**/api/v1/work-items**', (route) => (new URL(route.request().url()).pathname === '/api/v1/work-items'
      ? route.fulfill({ json: { items: work, next_cursor: null, revision } }) : route.fallback()));
  });
  const rect = { x: 0, y: 0, width: 600, height: 600 };
  const chat = { ...newWorkspaceWindow({ kind: 'conversation', entityId: OTHER, title: 'Release notes', canonicalHref: `/chat/${OTHER}` }, rect, 2, 2), minimized: true };
  const task = serializeWorkspaceWindows([
    { ...newWorkspaceWindow({ kind: 'task', entityId: TASK, title: 'Cockpit task', canonicalHref: `/tasks/${TASK}` }, rect, 1, 1), minimized: true },
  ]);
  await page.evaluate(([retained, windows]) => {
    localStorage.setItem('cognis.conversation-workspace.v2:owner%40cognis.test', retained);
    localStorage.setItem('cognis.dashboard.workspace.v1:owner%40cognis.test', windows);
  }, [JSON.stringify({ version: 2, entries: [{ window: chat, layouts: {}, projectId: null }], migrated: [] }), task]);
  await page.goto('/');
  await page.getByTestId(`dashboard-conversation-row-${CURRENT}`).click();
  await expect(page).toHaveURL(new RegExp(`/chat/${CURRENT}$`));
  await expect(tile(page, OTHER)).toBeVisible();
  await expect(tile(page, CURRENT)).toBeVisible();
  await expect(taskTile(page)).toBeVisible();
  return {
    send,
    setWork: (items) => { work = items; revision += 1; send({ type: 'work_invalidated', revision }); },
  };
}

const update = (id: string, fields: Record<string, unknown>) => ({ type: 'conversation_updated', conversation_id: id, ...fields });

for (const [name, id] of [['another open chat', OTHER], ['the chat on screen', CURRENT]] as const) {
  test(`${name}: a running turn shows its ring and the end of the turn removes it`, async ({ page }) => {
    const { send } = await openChatWithAnotherOpen(page);
    await expect(tile(page, id).getByTestId('dock-tile-orbit')).toHaveCount(0);
    send(update(id, { has_active_turn: true }));
    await expect(tile(page, id).getByTestId('dock-tile-orbit')).toBeVisible();
    send(update(id, { has_active_turn: false }));
    await expect(tile(page, id).getByTestId('dock-tile-orbit')).toHaveCount(0);
  });
}

test('an unread reply in another open chat shows its dot until the chat is read', async ({ page }) => {
  const { send } = await openChatWithAnotherOpen(page);
  await expect(tile(page, OTHER).getByTestId('dock-tile-unread')).toHaveCount(0);
  send(update(OTHER, { has_unread: true }));
  await expect(tile(page, OTHER).getByTestId('dock-tile-unread')).toBeVisible();
  // Opening the chat reads it: the server reports it as read.
  send(update(OTHER, { has_unread: false }));
  await expect(tile(page, OTHER).getByTestId('dock-tile-unread')).toHaveCount(0);
});

test('an approval requested in another open chat shows its attention marker', async ({ page }) => {
  const { send } = await openChatWithAnotherOpen(page);
  await expect(tile(page, OTHER).getByTestId('dock-tile-attention')).toHaveCount(0);
  send(update(OTHER, { pending_notification_types: ['workflow_gate'] }));
  await expect(tile(page, OTHER).getByTestId('dock-tile-attention')).toBeVisible();
  send(update(OTHER, { pending_notification_types: [] }));
  await expect(tile(page, OTHER).getByTestId('dock-tile-attention')).toHaveCount(0);
});

test('an open task follows the work store: failed, running, waiting, then quiet when it leaves the list', async ({ page }) => {
  const { setWork } = await openChatWithAnotherOpen(page);
  setWork([taskWork('failed')]);
  await expect(taskTile(page).getByTestId('dock-tile-error')).toBeVisible();
  await expect(taskTile(page).getByTestId('dock-tile-orbit')).toHaveCount(0);
  setWork([taskWork('running')]);
  await expect(taskTile(page).getByTestId('dock-tile-orbit')).toBeVisible();
  await expect(taskTile(page).getByTestId('dock-tile-error')).toHaveCount(0);
  setWork([taskWork('waiting_for_you')]);
  await expect(taskTile(page).getByTestId('dock-tile-attention')).toBeVisible();
  setWork([]);
  await expect(taskTile(page).getByTestId('dock-tile-attention')).toHaveCount(0);
  await expect(taskTile(page).getByTestId('dock-tile-orbit')).toHaveCount(0);
});
