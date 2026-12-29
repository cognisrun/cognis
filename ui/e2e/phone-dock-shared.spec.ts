import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test';

import { DEFAULT_USER_PREFERENCES } from '../src/lib/user-preferences';
import { agent, setup } from './ios-fixture';
import { taskChatConversation } from './task-cockpit-fixture';

/**
 * The dock's open items are one list per person, the same on every device: two browser contexts are two devices of one
 * person over one fake server. A change made on one reaches the other as the server's `dock_open_items_changed` frame,
 * after which it reads the list again. Window layout stays on each device.
 */
test.use({ serviceWorkers: 'block' });

interface Item { item: string; kind: string; id: string; opened_at: string; last_active_at: string; title: string | null; agent_id: string | null; main_chat: boolean }

const nova = { ...agent, agent_id: 'agent-nova', name: 'Nova', display_name: 'Nova' };
// Nova's main chat (not pinned, not kept in the dock): the conversation her tile, the drawer and a notification open.
const novaMain = {
  ...taskChatConversation, conversation_id: 'conv-task-chat-b', agent_id: 'agent-nova', title: null, active_session_id: 'sess-task-chat-b',
  context: { type: 'web', ref: 'web:agent_direct:owner@cognis.test:agent-nova', platform_data: { kind: 'agent_direct' }, memory_labels: {} },
};
// What the server knows of the items it lists.
const KNOWN: Record<string, Pick<Item, 'title' | 'agent_id' | 'main_chat'>> = {
  'conversation:conv-task-chat': { title: 'Release safety review', agent_id: 'agent-stage39', main_chat: false },
  'conversation:conv-task-chat-b': { title: null, agent_id: 'agent-nova', main_chat: true },
};

/** The server's shared list, the API over it and the socket that tells every device of a change. */
class SharedServer {
  items: Item[] = [];
  private revision = 0;
  private readonly sockets = new Set<(event: object) => void>();
  private clock = 0;

  constructor(private readonly known = KNOWN) {}

  async attach(page: Page): Promise<void> {
    await page.routeWebSocket('**/api/ws', (socket) => {
      const push = (event: object) => { try { socket.send(JSON.stringify(event)); } catch { this.sockets.delete(push); } };
      this.sockets.add(push);
      push({ type: 'authenticated' });
      socket.onMessage((message) => { if (JSON.parse(String(message)).type === 'ping') push({ type: 'pong' }); });
      socket.onClose(() => this.sockets.delete(push));
    });
    await page.route('**/api/v1/user-preferences/dock-open-items**', async (route) => {
      if (route.request().method() === 'GET') return route.fulfill({ json: { project_id: null, revision: this.revision, items: this.items } });
      const { action, item } = route.request().postDataJSON() as { action: string; item: string };
      const existing = this.items.find((entry) => entry.item === item);
      const at = new Date(Date.UTC(2026, 11, 23, 10, 0, ++this.clock)).toISOString();
      if (action === 'close') this.items = this.items.filter((entry) => entry !== existing);
      else if (action === 'open' || existing) {
        const [kind, ...id] = item.split(':');
        const next = existing ? { ...existing, last_active_at: at }
          : { item, kind, id: id.join(':'), opened_at: at, last_active_at: at, ...(this.known[item] ?? { title: null, agent_id: null, main_chat: false }) };
        this.items = [next, ...this.items.filter((entry) => entry !== existing)];
      }
      const changed = action === 'open' || !!existing;
      if (changed) this.revision += 1;
      await route.fulfill({ json: { project_id: null, revision: this.revision, items: this.items } });
      if (changed) for (const push of [...this.sockets]) push({ type: 'dock_open_items_changed' });
    });
  }
}

const bar = (page: Page) => page.getByTestId('phone-dock-bar');
const barItem = (page: Page, key: string) => bar(page).locator(`[data-dock-window-key="${key}"]`);
const novaAvatar = (page: Page) => barItem(page, 'conversation:conv-task-chat-b').and(page.locator('[data-dock-kind="agent"]'));

/** Answers a conversation's own read with `conversation`. */
async function conversationRead(page: Page, conversation: { conversation_id: string }): Promise<void> {
  await page.route((url) => url.pathname === `/api/v1/conversations/${conversation.conversation_id}`, (route) => (
    route.request().method() === 'GET' ? route.fulfill({ json: conversation }) : route.fallback()));
}

async function withNova(page: Page): Promise<void> {
  await page.route('**/api/v1/agents?**', (route) => route.fulfill({ json: { items: [agent, nova], has_more: false, next_cursor: null } }));
  await page.route('**/api/v1/conversations/resolve', (route) => route.fulfill({ json: novaMain }));
  await conversationRead(page, novaMain);
}

