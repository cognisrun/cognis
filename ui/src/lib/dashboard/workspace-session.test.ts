import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
const detail = vi.hoisted(() => vi.fn(async (id: string) => ({
  conversation_id: id, project_id: null, title: `Chat ${id}`, agent_id: 'agent-one', status: 'active',
})));
// The shared list of open items as the server keeps it: one entry per item, most recent first.
const openItems = vi.hoisted(() => {
  let items: { item: string }[] = [];
  let revision = 0;
  const answer = async () => ({ project_id: null, revision, items: [...items] });
  return {
    reset: () => { items = []; revision = 0; },
    dockOpenItems: answer,
    dockOpenItem: async ({ action, item }: { action: string; item: string }) => {
      items = items.filter((entry) => entry.item !== item);
      if (action !== 'close') items.unshift({ item });
      revision += 1;
      return answer();
    },
  };
});
vi.mock('$lib/api/client', () => ({ api: { conversations: { detail }, userPreferences: openItems } }));
import type { Conversation } from '$lib/types/api';
import { conversationWorkspace, retainedConversationId } from './conversation-workspace';
import { openPageItem } from './phone-dock';
import { MAX_RETAINED_WORKSPACE_WINDOWS, WorkspaceManager, newWorkspaceWindow, serializeWorkspaceWindows } from './workspace';
import { startWorkspaceSession } from './workspace-session';

const email = 'owner@example.com';
const wide = { x: 264, y: 16, width: 1632, height: 960 };
const phone = { x: 0, y: 0, width: 390, height: 844 };
const chat = { conversation_id: 'chat-wide', project_id: null, title: 'Chat', agent_id: 'agent-one', status: 'active' } as Conversation;
const geometry = (manager: WorkspaceManager) => Object.fromEntries(manager.snapshot().map((window) => [window.key, {
  rect: window.rect, restoreRect: window.restoreRect, sizing: window.sizing, maximized: window.maximized, snap: window.snap,
}]));

beforeEach(() => conversationWorkspace.setOwner(null, null));
afterEach(() => { localStorage.clear(); openItems.reset(); });

