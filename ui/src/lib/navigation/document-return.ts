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

/**
 * The full-page document routes: the share link `/d/<id>`, the exact revision `/library/<kind>/<ref>`, and a
 * document of another instance, `/library/shared/<item>`.
 */
export function isDocumentPath(pathname: string): boolean {
  return /^\/d\/[^/]+$/.test(pathname) || /^\/library\/(?:artifact|deliverable|shared)\/[^/]+$/.test(pathname);
}

// SvelteKit rewrites `history.state` when a page loads, which drops the origin on a reload; the entry's own index survives, so the
// origin is kept under it in the session as well.
const sessionKey = (): string | null => {
  const index = history.state?.['sveltekit:history'];
  return index === undefined ? null : `${STATE_KEY}:${index}`;
};

function stored(): DocumentReturn | null {
  let value = history.state?.[STATE_KEY] as DocumentReturn | undefined;
  if (!value) {
    try {
      const key = sessionKey();
      value = key ? JSON.parse(sessionStorage.getItem(key) ?? 'null') ?? undefined : undefined;
    } catch {
      // Session storage can be unavailable: the origin then lives in the history entry alone.
    }
  }
  return value && typeof value.href === 'string' ? value : null;
}

/** A page opened as a new entry has no origin yet: whatever the session holds under its index belongs to an entry that is gone. */
function forgetSession(): void {
  try {
    const key = sessionKey();
    if (key) sessionStorage.removeItem(key);
  } catch {
    // See stored().
  }
}

function remember(origin: DocumentReturn): void {
  history.replaceState({ ...history.state, [STATE_KEY]: origin }, '');
  try {
    const key = sessionKey();
    if (key) sessionStorage.setItem(key, JSON.stringify(origin));
  } catch {
    // See stored().
  }
}

/** A chat page `/chat/<id>`: opened from the dashboard on a phone, it returns there like a document. */
export function isChatPath(pathname: string): boolean {
  return /^\/chat\/[^/]+$/.test(pathname) && pathname !== '/chat/new';
}

/** A task or schedule page: opened from the dashboard it returns there as well. */
function isItemPath(pathname: string): boolean {
  return /^\/(?:tasks|schedules)\/[^/]+$/.test(pathname) && pathname !== '/tasks/new' && pathname !== '/schedules/new';
}

const DASHBOARD_PATH = /^\/(?:projects\/[^/]+\/?)?$/;

/**
 * Whether a page belongs to the dashboard's context: the dashboard (main or a project's), and the pages opened from it. That is
 * what the phone's dock bar follows; the Chat app and the other areas reached from the menu are not part of it.
 */
export function isDashboardContext(url: Pick<URL, 'pathname'>, origin: DocumentReturn | null): boolean {
  if (DASHBOARD_PATH.test(url.pathname)) return true;
  return origin !== null && DASHBOARD_PATH.test(new URL(origin.href, 'http://cognis.invalid').pathname);
}

// A navigation the dock itself makes (a tap or swipe on the bar, a tile in its drawer) stays in the dashboard's context; it
// is claimed by the next recorded navigation, and only while it is fresh, so a navigation that never came does not leak.
const INTENT_MS = 3000;
let dashboardIntentAt = 0;

/** Below this viewport width the dock bar is the phone's (`PhoneDockBar`). */
export const PHONE_DOCK_WIDTH = 640;

/** Marks the navigation about to happen as the dock's: the page it opens keeps the dashboard return target of the page it leaves. */
export function keepDashboardContext(): void {
  dashboardIntentAt = Date.now();
}

/**
 * Opens what a notification points to the closest way: in the dashboard's context (its return target, the dock bar) when that
 * is where the person is, otherwise in the Chat app's route. It is a router navigation; the page never reloads.
 */
export function openNotificationTarget(href: string): void {
  if (isDashboardContext(window.location, latest)) keepDashboardContext();
  void goto(href);
}

/**
 * Records where a document, chat, task or schedule page was opened from; the app layout calls it after every navigation. On
 * a `phone` whatever a page of the dashboard's context opens stays in it, however it opens it (a tile of the dock bar, a link
 * or a card in the page, a search result): the item opens under the bar, as an open item, and returns to the dashboard.
 */
