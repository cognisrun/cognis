/**
 * The dashboard's last known picture, kept so that coming back to it (Back from a chat on a phone) paints
 * at once from what was on screen, then revalidates in the background. One entry per account and section
 * key, held in memory and, for a reload, in `sessionStorage` (this tab only, gone with it).
 *
 * Owners: `ControlCenter` writes its own state, and the sections that load by themselves (usage, starred)
 * write theirs; each reads its entry when it is created. Nothing here decides what is shown.
 */
import { writable } from 'svelte/store';

const PREFIX = 'cognis.dashboard.snapshot.v1:';
/** A snapshot larger than this stays in memory only: storage is a convenience, not a requirement. */
const MAX_STORED_CHARS = 1_500_000;
const PERSIST_DELAY_MS = 600;
/** A cold load shows its sections together once they have answered, or after this long. */
export const SETTLE_CAP_MS = 1_500;

const memory = new Map<string, Map<string, unknown>>();
const persistTimers = new Map<string, ReturnType<typeof setTimeout>>();

/** True while a cold dashboard assembles its first picture: lists then take every order as it comes. */
export const dashboardSettling = writable(false);

function entriesFor(owner: string): Map<string, unknown> {
  let entries = memory.get(owner);
  if (entries) return entries;
  entries = new Map();
  try {
    const stored = JSON.parse(sessionStorage.getItem(PREFIX + owner) ?? 'null');
    if (stored && typeof stored === 'object' && !Array.isArray(stored)) {
      for (const [key, value] of Object.entries(stored)) entries.set(key, value);
    }
  } catch {
    // Unreadable or unavailable storage: start without a snapshot.
  }
  memory.set(owner, entries);
  return entries;
}

/** What `key` held when the dashboard was last left, or null. */
export function readSnapshot<T>(owner: string | null | undefined, key: string): T | null {
  if (!owner) return null;
  return (entriesFor(owner).get(key) as T | undefined) ?? null;
}

/** Keeps `value` (plain data, not reactive state) as the picture of `key`; it reaches storage shortly after. */
export function writeSnapshot(owner: string | null | undefined, key: string, value: unknown): void {
  if (!owner) return;
  entriesFor(owner).set(key, value);
  schedulePersist(owner);
}

function schedulePersist(owner: string): void {
  if (persistTimers.has(owner)) return;
  persistTimers.set(owner, setTimeout(() => flushSnapshots(owner), PERSIST_DELAY_MS));
}

/** Writes the account's snapshot to storage now (the page is going away or hidden). */
export function flushSnapshots(owner: string): void {
  clearTimeout(persistTimers.get(owner));
  persistTimers.delete(owner);
  const entries = memory.get(owner);
  if (!entries) return;
  try {
    const serialized = JSON.stringify(Object.fromEntries(entries));
    if (serialized.length <= MAX_STORED_CHARS) sessionStorage.setItem(PREFIX + owner, serialized);
    else sessionStorage.removeItem(PREFIX + owner);
  } catch {
    // Quota or privacy mode: the in-memory snapshot still serves the next visit.
  }
}

/** Forgets every snapshot (logout): nothing of the account stays on a shared device. */
export function forgetDashboardSnapshots(): void {
  for (const timer of persistTimers.values()) clearTimeout(timer);
  persistTimers.clear();
  memory.clear();
  try {
    for (const key of Object.keys(sessionStorage)) if (key.startsWith(PREFIX)) sessionStorage.removeItem(key);
  } catch {
    // Nothing to clear.
  }
}

const initialLoads = new Set<Promise<unknown>>();

/** A section registers its first read, so a cold dashboard can show everything together. */
export function trackInitialLoad(load: Promise<unknown>): void {
  initialLoads.add(load);
  void load.finally(() => initialLoads.delete(load)).catch(() => undefined);
}

/** Resolves when every registered first read answered, or after `cap` milliseconds. */
export async function settleInitialLoads(cap = SETTLE_CAP_MS): Promise<void> {
  const deadline = Date.now() + cap;
  // Sections register while they mount: look again until a pass finds nothing new.
  while (initialLoads.size && Date.now() < deadline) {
    const pending = [...initialLoads];
    let timer: ReturnType<typeof setTimeout> | undefined;
    await Promise.race([
      Promise.allSettled(pending),
      new Promise((resolve) => { timer = setTimeout(resolve, Math.max(0, deadline - Date.now())); }),
    ]);
    clearTimeout(timer);
    for (const load of pending) initialLoads.delete(load);
  }
}
