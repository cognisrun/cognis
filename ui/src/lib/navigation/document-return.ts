import { goto } from '$app/navigation';
import { writable, type Readable } from 'svelte/store';

/**
 * Where closing a full-page document or app goes: back to the place it was opened from.
 *
 * The owner of that rule for every close path of a document page (the ✕ in its header, Escape, the
 * back link and leaving after a delete). The browser's own Back reaches the same place because the
 * origin is the entry before the document. A document opened in a dashboard or project window is
 * closed by its window and never comes here.
 *
 * The origin is kept on the document's history entry, so it survives a reload and Back/Forward. The
 * Rich viewer's page and step entries copy `history.state`, so they carry it too and count their own
 * depth in `richIndex`.
 */

const STATE_KEY = 'cognisDocumentReturn';

export interface DocumentReturn {
  /** The in-app address the document was opened from. */
  href: string;
  /** The origin is the history entry right before this document's first entry. */
  previous: boolean;
}

interface NavigationLike {
  type: string;
  from: { url: URL } | null;
  to: { url: URL } | null;
}

const current = writable<DocumentReturn | null>(null);
let latest: DocumentReturn | null = null;

/** The origin of the document page on screen, or null for a link opened with no in-app origin. */
export const documentReturn: Readable<DocumentReturn | null> = { subscribe: current.subscribe };

function setCurrent(value: DocumentReturn | null): void {
  latest = value;
  current.set(value);
}

/** The full-page document routes: the share link `/d/<id>` and the exact revision `/library/<kind>/<ref>`. */
export function isDocumentPath(pathname: string): boolean {
  return /^\/d\/[^/]+$/.test(pathname) || /^\/library\/(?:artifact|deliverable)\/[^/]+$/.test(pathname);
}

function stored(): DocumentReturn | null {
  const value = history.state?.[STATE_KEY] as DocumentReturn | undefined;
  return value && typeof value.href === 'string' ? value : null;
}

/** A chat page `/chat/<id>`: opened from the dashboard on a phone, it returns there like a document. */
export function isChatPath(pathname: string): boolean {
  return /^\/chat\/[^/]+$/.test(pathname) && pathname !== '/chat/new';
}

/** Records where a document or chat page was opened from; the app layout calls it after every navigation. */
export function recordDocumentReturn(navigation: NavigationLike): void {
  const to = navigation.to?.url;
  if (!to || !(isDocumentPath(to.pathname) || isChatPath(to.pathname))) { setCurrent(null); return; }
  const existing = stored();
  if (existing) { setCurrent(existing); return; }
  const from = navigation.from?.url;
  let origin: DocumentReturn | null = null;
  // Back or Forward onto an entry without an origin, a first load and a reload keep none.
  // The share-link resolver `/s/<token>` only forwards to the document: that is a direct open too.
  if (navigation.type === 'popstate' || !from || from.pathname.startsWith('/s/')) origin = null;
  // Moving between chats inside the chat page keeps its own navigation (the conversation list).
  else if (isChatPath(to.pathname) && from.pathname !== to.pathname && from.pathname.startsWith('/chat')) origin = null;
  // A hash or query change inside the same document keeps its origin, one entry further away.
  else if (from.pathname === to.pathname) origin = latest && { href: latest.href, previous: false };
  // Only a followed link is known to push: a programmatic open may have replaced the entry before it.
  else origin = { href: `${from.pathname}${from.search}${from.hash}`, previous: navigation.type === 'link' };
  setCurrent(origin);
  if (origin) history.replaceState({ ...history.state, [STATE_KEY]: origin }, '');
}

/** Where a document with no in-app origin closes to: Apps for an app's document, else the Library. */
export function documentFallback(document: { app_configuration_id?: string | null }): string {
  return document.app_configuration_id ? '/apps' : '/library';
}

/** The place a close goes to, for a link that shows it. */
export function documentReturnHref(origin: DocumentReturn | null, fallback: string): string {
  return origin?.href ?? fallback;
}

/** A short name for the place a close goes to. */
export function documentReturnLabel(href: string): string {
  const path = new URL(href, 'http://cognis.invalid').pathname;
  if (path === '/') return 'Dashboard';
  const area = path.split('/')[1];
  return ({ apps: 'Apps', store: 'Store', library: 'Library', chat: 'Chat', projects: 'Project', tasks: 'Tasks', schedules: 'Schedules', d: 'Document' } as Record<string, string>)[area] ?? 'Back';
}

/** Closes the document page on screen and returns to where it was opened from. */
export function leaveDocument(document: { app_configuration_id?: string | null }): void {
  returnTo(stored(), documentFallback(document));
}

/** Leaves the chat page on screen for the place it was opened from, or the chat list without one. */
export function leaveChat(): void {
  returnTo(stored(), '/chat');
}

function returnTo(origin: DocumentReturn | null, fallback: string): void {
  if (origin?.previous) {
    // The origin entry restores as it was left (scroll, open panels); Rich page entries sit on top of it.
    const depth = Number(history.state?.richIndex) || 0;
    history.go(-(depth + 1));
    return;
  }
  // The closed document's entry gives way to the place it returns to, so Back does not reopen it.
  void goto(documentReturnHref(origin, fallback), { replaceState: true });
}
