/**
 * Chats were once pinned per device (the retained conversation store in localStorage, its windows and
 * pinned agents' home chats). They are now kept in the dock (`conversation:<id>` dock pins, on the server).
 * This moves one device's old pins there once: each chat is pinned through the dock pin API and a chat the
 * person can no longer read is skipped. Every settled chat is recorded in the old value at once, so a retry
 * never pins again a chat the person has since removed from the dock. Any other failure (offline, a full
 * dock) stops the run and the next load continues. When every chat is settled the old windows move to the
 * current key if it has none yet, and the old key is removed. Tabs take turns through a Web Lock.
 */
import { api, ApiError } from '$lib/api/client';
import { auth } from '$lib/stores/auth';
import { setDockPinned } from '$lib/stores/userPreferences';
import { dockChatKey } from './dock';
import { conversationWorkspaceStorageKey, legacyConversationWorkspaceStorageKey } from './conversation-workspace';

/** The conversation ids the old store kept, in its order: its windows, then pinned agents' home chats. */
export function legacyConversationPinIds(raw: string | null): string[] {
  let parsed: unknown;
  try { parsed = JSON.parse(raw ?? 'null'); } catch { return []; }
  if (!parsed || typeof parsed !== 'object') return [];
  const value = parsed as { entries?: unknown; agents?: unknown; movedToDock?: unknown };
  const moved = new Set(Array.isArray(value.movedToDock) ? value.movedToDock : []);
  const ids: string[] = [];
  const add = (id: unknown) => {
    if (typeof id === 'string' && id && !moved.has(id) && !ids.includes(id)) ids.push(id);
  };
  for (const entry of Array.isArray(value.entries) ? value.entries : []) {
    const window = (entry as { window?: Record<string, unknown> } | null)?.window;
    if (!window) continue;
    add(window.kind === 'conversation' ? window.entityId : window.resolvedConversationId);
  }
  for (const agent of Array.isArray(value.agents) ? value.agents : []) {
    add((agent as { homeConversationId?: unknown } | null)?.homeConversationId);
  }
  return ids;
}

const unreadable = (error: unknown) => error instanceof ApiError && (error.status === 403 || error.status === 404);

/** Records a settled chat in the old value, keeping its windows. */
function recordMoved(storage: Storage, key: string, id: string): void {
  const value = JSON.parse(storage.getItem(key) ?? 'null') as Record<string, unknown> | null;
  if (!value || typeof value !== 'object') return;
  const moved = Array.isArray(value.movedToDock) ? value.movedToDock : [];
  storage.setItem(key, JSON.stringify({ ...value, movedToDock: [...moved, id] }));
}

export type LegacyPinMigration = 'none' | 'migrated' | 'retry';

export async function migrateLegacyConversationPins(input: {
  email: string;
  storage: Storage;
  /** The dock pins the server confirmed for this person. */
  pins: readonly string[];
  /** Resolves when the person can read the chat; rejects with the API error otherwise. */
  read: (conversationId: string) => Promise<unknown>;
  /** Keeps one item in the dock (the dock pin API's `pin`). */
  pin: (item: string) => Promise<unknown>;
}): Promise<LegacyPinMigration> {
  const key = legacyConversationWorkspaceStorageKey(input.email);
  const raw = input.storage.getItem(key);
  if (raw === null) return 'none';
  for (const id of legacyConversationPinIds(raw)) {
    const item = dockChatKey(id);
    if (!input.pins.includes(item)) {
      try {
        await input.read(id);
        await input.pin(item);
      } catch (error) {
        if (!unreadable(error)) return 'retry';
      }
    }
    recordMoved(input.storage, key, id);
  }
  // The windows outlive the pins: the current store reads them from its own key from now on.
  const current = conversationWorkspaceStorageKey(input.email);
  if (input.storage.getItem(current) === null) input.storage.setItem(current, input.storage.getItem(key) ?? raw);
  input.storage.removeItem(key);
  return 'migrated';
}

/** Runs one tab at a time where Web Locks exist, so a second tab sees what the first one settled. */
function oneTabAtATime(name: string, run: () => Promise<void>): Promise<void> {
  const locks = typeof navigator === 'undefined' ? undefined : navigator.locks;
  return locks ? locks.request(name, () => run()).then(() => undefined) : run();
}

/** Moves the signed-in person's old pins on this device into the dock once they are online. */
export function startLegacyConversationPinMigration(): () => void {
  let running: string | null = null;
  return auth.subscribe((state) => {
    const email = state.status === 'authenticated' && !state.offline ? state.user?.email ?? null : null;
    if (!email || running === email) return;
    let storage: Storage;
    try { storage = window.localStorage; } catch { return; }
    if (storage.getItem(legacyConversationWorkspaceStorageKey(email)) === null) return;
    running = email;
    void oneTabAtATime(`cognis.legacy-conversation-pins:${email}`, async () => {
      try {
        // The server's pins, not a cached copy: an already kept chat must not be pinned again (it would move).
        const preferences = await api.userPreferences.get();
        if (auth.getSnapshot().user?.email !== email) return;
        await migrateLegacyConversationPins({
          email, storage, pins: preferences.display?.dock_pins ?? [],
          read: (id) => api.conversations.detail(id, { includeState: false }),
          pin: (item) => setDockPinned(item, true),
        });
      } catch {
        // Offline or a failed read: the old key stays and the next load tries again.
      }
    }).finally(() => {
      if (running === email) running = null;
    });
  });
}
