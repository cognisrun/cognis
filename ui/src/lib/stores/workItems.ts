/**
 * Live work items, keyed by where the work started (docs/specs/work-items.md).
 *
 * One list read per watched origin (a document, an app, a chat) serves every
 * card under it; cards pick their own anchor from that list. The whole app shares
 * one `work_invalidated` subscription: a frame whose revision is higher than the
 * revision an origin's list was read at refetches that list. Nothing polls.
 *
 * An action that starts work inserts an optimistic item at once ("Spouští se…");
 * the first server read of that item or its origin replaces it.
 */
import { derived, readable, writable, type Readable, type Writable } from 'svelte/store';
import { api } from '$lib/api/client';
import type { WorkItem, WorkItemAction, WorkItemActionInput, WorkItemState, WorkOriginType } from '$lib/types/api';
import { wsClient, wsState } from '$lib/ws/client';

export interface WorkOriginRef { type: WorkOriginType; id: string }
/** A server item, or a placeholder for work an action just started. */
export type ShownWorkItem = WorkItem & { optimistic?: true };

/** A list of work across origins: the states a surface shows, optionally for one project or agent. */
export interface WorkScope { states: readonly WorkItemState[]; project_id?: string | null; agent_id?: string | null }
/** What a scope shows, and whether its first read has answered. */
export interface WorkScopeView { items: ShownWorkItem[]; loaded: boolean; error: string | null }

interface Entry {
  /** One server read of the whole list, with the Work revision it was read at. */
  read: () => Promise<{ items: WorkItem[]; revision: number }>;
  /** Whether a server item belongs in this list; keeps it right between reads. */
  accepts: (item: WorkItem) => boolean;
  /** A scope lists work by state, so a placeholder the read does not cover leaves after the TTL. */
  scoped: boolean;
  status: Writable<{ loaded: boolean; error: string | null }>;
  items: Map<string, ShownWorkItem>;
  /** Work revision the current list was read at; -1 before the first read. */
  revision: number;
  store: Writable<ShownWorkItem[]>;
  watchers: number;
  inflight: Promise<void> | null;
  again: boolean;
  /** Highest Work revision an invalidation announced since the last read started; -1 when none. */
  wanted: number;
  timer: ReturnType<typeof setTimeout> | null;
}

const entries = new Map<string, Entry>();
let stopSocket: (() => void) | null = null;

export function originKey(origin: WorkOriginRef): string {
  return `${origin.type}:${origin.id}`;
}

const PAGE_SIZE = 200;
/** A scope holds what a person can act on; more than this many items are not listed. */
const SCOPE_MAX_PAGES = 3;

function newEntry(fields: Pick<Entry, 'read' | 'accepts' | 'scoped'>): Entry {
  return {
    ...fields, status: writable({ loaded: false, error: null }),
    items: new Map(), revision: -1, store: writable([]), watchers: 0, inflight: null, again: false,
    wanted: -1, timer: null,
  };
}

function entryFor(origin: WorkOriginRef): Entry {
  const key = originKey(origin);
  let entry = entries.get(key);
  if (!entry) {
    entry = newEntry({
      scoped: false,
      accepts: (item) => item.origin?.type === origin.type && item.origin?.id === origin.id,
      read: async () => {
        const page = await api.workItems.list({ origin_type: origin.type, origin_id: origin.id, limit: 100 });
        return { items: page.items, revision: Number(page.revision) };
      },
    });
    entries.set(key, entry);
  }
  return entry;
}

export function scopeKey(scope: WorkScope): string {
  return `scope:${scope.project_id ?? '*'}:${scope.agent_id ?? '*'}:${[...scope.states].sort().join(',')}`;
}

