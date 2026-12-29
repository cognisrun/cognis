/**
 * Summaries of the chats the person keeps in the dock (`conversation:<id>` dock pins), shared by the
 * main and project dashboards: each pinned chat is read when a dashboard opens and after a reconnect, and
 * follows live metadata changes while one is on screen.
 * A chat the person can no longer read (403/404) is left out and not read again for that account.
 */
import { get, writable, type Readable } from 'svelte/store';
import { api, ApiError } from '$lib/api/client';
import { wsClient } from '$lib/ws/client';
import type { Conversation } from '$lib/types/api';
import { withConversationRead, withKnownRead } from './conversation-read';
import { dashboardConversationPatch, type DashboardRealtimeEvent } from './realtime';

const summaries = writable<Record<string, Conversation>>({});
export const dockChatSummaries: Readable<Record<string, Conversation>> = { subscribe: summaries.subscribe };

let account: string | null = null;
const requested = new Set<string>();
/** Live changes that arrive while a chat is being read apply on top of the read. */
const reading = new Map<string, Partial<Conversation>>();

function read(id: string): void {
  const owner = account;
  const changes: Partial<Conversation> = {};
  requested.add(id);
  reading.set(id, changes);
  const latest = () => {
    if (reading.get(id) !== changes) return false;
    reading.delete(id);
    return true;
  };
  api.conversations.detail(id, { includeState: false }).then(
    (conversation) => {
      if (!latest() || account !== owner) return;
      summaries.update((state) => ({ ...state, [id]: withKnownRead({ ...conversation, ...changes }) }));
    },
    (error: unknown) => {
      if (!latest() || account !== owner) return;
      // A refused chat stays out; any other failure is read again on the next load.
      if (!(error instanceof ApiError && (error.status === 403 || error.status === 404))) requested.delete(id);
    },
  );
}

/** Loads, for the signed-in person, the summaries of these chats that are not loaded or loading yet. */
export function loadDockChats(email: string | null, ids: readonly string[]): void {
  if (email !== account) {
    account = email;
    requested.clear();
    reading.clear();
    summaries.set({});
  }
  if (!email) return;
  for (const id of ids) if (!requested.has(id)) read(id);
}

/** Applies a read to a kept chat's summary, so its dock dot clears with the read. */
export function markDockChatRead(id: string, readThrough: string | null): void {
  summaries.update((state) => (state[id] ? { ...state, [id]: withConversationRead(state[id], readThrough) } : state));
}

let listeners = 0;
let stopEvents: (() => void) | null = null;

/** Reads the loaded chats again: changes made while no dashboard followed them were missed. */
function refresh(): void {
  summaries.update((state) => Object.fromEntries(Object.entries(state).map(([id, item]) => [id, withKnownRead(item)])));
  for (const id of Object.keys(get(summaries))) read(id);
}

/** Keeps loaded summaries current from live events while a dashboard is mounted. */
export function followDockChats(): () => void {
  if (listeners++ === 0) {
    refresh();
    stopEvents = wsClient.subscribe((event) => {
      if (event.type === 'reconnected') {
        refresh();
        return;
      }
      const patch = dashboardConversationPatch(event as DashboardRealtimeEvent);
      if (!patch) return;
      const changes = reading.get(patch.conversation_id);
      if (changes) Object.assign(changes, patch);
      if (!get(summaries)[patch.conversation_id]) return;
      summaries.update((state) => ({
        ...state,
        [patch.conversation_id]: { ...state[patch.conversation_id], ...patch },
      }));
    });
  }
  return () => {
    if (--listeners === 0) {
      stopEvents?.();
      stopEvents = null;
    }
  };
}