export function recordDocumentReturn(navigation: NavigationLike, phone = false): void {
  const intended = phone || Date.now() - dashboardIntentAt < INTENT_MS;
  dashboardIntentAt = 0;
  const to = navigation.to?.url;
  if (!to || !(isDocumentPath(to.pathname) || isChatPath(to.pathname) || isItemPath(to.pathname))) { setCurrent(null); return; }
  // Only a reload and Back or Forward return to an entry that may have kept its origin; any other navigation makes a new one.
  if (navigation.type !== 'enter' && navigation.type !== 'popstate') forgetSession();
  const existing = stored();
  if (existing) { setCurrent(existing); return; }
  const from = navigation.from?.url;
  let origin: DocumentReturn | null = null;
  // Back or Forward onto an entry without an origin, a first load and a reload keep none.
  // The share-link resolver `/s/<token>` only forwards to the document: that is a direct open too.
  if (navigation.type === 'popstate' || !from || from.pathname.startsWith('/s/')) origin = null;
  // The dock switches between open items: the page it opens returns where the page it leaves returns.
  else if (intended && from.pathname !== to.pathname && latest && isDashboardContext(from, latest)) origin = { href: latest.href, previous: false };
  // Moving between chats inside the chat page keeps its own navigation (the conversation list).
  else if (isChatPath(to.pathname) && from.pathname !== to.pathname && from.pathname.startsWith('/chat')) origin = null;
  // A hash or query change inside the same document keeps its origin, one entry further away.
  else if (from.pathname === to.pathname) origin = latest && { href: latest.href, previous: false };
  // Only a followed link is known to push: a programmatic open may have replaced the entry before it.
  else origin = { href: `${from.pathname}${from.search}${from.hash}`, previous: navigation.type === 'link' };
  setCurrent(origin);
  if (origin) remember(origin);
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

/** Closes the document or chat page on screen for its origin, or for `fallback` without one (the edge swipe back). */
export function leaveTo(fallback: string): void {
  returnTo(stored(), fallback);
}

// The document page on screen can refuse to be left (unsaved changes): a Close asks it before taking its item out.
let pageLeaveGuard: (() => boolean) | null = null;
export function registerPageLeaveGuard(guard: () => boolean): () => void {
  pageLeaveGuard = guard;
  return () => { if (pageLeaveGuard === guard) pageLeaveGuard = null; };
}
/** Whether the page on screen may be left; asking may show its own confirmation. */
export function confirmPageLeave(): boolean {
  return pageLeaveGuard?.() ?? true;
}

// The phone's dock bar closes the open item whose page is on screen; it is registered while the bar is shown.
let closeOpenItem: (() => Promise<void>) | null = null;
export function registerCloseOpenItem(close: () => Promise<void>): () => void {
  closeOpenItem = close;
  return () => { if (closeOpenItem === close) closeOpenItem = null; };
}

/**
 * The × of a document page. Where the dock bar runs (the dashboard's context on a phone) it is the bar's Close: the item
 * leaves the open set and the page goes back to its dashboard. Elsewhere it leaves for where the document was opened from.
 */
export function closeDocument(document: { app_configuration_id?: string | null }): void {
  if (closeOpenItem) void closeOpenItem();
  else leaveDocument(document);
}

/** Leaves the chat page on screen for the place it was opened from, or the chat list without one. */
export function leaveChat(): void {
  returnTo(stored(), '/chat');
}

// The phone's dock bar closes a chat's open item without leaving the page; registered while the bar is shown.
let closeOpenChat: ((conversationId: string) => Promise<void>) | null = null;
export function registerCloseOpenChat(close: (conversationId: string) => Promise<void>): () => void {
  closeOpenChat = close;
  return () => { if (closeOpenChat === close) closeOpenChat = null; };
}

/**
 * The way back from a child conversation (an agent's managed conversation) to its parent, in the dashboard's context: the
 * child is part of its parent's open item, so leaving it leaves nothing open behind, and Back does not return to it.
 */
export function leaveChildConversation(childId: string, parentId: string): void {
  void closeOpenChat?.(childId);
  keepDashboardContext();
  void goto(`/chat/${encodeURIComponent(parentId)}`, { replaceState: true });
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
