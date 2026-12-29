import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { DockOpenItem } from '$lib/types/api';
import { SharedOpenItems, bindSharedOpenItems, type OpenItemsTransport } from './open-items';
import { WorkspaceManager, newWorkspaceWindow, type WorkspaceWindowState } from './workspace';

const EMAIL = 'owner@example.com';
const SAFE = { x: 0, y: 0, width: 1440, height: 900 };

/** The server's list as the API keeps it: one entry per item, most recent first, unreadable items refused. */
function server(readable: string[]) {
  let items: DockOpenItem[] = [];
  let clock = 0;
  let revision = 0;
  let hold: Promise<void> | null = null;
  const changes: string[] = [];
  const at = () => new Date(Date.UTC(2026, 11, 1, 0, 0, ++clock)).toISOString();
  const entry = (item: string): DockOpenItem => {
    const [kind, id] = item.split(':');
    return { item, kind: kind as DockOpenItem['kind'], id, opened_at: at(), last_active_at: at(), title: `Title ${id}`, agent_id: null, main_chat: false };
  };
  const open = (item: string) => {
    items = [items.find((existing) => existing.item === item) ?? entry(item), ...items.filter((existing) => existing.item !== item)];
    revision += 1;
  };
  const close = (item: string) => { items = items.filter((existing) => existing.item !== item); revision += 1; };
  const transport: OpenItemsTransport = {
    list: async () => ({ project_id: null, revision, items: [...items] }),
    change: async ({ action, item }) => {
      changes.push(`${action} ${item}`);
      if (action === 'open') {
        if (!readable.includes(item)) throw Object.assign(new Error('Not found'), { status: 404 });
        open(item);
      } else if (action === 'close') close(item);
      // The answer is the list right after the change, whenever it reaches the device.
      const answer = { project_id: null, revision, items: [...items] };
      const held = hold;
      hold = null;
      if (held) await held;
      return answer;
    },
  };
  return {
    transport, changes,
    keys: () => items.map((item) => item.item),
    /** Another device (or an agent) changes the list. */
    openElsewhere: open,
    closeElsewhere: close,
    /** The next answer reaches the device only once `until` settles. */
    holdNextAnswer: (until: Promise<void>) => { hold = until; },
  };
}

function desktop(): WorkspaceManager {
  return new WorkspaceManager('desktop', SAFE);
}

function openTask(manager: WorkspaceManager, id: string): void {
  manager.open({ kind: 'task', entityId: id, title: id, canonicalHref: `/tasks/${id}` });
}

const byKey = (manager: WorkspaceManager, key: string): WorkspaceWindowState | undefined =>
  manager.snapshot().find((window) => window.key === key);

