import { writable, type Readable } from 'svelte/store';

import { classifyCognisLink } from '$lib/cognis-links';
import { isSharedDocumentHref } from '$lib/federation';
import { auth } from '$lib/stores/auth';

/**
 * Documents and apps the person opened recently, for the dashboard's Recent documents card.
 *
 * Kept on this device, per account. Reason: the server stores only when a document was last opened,
 * for everyone who can read it, not a per-person list a client can page by it; a list shared across
 * devices needs its own server table, events and agent tool, so the "Updated" segment (the Library's
 * own newest-updated listing) is what carries across devices. Only the link and the time are stored;
 * the title, icon and whether the reader may still open it come from the link-preview lookup when the
 * list is shown.
 *
 * Every way a document is shown to the person records it: a page navigation (the app layout), a
 * dashboard window (`launchWorkspace`, the project dashboard), the document modal (`ResourceModal`,
 * which the Library, the dashboard and a project use), a chat card's full view and a message
 * attachment's preview.
 */

export interface RecentItem {
  /** The in-app link that reopens it: `/d/<id>` for a document, `/apps/<id>` for an app, `/library/shared/<item>` for a document of another instance. */
  href: string;
  /** Epoch milliseconds of the latest open. */
  at: number;
}

const KEY_PREFIX = 'cognis.dashboard.recent.v1:';
/** Enough to survive duplicates and unavailable entries while only a few are shown. */
export const RECENT_STORED_LIMIT = 20;

const items = writable<RecentItem[]>([]);
let loadedFor: string | null = null;
/** Opens seen while the session of a cold start is still being restored; they belong to whoever signs in then. */
let pending: RecentItem[] = [];
let stopWaiting: (() => void) | null = null;

function storageKey(email: string): string {
  return `${KEY_PREFIX}${email}`;
}

function read(email: string): RecentItem[] {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(storageKey(email)) ?? '[]');
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((entry): entry is RecentItem => typeof entry?.href === 'string' && Number.isFinite(entry?.at))
      .slice(0, RECENT_STORED_LIMIT);
  } catch {
    return [];
  }
}

function write(email: string, value: RecentItem[]): void {
  try { window.localStorage.setItem(storageKey(email), JSON.stringify(value)); }
  catch { /* The list stays in memory when browser storage is unavailable. */ }
}

function signedInEmail(): string | null {
  return auth.getSnapshot().user?.email ?? null;
}

/** The newest-first list for the signed-in account; another account never sees it. */
export const recentItems: Readable<RecentItem[]> = {
  subscribe(run, invalidate) {
    const email = signedInEmail();
    if (email !== loadedFor) {
      loadedFor = email;
      items.set(email ? read(email) : []);
    }
    return items.subscribe(run, invalidate);
  },
};

/** The link a document or app is remembered by, or null for any other address. */
export function recentHref(href: string, origin = window.location.origin): string | null {
  if (isSharedDocumentHref(href)) return href;
  const link = classifyCognisLink(href, origin);
  if (!link) return null;
  return link.kind === 'document' ? `/d/${link.id}` : `/apps/${link.id}`;
}

function remember(email: string, href: string, at: number): void {
  if (loadedFor !== email) { loadedFor = email; items.set(read(email)); }
  items.update((current) => {
    const next = [{ href, at }, ...current.filter((entry) => entry.href !== href)].slice(0, RECENT_STORED_LIMIT);
    write(email, next);
    return next;
  });
}

/** A cold start sees the page it opens on before the account is known: keep those opens until it is. */
function waitForSession(): void {
  if (stopWaiting) return;
  let unsubscribe: (() => void) | null = null;
  let finished = false;
  const finish = () => {
    finished = true;
    unsubscribe?.();
    stopWaiting = null;
  };
  stopWaiting = finish;
  unsubscribe = auth.subscribe((state) => {
    if (finished) return;
    if (state.user?.email) {
      const email = state.user.email;
      const waiting = pending;
      pending = [];
      finish();
      // Oldest first, so the newest open ends up first in the list.
      for (const entry of waiting.reverse()) remember(email, entry.href, entry.at);
    } else if (state.status !== 'loading') {
      pending = [];
      finish();
    }
  });
  // The store answered at once and the session was already settled: finish() ran before `unsubscribe` was set.
  if (finished) (unsubscribe as (() => void) | null)?.();
}

/** Remembers that the document or app at `href` was just opened; other addresses are ignored. */
export function recordRecentItem(href: string, now = Date.now()): void {
  const remembered = recentHref(href);
  if (!remembered) return;
  const email = signedInEmail();
  if (email) {
    remember(email, remembered, now);
    return;
  }
  if (auth.getSnapshot().status !== 'loading') return;
  pending = [{ href: remembered, at: now }, ...pending.filter((entry) => entry.href !== remembered)].slice(0, RECENT_STORED_LIMIT);
  waitForSession();
}