// A managed conversation the agent of the dashboard's chat runs: a child of that chat.
const child = {
  ...taskChatConversation, conversation_id: 'conv-task-chat-b', active_session_id: 'sess-task-chat-b', title: 'F4: rotate the keys',
  managed_agent: {
    channel: 'agent_work', kind: 'agent', link_id: 'mconv_child', controller_agent_id: taskChatConversation.agent_id,
    controller_conversation_id: 'conv-task-chat', conversation_state: 'open', turn_state: 'idle',
  },
  root_controller_conversation_id: 'conv-task-chat',
};
const CHILD_KNOWN = { ...KNOWN, 'conversation:conv-task-chat-b': { title: child.title, agent_id: child.agent_id, main_chat: false } };

async function device(
  browser: Browser, server: SharedServer, size: 'phone' | 'desktop', routes: (page: Page) => Promise<void> = withNova,
): Promise<{ context: BrowserContext; page: Page }> {
  const context = await browser.newContext(size === 'phone'
    ? { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, serviceWorkers: 'block' }
    : { viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
  const page = await context.newPage();
  await setup(page, async (current) => {
    await routes(current);
    await server.attach(current);
    // Dashboard windows are an account setting, so both devices of the person have them.
    const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
    preferences.display.dashboard_workspace_windows = true;
    await current.route('**/api/v1/user-preferences', (route) => route.fulfill({ json: preferences }));
  });
  return { context, page };
}

test('a chat opened on one device shows on the other, a close there closes it here, and each keeps its own layout', async ({ browser }) => {
  const server = new SharedServer();
  const desktop = await device(browser, server, 'desktop');
  const phone = await device(browser, server, 'phone');
  try {
    // Device A, a desktop: the chat opens as a window.
    await desktop.page.getByTestId('dashboard-conversation-row-conv-task-chat').click();
    const window = desktop.page.getByTestId('workspace-window-conversation:conv-task-chat');
    await expect(window).toBeVisible();
    await expect.poll(() => server.items.map((item) => item.item)).toEqual(['conversation:conv-task-chat']);
    // The window's own geometry, not its drawn box: an opening window is drawn scaled while it animates.
    const geometry = () => window.evaluate((node: HTMLElement) => [node.offsetLeft, node.offsetTop, node.offsetWidth, node.offsetHeight]);
    const placed = await geometry();

    // Device B, a phone on its dashboard: the chat arrives in the bar.
    await expect(barItem(phone.page, 'conversation:conv-task-chat')).toBeVisible();
    // The phone opens Nova's main chat; on the desktop it arrives minimized, and the window there keeps its place.
    await phone.page.getByTestId('dashboard-agent-avatar-agent-nova').click();
    await expect(phone.page).toHaveURL(/\/chat\/conv-task-chat-b$/);
    await expect(novaAvatar(phone.page)).toBeVisible();
    await expect(desktop.page.getByTestId('workspace-dock-item-conversation:conv-task-chat-b')).toHaveAttribute('data-minimized', 'true');
    // A minimized window stays mounted, hidden: nothing pops over the work on screen.
    await expect(desktop.page.getByTestId('workspace-window-conversation:conv-task-chat-b')).toBeHidden();
    expect(await geometry()).toEqual(placed);

    // Closed on the phone, the chat leaves the desktop too.
    await barItem(phone.page, 'conversation:conv-task-chat').dispatchEvent('contextmenu');
    await phone.page.getByTestId('workspace-dock-menu').getByRole('menuitem', { name: 'Close' }).click();
    await expect(barItem(phone.page, 'conversation:conv-task-chat')).toHaveCount(0);
    await expect(window).toHaveCount(0);
    expect(server.items.map((item) => item.item)).toEqual(['conversation:conv-task-chat-b']);
  } finally {
    await desktop.context.close();
    await phone.context.close();
  }
});

for (const entry of ['agents strip', 'drawer', 'notification'] as const) {
  test(`an unpinned agent's main chat opened from the ${entry} is its avatar in the bar, after a reload and on the other device`, async ({ browser }) => {
    const server = new SharedServer();
    const phone = await device(browser, server, 'phone');
    const other = await device(browser, server, 'phone');
    try {
      const { page } = phone;
      await page.getByTestId('dashboard-conversation-row-conv-task-chat').click();
      await expect(barItem(page, 'conversation:conv-task-chat')).toBeVisible();
      // Back from the background: the chat page paints from its cache while the network still fails its reads.
      let failures = 0;
      await page.route((url) => url.pathname === `/api/v1/conversations/${novaMain.conversation_id}`, (route) => (
        route.request().method() === 'GET' && failures++ < 3 ? route.abort('internetdisconnected') : route.fallback()));
      if (entry === 'agents strip') {
        await page.getByTestId('phone-dock-dashboard').click();
        await page.getByTestId('dashboard-agent-avatar-agent-nova').click();
      } else if (entry === 'drawer') {
        await page.getByTestId('phone-dock-all').click();
        await page.getByTestId('phone-dock-drawer').getByTestId('workspace-dock-agent-agent-nova').click();
      } else {
        await page.evaluate(() => navigator.serviceWorker.dispatchEvent(new MessageEvent('message', {
          data: { type: 'OPEN_NOTIFICATION_TARGET', url: `${location.origin}/chat/conv-task-chat-b` },
        })));
      }
      await expect(page).toHaveURL(/\/chat\/conv-task-chat-b$/);
      await expect(novaAvatar(page)).toBeVisible();
      await expect(novaAvatar(page).locator('.dock-cap')).toHaveText('Nova');
      await expect(barItem(page, 'conversation:conv-task-chat')).toBeVisible();

      await page.reload();
      await expect(novaAvatar(page)).toBeVisible();
      await expect(novaAvatar(other.page)).toBeVisible();
      await expect(novaAvatar(other.page).locator('.dock-cap')).toHaveText('Nova');
    } finally {
      await phone.context.close();
      await other.context.close();
    }
  });
}

/** A link in the parent chat's page to its child conversation, followed like any link in the page. */
async function followLinkInPage(page: Page, href: string): Promise<void> {
  await page.evaluate((target) => {
    const link = Object.assign(document.createElement('a'), { href: target, textContent: 'Open the agent work' });
    link.dataset.testid = 'drill-link';
    link.style.cssText = 'position:fixed;top:120px;left:16px;z-index:2147483647;padding:12px;background:white';
    document.body.append(link);
  }, href);
  await page.getByTestId('drill-link').click();
}

const withChild = async (page: Page): Promise<void> => { await conversationRead(page, child); };

test('a child conversation reached from its parent stays inside the parent item, and back leaves nothing open', async ({ browser }) => {
  const server = new SharedServer(CHILD_KNOWN);
  const phone = await device(browser, server, 'phone', withChild);
  try {
    const { page } = phone;
    await page.getByTestId('dashboard-conversation-row-conv-task-chat').click();
    await expect(barItem(page, 'conversation:conv-task-chat')).toHaveAttribute('data-current', 'true');

    await followLinkInPage(page, '/chat/conv-task-chat-b');
    await expect(page).toHaveURL(/\/chat\/conv-task-chat-b$/);
    // The bar still shows only the parent, as the item on screen.
    await expect(barItem(page, 'conversation:conv-task-chat')).toHaveAttribute('data-current', 'true');
    await expect(barItem(page, 'conversation:conv-task-chat-b')).toHaveCount(0);

    await page.getByTestId('chat-return').click();
    await expect(page).toHaveURL(/\/chat\/conv-task-chat$/);
    await expect(barItem(page, 'conversation:conv-task-chat')).toHaveAttribute('data-current', 'true');
    await expect(barItem(page, 'conversation:conv-task-chat-b')).toHaveCount(0);
    expect(server.items.map((item) => item.item)).toEqual(['conversation:conv-task-chat']);
  } finally {
    await phone.context.close();
  }
});

test('a child conversation opened on its own is an open item: Close removes it, and back to its parent leaves it closed', async ({ browser }) => {
  const server = new SharedServer(CHILD_KNOWN);
  const phone = await device(browser, server, 'phone', withChild);
  try {
    const { page } = phone;
    const openFromNotification = () => page.evaluate(() => navigator.serviceWorker.dispatchEvent(new MessageEvent('message', {
      data: { type: 'OPEN_NOTIFICATION_TARGET', url: `${location.origin}/chat/conv-task-chat-b` },
    })));
    await openFromNotification();
    await expect(page).toHaveURL(/\/chat\/conv-task-chat-b$/);
    const childTile = barItem(page, 'conversation:conv-task-chat-b');
    await expect(childTile).toHaveAttribute('data-current', 'true');
    await expect.poll(() => server.items.map((item) => item.item)).toEqual(['conversation:conv-task-chat-b']);

    await childTile.dispatchEvent('contextmenu');
    await page.getByTestId('workspace-dock-menu').getByRole('menuitem', { name: 'Close' }).click();
    await expect(childTile).toHaveCount(0);
    await expect.poll(() => server.items.length).toBe(0);
    // Closing the page on screen goes back to the dashboard.
    await expect(page).toHaveURL(/\/$/);

    // Opened on its own again, its way back goes to the parent and takes it out of the bar.
    await openFromNotification();
    await expect(page).toHaveURL(/\/chat\/conv-task-chat-b$/);
    await expect(childTile).toHaveAttribute('data-current', 'true');
    await page.getByTestId('chat-return').click();
    await expect(page).toHaveURL(/\/chat\/conv-task-chat$/);
    await expect(childTile).toHaveCount(0);
    await expect.poll(() => server.items.map((item) => item.item)).toEqual(['conversation:conv-task-chat']);
  } finally {
    await phone.context.close();
  }
});
