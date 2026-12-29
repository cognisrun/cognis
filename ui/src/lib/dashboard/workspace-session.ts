import { api } from '$lib/api/client';
import { wsClient } from '$lib/ws/client';
import { conversationWorkspace } from './conversation-workspace';
import { readChildConversation } from './child-conversations';
import { SharedOpenItems, bindSharedOpenItems } from './open-items';
import {
  WorkspaceManager, dashboardWorkspaceStorageKey, projectWorkspaceStorageKey, serializeWorkspaceWindows,
  type WorkspaceDeviceClass,
} from './workspace';

interface HeldWorkspace { manager: WorkspaceManager; holders: number; stop: () => void }
const held = new Map<string, HeldWorkspace>();

/**
 * The one manager of a saved workspace while anything shows it: a project page and the phone's dock bar over it
 * hold the same manager, so one writer saves the project's open set (a Close in the bar is the page's Close too).
 * The first holder creates it for its device; the last release stops its session.
 */
export function holdWorkspace(
  email: string, projectId: string | null, device: WorkspaceDeviceClass,
): { manager: WorkspaceManager; release: () => void } {
  const key = projectId === null ? dashboardWorkspaceStorageKey(email) : projectWorkspaceStorageKey(email, projectId);
  let entry = held.get(key);
  if (!entry) {
    const manager = new WorkspaceManager(device, device === 'phone'
      ? { x: 0, y: 0, width: 390, height: 844 } : { x: 0, y: 0, width: 1440, height: 900 });
    entry = { manager, holders: 0, stop: startWorkspaceSession(manager, email, projectId) };
    held.set(key, entry);
  }
  const owned = entry;
  owned.holders += 1;
  let released = false;
  return {
    manager: owned.manager,
    release: () => {
      if (released) return;
      released = true;
      owned.holders -= 1;
      if (owned.holders === 0 && held.get(key) === owned) { held.delete(key); owned.stop(); }
    },
  };
}

/**
 * Loads a manager's windows from this browser, projects the retained chats into it and keeps it saved. The
 * dashboard runs it for its own manager; the phone's dock bar runs it for the manager of every other page, in a
 * project's scope inside a project. Returns the stop.
 */
export function startWorkspaceSession(manager: WorkspaceManager, email: string | null, projectId: string | null = null): () => void {
  // A project dashboard keeps its own windows under its own key and has no retained-chat projection, here as on a desktop.
  const scoped = projectId !== null && email !== null;
  if (!scoped) {
    try {
      conversationWorkspace.setOwner(email, window.localStorage);
    } catch {
      conversationWorkspace.setOwner(email, null);
    }
  }
  const storageKey = scoped ? projectWorkspaceStorageKey(email, projectId) : dashboardWorkspaceStorageKey(email);
  try {
    manager.hydrate(window.localStorage.getItem(storageKey));
  } catch {
    // Ignore unavailable browser storage and keep an empty workspace.
  }
  const stopProjection = scoped ? () => undefined : conversationWorkspace.bind(manager, null, storageKey);
  const stopSaving = manager.subscribe(() => {
    try {
      window.localStorage.setItem(storageKey, serializeWorkspaceWindows(manager.persistentSnapshot()));
    } catch {
      // Workspace persistence is best effort when browser storage is unavailable.
    }
  });
  const stopSharing = email ? shareOpenItems(manager, email, projectId) : () => undefined;
  return () => { stopSharing(); stopSaving(); stopProjection(); };
}

/** Keeps the manager's open items the same as on the person's other devices: the server's list for this scope. */
function shareOpenItems(manager: WorkspaceManager, email: string, projectId: string | null): () => void {
  let storage: Storage | null = null;
  try { storage = window.localStorage; } catch { /* The list then lives in memory only. */ }
  const shared = new SharedOpenItems(email, projectId, {
    list: (project) => api.userPreferences.dockOpenItems(project),
    change: (payload) => api.userPreferences.dockOpenItem(payload),
  }, storage);
  const stopBinding = bindSharedOpenItems(
    manager, shared, () => manager.deviceClass, (conversationId) => readChildConversation(conversationId).then((found) => found.child),
    async (window) => {
      const conversationId = window.kind === 'conversation' ? window.entityId : window.resolvedConversationId;
      return !!conversationId && (await import('$lib/chat-v2/unsent-work')).conversationHoldsUnsentWork(conversationId);
    },
  );
  // Another device changed a list, or this one reconnected and may have missed that: read the list again.
  const stopSocket = wsClient.subscribe((event) => {
    if (event.type === 'dock_open_items_changed') void shared.refresh();
    else if (event.type === 'reconnected') { shared.resume(); void shared.refresh(); }
  });
  return () => { stopSocket(); stopBinding(); shared.stop(); };
}
