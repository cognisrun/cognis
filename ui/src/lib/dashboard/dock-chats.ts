/**
 * Summaries of the chats the person keeps in the dock (`conversation:<id>` dock pins), shared by the
 * main and project dashboards: each pinned chat is read once and then follows live metadata changes.
 * A chat the person can no longer read (403/404) is left out and not read again for that account.
 */
import { get, writable, type Readable } from 'svelte/store';
import { api, ApiError } from '$lib/api/client';
import { wsClient } from '$lib/ws/client';
import type { Conversation } from '$lib/types/api';
import { dashboardConversationPatch, type DashboardRealtimeEvent } from './realtime';

const summaries = writable<Record<string, Conversation>>({});
export const dockChatSummaries: Readable<Record<string, Conversation>> = { subscribe: summaries.subscribe };

let account: string | null = null;
const requested = new Set<string>();

function read(id: string): void {
  const owner = account;
  requested.add(id);
  api.conversations.detail(id, { includeState: false }).then(
    (conversation) => {
      if (account === owner) summaries.update((state) => ({ ...state, [id]: conversation }));
    },
    (error: unknown) => {
      if (account !== owner) return;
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
    summaries.set({});
  }
  if (!email) return;
  for (const id of ids) if (!requested.has(id)) read(id);
}

let listeners = 0;
let stopEvents: (() => void) | null = null;

/** Keeps loaded summaries current from live events while a dashboard is mounted. */
export function followDockChats(): () => void {
  if (listeners++ === 0) {
    stopEvents = wsClient.subscribe((event) => {
      const patch = dashboardConversationPatch(event as DashboardRealtimeEvent);
      if (!patch || !get(summaries)[patch.conversation_id]) return;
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