function scopeEntry(scope: WorkScope): Entry {
  const key = scopeKey(scope);
  let entry = entries.get(key);
  if (!entry) {
    const states = new Set<WorkItemState>(scope.states);
    entry = newEntry({
      scoped: true,
      accepts: (item) => states.has(item.state)
        && (!scope.project_id || item.project_id === scope.project_id)
        && (!scope.agent_id || item.agent_id === scope.agent_id),
      read: async () => {
        // One request names every state: the server scans the owner's work once, not once per state.
        const items: WorkItem[] = [];
        let revision = -1;
        let cursor: string | undefined;
        for (let page = 0; page < SCOPE_MAX_PAGES; page += 1) {
          const result = await api.workItems.list({
            state: [...scope.states], project_id: scope.project_id ?? undefined,
            agent_id: scope.agent_id ?? undefined, limit: PAGE_SIZE, cursor,
          });
          // The first page's revision: a change after it refetches.
          if (page === 0) revision = Number(result.revision);
          items.push(...result.items);
          if (!result.next_cursor) break;
          cursor = result.next_cursor;
        }
        return { items, revision };
      },
    });
    entries.set(key, entry);
  }
  return entry;
}

function publish(entry: Entry) {
  entry.store.set([...entry.items.values()].sort((a, b) => b.updated_at.localeCompare(a.updated_at)));
}

/**
 * How long a placeholder for work that has no ID yet (a follow-up the agent may or may not
 * turn into a task) waits for real work under its anchor.
 */
export const PENDING_WORK_TTL_MS = 3 * 60_000;
const PENDING = 'pending:';

function keepsPlaceholder(item: ShownWorkItem, read: Map<string, ShownWorkItem>, now: number, scoped: boolean): boolean {
  if (read.has(item.id)) return false;
  if (!item.id.startsWith(PENDING) && !scoped) return true;
  if (now - Date.parse(item.updated_at) > PENDING_WORK_TTL_MS) return false;
  return ![...read.values()].some((other) => other.origin?.anchor === item.origin?.anchor);
}

/** Replace the list with a server read; placeholders the read does not cover yet stay. */
function reconcile(entry: Entry, items: WorkItem[], revision: number) {
  const next = new Map<string, ShownWorkItem>(items.map((item) => [item.id, item]));
  const now = Date.now();
  for (const [id, item] of entry.items) if (item.optimistic && keepsPlaceholder(item, next, now, entry.scoped)) next.set(id, item);
  entry.items = next;
  entry.revision = Math.max(entry.revision, revision);
  publish(entry);
}

/**
 * Invalidations can arrive many times per second while agents work. They are coalesced: one
 * read after a short pause, never two at once, and one trailing read for what arrived during it.
 */
export const WORK_REFETCH_DELAY_MS = 400;

function scheduleLoad(entry: Entry) {
  if (entry.timer) return;
  entry.timer = setTimeout(() => {
    entry.timer = null;
    // A read in flight schedules the trailing one itself when it ends.
    if (entry.watchers > 0 && !entry.inflight && entry.wanted > entry.revision) void load(entry);
  }, WORK_REFETCH_DELAY_MS);
}

/** A frame announced this Work revision; reads again only when the list is older than it. */
function invalidate(entry: Entry, revision: number) {
  if (entry.watchers === 0 || revision <= entry.revision) return;
  entry.wanted = Math.max(entry.wanted, revision);
  scheduleLoad(entry);
}

function load(entry: Entry): Promise<void> {
  if (entry.inflight) { entry.again = true; return entry.inflight; }
  entry.wanted = -1;
  entry.inflight = (async () => {
    try {
      const read = await entry.read();
      reconcile(entry, read.items, read.revision);
      entry.status.set({ loaded: true, error: null });
    } catch (failure) {
      // A failed read keeps what is shown; the next invalidation or reconnect reads again.
      entry.status.update((status) => ({ ...status, error: (failure as Error).message || 'Could not load work.' }));
    } finally {
      entry.inflight = null;
      if (entry.watchers > 0) {
        if (entry.again) { entry.again = false; void load(entry); }
        else if (entry.wanted > entry.revision) scheduleLoad(entry);
      }
    }
  })();
  return entry.inflight;
}