describe('shared open items', () => {
  let stops: (() => void)[] = [];
  beforeEach(() => { window.localStorage.clear(); });
  afterEach(() => { for (const stop of stops) stop(); stops = []; });

  function bind(
    manager: WorkspaceManager, transport: OpenItemsTransport, isChild?: (conversationId: string) => Promise<boolean>,
    holdsUnsentWork?: (window: WorkspaceWindowState) => Promise<boolean>,
  ): SharedOpenItems {
    const shared = new SharedOpenItems(EMAIL, null, transport, window.localStorage);
    const stop = bindSharedOpenItems(manager, shared, () => manager.deviceClass, isChild, holdsUnsentWork);
    stops.push(() => { stop(); shared.stop(); });
    return shared;
  }

  it('moves a device\'s own open items into the shared list once, leaving out what the person can no longer read', async () => {
    const api = server(['task:remote', 'task:mine-old', 'task:mine-new']);
    api.openElsewhere('task:remote');
    const manager = desktop();
    openTask(manager, 'mine-old');
    openTask(manager, 'gone');
    openTask(manager, 'mine-new');
    const layout = (key: string) => { const window = byKey(manager, key)!; return { rect: window.rect, minimized: window.minimized }; };
    const before = { old: layout('task:mine-old'), new: layout('task:mine-new') };

    bind(manager, api.transport);
    await vi.waitFor(() => expect(api.keys()).toEqual(['task:mine-new', 'task:mine-old', 'task:remote']));
    // The item the person can no longer read never joined, and it left this device too.
    await vi.waitFor(() => expect(byKey(manager, 'task:gone')).toBeUndefined());
    expect(api.changes).toEqual(['open task:mine-old', 'open task:gone', 'open task:mine-new']);
    // The item another device opened arrived here as well, and this device's own windows kept their layout.
    expect(byKey(manager, 'task:remote')).toBeDefined();
    expect({ old: layout('task:mine-old'), new: layout('task:mine-new') }).toEqual(before);
    await vi.waitFor(() => expect(window.localStorage.getItem(`cognis.dock.open-items.v1:${encodeURIComponent(EMAIL)}:dashboard:migrated`)).toBe('1'));

    // The next page load on this device merges nothing again: the list leads from now on.
    for (const stop of stops) stop();
    stops = [];
    api.closeElsewhere('task:mine-old');
    const again = desktop();
    for (const id of ['mine-old', 'mine-new']) openTask(again, id);
    bind(again, api.transport);
    await vi.waitFor(() => expect(byKey(again, 'task:remote')).toBeDefined());
    expect(api.changes).toHaveLength(3);
    // Closed on another device while this one was away: it leaves here instead of coming back.
    expect(byKey(again, 'task:mine-old')).toBeUndefined();
    expect(api.keys()).toEqual(['task:mine-new', 'task:remote']);
  });

  it('shows an item another device opened as a minimized window on a desktop, placed only when it is shown', async () => {
    const api = server(['task:working', 'task:phone']);
    const manager = desktop();
    openTask(manager, 'working');
    const shared = bind(manager, api.transport);
    await vi.waitFor(() => expect(api.keys()).toEqual(['task:working']));
    const before = byKey(manager, 'task:working')!;

    api.openElsewhere('task:phone');
    await shared.refresh();

    const arrived = byKey(manager, 'task:phone')!;
    expect(arrived.minimized).toBe(true);
    // The window the person works in is untouched and still in front.
    expect(byKey(manager, 'task:working')).toMatchObject({ minimized: false, rect: before.rect });
    expect(manager.focusedTopVisibleKey()).toBe('task:working');

    expect(manager.restore('task:phone')).toEqual({ status: 'restored', key: 'task:phone' });
    const shown = byKey(manager, 'task:phone')!;
    expect(shown.minimized).toBe(false);
    expect(shown.sizing).toBe('default');
    expect(shown.rect).toEqual(shown.defaultRect);

    // Closed on the phone: it leaves the desktop too.
    api.closeElsewhere('task:working');
    await shared.refresh();
    expect(byKey(manager, 'task:working')).toBeUndefined();
  });

  it('keeps a chat with a draft on the device when the list lets it go, and still closes the others', async () => {
    const api = server(['conversation:conv-draft', 'conversation:conv-plain', 'task:plain']);
    const manager = desktop();
    for (const id of ['conv-draft', 'conv-plain']) {
      manager.open({ kind: 'conversation', entityId: id, title: id, canonicalHref: `/chat/${id}` });
    }
    openTask(manager, 'plain');
    const shared = bind(manager, api.transport, undefined, async (window) => window.key === 'conversation:conv-draft');
    await vi.waitFor(() => expect(api.keys()).toHaveLength(3));

    for (const item of ['conversation:conv-draft', 'conversation:conv-plain', 'task:plain']) api.closeElsewhere(item);
    await shared.refresh();

    await vi.waitFor(() => expect(byKey(manager, 'conversation:conv-plain')).toBeUndefined());
    expect(byKey(manager, 'task:plain')).toBeUndefined();
    expect(byKey(manager, 'conversation:conv-draft')).toBeDefined();
  });

  it('leaves out a child conversation a device kept as its own item, and closes it there', async () => {
    const api = server(['conversation:conv-parent', 'conversation:conv-child']);
    const manager = desktop();
    for (const id of ['conv-parent', 'conv-child']) {
      manager.open({ kind: 'conversation', entityId: id, title: id, canonicalHref: `/chat/${id}` });
    }

    bind(manager, api.transport, async (conversationId) => conversationId === 'conv-child');

    await vi.waitFor(() => expect(api.keys()).toEqual(['conversation:conv-parent']));
    expect(byKey(manager, 'conversation:conv-child')).toBeUndefined();
    expect(api.changes).toEqual(['open conversation:conv-parent']);
  });

  it('places a chat that arrives minimized without moving the window on screen, also on a tablet', () => {
    for (const device of ['desktop', 'tablet'] as const) {
      const manager = new WorkspaceManager(device, SAFE);
      manager.open({ kind: 'conversation', entityId: 'conv-here', title: 'Here', canonicalHref: '/chat/conv-here' });
      const before = byKey(manager, 'conversation:conv-here')!;
      // The conversation projection adds the chat another device opened, minimized, as a window new to this workspace.
      const arriving = {
        ...newWorkspaceWindow({ kind: 'conversation', entityId: 'conv-there', title: 'There', canonicalHref: '/chat/conv-there' }, SAFE, 1, 2),
        minimized: true,
      };
      manager.replaceProjection([...manager.snapshot(), arriving], new Set([arriving.key]));

      expect(byKey(manager, 'conversation:conv-there')?.minimized).toBe(true);
      const after = byKey(manager, 'conversation:conv-here')!;
      expect({ device, rect: after.rect, snap: after.snap, minimized: after.minimized })
        .toEqual({ device, rect: before.rect, snap: before.snap, minimized: false });
    }
  });

  it('keeps the newest list when the answer to an older change arrives after it', async () => {
    const api = server(['task:late']);
    const manager = desktop();
    const shared = bind(manager, api.transport);
    await vi.waitFor(() => expect(shared.view().fresh).toBe(true));
    let release = () => {};
    api.holdNextAnswer(new Promise<void>((resolve) => { release = resolve; }));

    // Opened here; the server has it, but its answer is slow. Meanwhile another device closes it and that list arrives.
    openTask(manager, 'late');
    await vi.waitFor(() => expect(api.keys()).toEqual(['task:late']));
    api.closeElsewhere('task:late');
    await shared.refresh();
    release();

    await vi.waitFor(() => expect(byKey(manager, 'task:late')).toBeUndefined());
    expect(api.keys()).toEqual([]);
    expect(api.changes).toEqual(['open task:late']);
  });
});
