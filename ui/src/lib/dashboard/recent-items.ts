import { writable, type Readable } from 'svelte/store';

import { classifyCognisLink } from '$lib/cognis-links';
import { auth } from '$lib/stores/auth';

/**
 * Documents and apps the person opened recently, for the dashboard's Continue list.
 *
 * Kept on this device, per account: the server records only when a document was last opened, not a
 * list a client can page by it. Only the link and the time are stored; the title, icon and whether
 * the reader may still open it come from the link-preview lookup when the list is shown.
 */

export interface RecentItem {
  /** The in-app link that reopens it: `/d/<id>` for a document, `/apps/<id>` for an app. */
  href: string;
  /** Epoch milliseconds of the latest open. */
  at: number;
}

const KEY_PREFIX = 'cognis.dashboard.recent.v1:';
/** Enough to survive duplicates and unavailable entries while only a few are shown. */
export const RECENT_STORED_LIMIT = 20;

const items = writable<RecentItem[]>([]);
let loadedFor: string | null = null;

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
  const link = classifyCognisLink(href, origin);
  if (!link) return null;
  return link.kind === 'document' ? `/d/${link.id}` : `/apps/${link.id}`;
}

/** Remembers that the document or app at `href` was just opened; other addresses are ignored. */
export function recordRecentItem(href: string, now = Date.now()): void {
  const email = signedInEmail();
  const remembered = recentHref(href);
  if (!email || !remembered) return;
  if (loadedFor !== email) { loadedFor = email; items.set(read(email)); }
  items.update((current) => {
    const next = [{ href: remembered, at: now }, ...current.filter((entry) => entry.href !== remembered)]
      .slice(0, RECENT_STORED_LIMIT);
    write(email, next);
    return next;
  });
}