/** Surfaces with their own reads (the task board) that refresh when work changes. */
const changeListeners = new Set<() => void>();
let latestRevision = -1;

function listen() {
  if (stopSocket) return;
  const stopEvents = wsClient.subscribe((event) => {
    if (event.type !== 'work_invalidated') return;
    const revision = Number(event.revision);
    for (const entry of entries.values()) invalidate(entry, revision);
    if (!(revision <= latestRevision)) for (const listener of changeListeners) listener();
    latestRevision = Math.max(latestRevision, revision);
  });
  let connected: boolean | null = null;
  const stopState = wsState.subscribe((socket) => {
    // Frames may have been missed while disconnected.
    if (socket.status === 'connected' && connected === false) {
      for (const entry of entries.values()) if (entry.watchers > 0) void load(entry);
      for (const listener of changeListeners) listener();
    }
    connected = socket.status === 'connected';
  });
  stopSocket = () => { stopEvents(); stopState(); };
}

function release() {
  if (changeListeners.size || [...entries.values()].some((entry) => entry.watchers > 0)) return;
  stopSocket?.();
  stopSocket = null;
}

function watch(entry: Entry): Readable<ShownWorkItem[]> {
  return readable<ShownWorkItem[]>([], (set) => {
    entry.watchers += 1;
    const stop = entry.store.subscribe(set);
    listen();
    if (entry.watchers === 1 || (entry.revision < 0 && !entry.inflight)) void load(entry);
    return () => {
      stop();
      entry.watchers -= 1;
      release();
    };
  });
}

/**
 * Live work in the given states, whatever started it: the dashboard's Needs you and Work in
 * flight, the board's waiting column, the chat's composer. One read serves every subscriber.
 */
export function workScope(scope: WorkScope): Readable<WorkScopeView> {
  const entry = scopeEntry(scope);
  const items = watch(entry);
  return derived([items, entry.status], ([shown, status]) => ({ items: shown, ...status }));
}

/** Read every watched list again (a retry after a failed read). */
export function refreshWork() {
  for (const entry of entries.values()) if (entry.watchers > 0) void load(entry);
}

/** Call back whenever work changed, and again after a reconnect. Returns the stop function. */
export function onWorkChanged(listener: () => void): () => void {
  changeListeners.add(listener);
  listen();
  return () => {
    changeListeners.delete(listener);
    release();
  };
}

/**
 * Shows `items` for a scope before its first read answers: the dashboard's last picture, so coming
 * back to it paints at once. The first read still runs and replaces them; a scope that already read
 * keeps what it has.
 */
export function seedWorkScope(scope: WorkScope, items: ShownWorkItem[]) {
  const entry = scopeEntry(scope);
  if (entry.revision >= 0 || entry.items.size) return;
  entry.items = new Map(items.map((item) => [item.id, item]));
  publish(entry);
  entry.status.set({ loaded: true, error: null });
}

/** Live work items started from one origin, every anchor; newest change first. */
export function workItemsFor(origin: WorkOriginRef): Readable<ShownWorkItem[]> {
  return watch(entryFor(origin));
}

/** The items under one anchor of an origin's list. */
export function anchoredItems(items: ShownWorkItem[], anchor: string): ShownWorkItem[] {
  return items.filter((item) => item.origin?.anchor === anchor);
}

/**
 * Put a server item into every list it belongs in and out of every list it left (an action
 * response, a direct read): an answered question moves from Needs you to Work in flight at once.
 */
export function upsertWorkItem(item: WorkItem) {
  for (const entry of entries.values()) {
    if (entry.accepts(item)) entry.items.set(item.id, item);
    else if (!entry.items.delete(item.id)) continue;
    publish(entry);
  }
}