describe('the saved workspace on a phone', () => {
  it('keeps the window sizes a larger screen saved, while the phone opens and switches items', async () => {
    localStorage.clear();
    // A desktop dashboard: a task resized by the person, a document maximized and a kept chat made wider than 1440.
    const desktop = new WorkspaceManager('desktop', wide);
    const stopDesktop = startWorkspaceSession(desktop, email);
    desktop.open({ kind: 'task', entityId: 'task-one', title: 'Task', canonicalHref: '/tasks/task-one' });
    desktop.resize('task:task-one', 1200, 800);
    desktop.open({ kind: 'deliverable', entityId: 'dlv_doc', title: 'Document', canonicalHref: '/d/dlv_doc' });
    desktop.applyPreset('deliverable:dlv_doc', 'maximize');
    await conversationWorkspace.pin(chat);
    desktop.resize('conversation:chat-wide', 1600, 900);
    const saved = geometry(desktop);
    expect(saved['task:task-one'].rect).toMatchObject({ width: 1200, height: 800 });
    expect(saved['conversation:chat-wide'].rect).toMatchObject({ width: 1600, height: 900 });
    stopDesktop();

    // The phone: its dock bar runs the same workspace; pages opened on it join the open set and the others step back.
    const bar = new WorkspaceManager('phone', phone);
    const stopBar = startWorkspaceSession(bar, email);
    bar.setContentWidths({ conversation: 640, document: 700, compact: 520 });
    for (const page of ['/schedules/s1', '/tasks/task-one', '/chat/chat-wide', '/d/dlv_doc']) {
      await openPageItem(bar, new URL(page, 'https://cognis.example.org'), null);
    }
    stopBar();

    // Back on the desktop every window has the size it was left with.
    const again = new WorkspaceManager('desktop', wide);
    const stopAgain = startWorkspaceSession(again, email);
    const restored = geometry(again);
    for (const key of ['task:task-one', 'deliverable:dlv_doc', 'conversation:chat-wide']) expect(restored[key]).toEqual(saved[key]);
    expect(Object.keys(restored)).toContain('schedule:s1');
    stopAgain();
  });

  it('places a chat kept on a phone without moving the window a larger screen placed', () => {
    const desktop = new WorkspaceManager('desktop', wide);
    desktop.open({ kind: 'task', entityId: 'task-one', title: 'Task', canonicalHref: '/tasks/task-one' });
    const placed = desktop.snapshot()[0];
    expect(placed.sizing).toBe('default');
    const bar = new WorkspaceManager('phone', phone);
    bar.hydrate(serializeWorkspaceWindows(desktop.persistentSnapshot()));
    const chatWindow = newWorkspaceWindow({ kind: 'conversation', entityId: 'chat-new', title: 'Chat', canonicalHref: '/chat/chat-new' }, phone, 2, 2);
    bar.replaceProjection([...bar.snapshot(), chatWindow], new Set([chatWindow.key]));
    expect(bar.snapshot().find((window) => window.key === 'task:task-one')).toMatchObject({ rect: placed.rect, defaultRect: placed.defaultRect });
  });

  it('a page that grows out of phone size keeps the size a wider screen saved', () => {
    const desktop = new WorkspaceManager('desktop', wide);
    desktop.open({ kind: 'task', entityId: 'task-one', title: 'Task', canonicalHref: '/tasks/task-one' });
    desktop.resize('task:task-one', 1600, 900);
    const saved = desktop.snapshot()[0].rect;
    // The dashboard's manager starts at a default size and learns the device, then the safe area.
    const manager = new WorkspaceManager('desktop', { x: 0, y: 0, width: 1440, height: 900 });
    manager.setDevice('phone');
    manager.hydrate(serializeWorkspaceWindows(desktop.persistentSnapshot()));
    manager.setDevice('desktop');
    manager.setSafeRect(wide);
    expect(manager.snapshot()[0].rect).toEqual(saved);
  });
});

describe('the open set on a phone', () => {
  const origin = 'https://cognis.example.org';
  const kept = () => conversationWorkspace.snapshot().entries.map((entry) => retainedConversationId(entry.window)).sort();

  it('a chat page left before the chat loaded neither joins a full set nor pushes a kept chat out', async () => {
    const bar = new WorkspaceManager('phone', phone);
    const stop = startWorkspaceSession(bar, email);
    for (let index = 0; index < MAX_RETAINED_WORKSPACE_WINDOWS; index += 1) {
      await conversationWorkspace.pin({ ...chat, conversation_id: `kept-${index}`, title: `Kept ${index}` });
    }
    const full = kept();
    expect(full).toHaveLength(MAX_RETAINED_WORKSPACE_WINDOWS);

    // The chat loads slowly, and the person goes elsewhere before it has.
    let load: (() => void) | undefined;
    detail.mockImplementationOnce((id: string) => new Promise((resolve) => {
      load = () => resolve({ conversation_id: id, project_id: null, title: 'Late', agent_id: 'agent-one', status: 'active' });
    }));
    let onPage = true;
    const opening = openPageItem(bar, new URL('/chat/chat-late', origin), null, () => onPage);
    await vi.waitFor(() => expect(load).toBeDefined());
    onPage = false;
    load!();
    await opening;
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(kept()).toEqual(full);

    // A chat whose page is still on screen joins, and one kept chat makes room for it in the same step.
    const sizes: number[] = [];
    const stopWatching = conversationWorkspace.subscribe((state) => sizes.push(state.entries.length));
    await openPageItem(bar, new URL('/chat/chat-now', origin), null, () => true);
    stopWatching();
    expect(Math.min(...sizes)).toBe(MAX_RETAINED_WORKSPACE_WINDOWS);
    expect(kept()).toHaveLength(MAX_RETAINED_WORKSPACE_WINDOWS);
    expect(kept()).toContain('chat-now');
    expect(full.filter((id) => !kept().includes(id))).toHaveLength(1);
    stop();
  });
});