/**
 * Show work an action just started, before any read: "Spouští se…" under its anchor.
 * The item is then read at once, and live updates take over from there. Work without an
 * ID yet uses `pending:<anchor>`; the first real item under that anchor replaces it, and
 * it leaves on the first read after `PENDING_WORK_TTL_MS` if none comes.
 */
export function insertOptimisticWork(
  origin: WorkOriginRef & { anchor: string | null },
  work: { id: string; title: string; agent_id?: string | null; open_url?: string },
) {
  const entry = entryFor(origin);
  if (!entry.items.get(work.id) || entry.items.get(work.id)?.optimistic) {
    const now = new Date().toISOString();
    entry.items.set(work.id, {
      id: work.id, kind: work.id.startsWith('conv:') ? 'conversation' : 'task', title: work.title,
      agent_id: work.agent_id ?? null, project_id: null,
      origin: { type: origin.type, id: origin.id, anchor: origin.anchor }, external: null,
      state: 'queued', waiting: null, step: null, last_result: null, failure: null,
      open_url: work.open_url ?? (work.id.startsWith('task:') ? `/tasks/${work.id.slice(5)}` : '/'),
      started_at: now, updated_at: now, actions: work.open_url || work.id.startsWith('task:') ? ['open'] : [],
      optimistic: true,
    });
    publish(entry);
    // Lists by state (the dashboard, the board) show it at once too.
    const placeholder = entry.items.get(work.id)!;
    for (const other of entries.values()) {
      if (other.scoped && other.accepts(placeholder)) { other.items.set(work.id, placeholder); publish(other); }
    }
  }
  if (work.id.startsWith(PENDING)) {
    // Drops the placeholder when nothing came; the origin's own reads replace it otherwise.
    setTimeout(() => {
      if (entry.items.get(work.id)?.optimistic) { entry.items.delete(work.id); publish(entry); }
    }, PENDING_WORK_TTL_MS);
    return;
  }
  void api.workItems.get(work.id).then((item) => {
    // The server's origin wins; a placeholder under another origin is dropped.
    if (item.origin?.id !== origin.id || item.origin?.type !== origin.type) {
      entry.items.delete(work.id);
      publish(entry);
    }
    upsertWorkItem(item);
  }).catch(() => {
    // Not readable yet (or ever): the placeholder stays until the origin's next read has it.
  });
}

/** Run an inline action; the response is the item's new state. */
export async function actOnWorkItem(
  item: WorkItem, action: Exclude<WorkItemAction, 'open' | 'send'>, input: WorkItemActionInput = {},
): Promise<WorkItem> {
  const updated = await api.workItems.act(item.id, action, input);
  upsertWorkItem(updated);
  return updated;
}

/** One shared clock for "Běží · 2 min" and the 24 h fold; ticks while any card shows. */
export const workClock: Readable<number> = readable(Date.now(), (set) => {
  const timer = setInterval(() => set(Date.now()), 30_000);
  return () => clearInterval(timer);
});

/** Names and avatars of the agents doing the work: one read per app, on first use. */
export interface WorkAgent { name: string; avatarUrl: string | null }
let knownWorkAgents = new Map<string, WorkAgent>();
export const workAgents: Readable<Map<string, WorkAgent>> = readable(knownWorkAgents, (set) => {
  // A card that mounts again (coming back to the dashboard) starts from the names it had, not from none.
  set(knownWorkAgents);
  void api.agents.listAll({ include_hidden: true }).then((agents) => {
    knownWorkAgents = new Map(agents.map((agent) => [agent.agent_id, { name: agent.display_name || agent.name, avatarUrl: agent.avatar_url }]));
    set(knownWorkAgents);
  }).catch(() => { /* Without names, cards show the title's initials. */ });
});

/** Test seam: forget every origin and the socket subscription. */
export function resetWorkItemsForTests() {
  for (const entry of entries.values()) if (entry.timer) clearTimeout(entry.timer);
  entries.clear();
  changeListeners.clear();
  latestRevision = -1;
  stopSocket?.();
  stopSocket = null;
}
