import { derived, writable } from 'svelte/store';
import { api } from '$lib/api/client';
import { dashboardRealtimeLoads } from '$lib/dashboard/realtime';
import { visibleIssues } from '$lib/dashboard/notices';
import { navigationAttention } from '$lib/navigation-attention';
import { userPreferences } from '$lib/stores/userPreferences';
import { providerNoticeIssues } from '$lib/provider-notices';
import { auth } from '$lib/stores/auth';
import { inbox } from '$lib/stores/inbox';
import { workspaceHealth } from '$lib/system';
import type { NavigationSummary } from '$lib/types/api';
import { wsClient, wsState } from '$lib/ws/client';

export const navigationSummary = writable<NavigationSummary | null>(null);
export const navigationBadges = derived(
  [navigationSummary, inbox, workspaceHealth, auth, userPreferences],
  ([summary, inboxState, health, authState, preferences]) => navigationAttention(
    authState.status === 'authenticated' ? summary : null,
    authState.status === 'authenticated' ? inboxState.unreadCount : 0,
    // The badge counts what the dashboard lists: a notice the person dismissed stays out of it.
    authState.status === 'authenticated'
      ? visibleIssues(providerNoticeIssues(health.health), preferences.display.dismissed_notices, Date.now())
      : [],
  ),
);

/** Server events can arrive several times per second while agents run. */
const EVENT_REFRESH_INTERVAL_MS = 3_000;
/** A failed read is retried at this pace until one succeeds; a working read needs no timer. */
const FAILED_READ_RETRY_MS = 60_000;

/** The authenticated shell owns the lifecycle; each account gets its own request fence. */
export function startNavigationAttention(): () => void {
  let context: { email: string; busy: boolean; dirty: boolean; requestedAt: number } | null = null;
  let stopped = false;
  let debounce: number | null = null;
  let retry: number | null = null;

  async function refresh(): Promise<void> {
    const current = context;
    if (!current || stopped) return;
    current.dirty = true;
    if (current.busy || document.visibilityState !== 'visible') return;
    current.busy = true;
    current.dirty = false;
    current.requestedAt = Date.now();
    try {
      const summary = await api.dashboard.navigationSummary();
      if (context === current && !stopped && !current.dirty) navigationSummary.set(summary);
    } catch {
      // Keep the last successful count on transient/offline errors and read again later: a quiet
      // socket may bring no event that would.
      if (context === current && !stopped && retry === null) {
        retry = window.setTimeout(() => { retry = null; void refresh(); }, FAILED_READ_RETRY_MS);
      }
    } finally {
      current.busy = false;
      // Changes during the request are read once more, at the event pace.
      if (current.dirty && context === current && !stopped) scheduleRefresh();
    }
  }

  function scheduleRefresh(): void {
    if (!context) return;
    context.dirty = true;
    if (debounce !== null) return;
    const delay = Math.max(200, context.requestedAt + EVENT_REFRESH_INTERVAL_MS - Date.now());
    debounce = window.setTimeout(() => {
      debounce = null;
      // A focus read may have run since this was scheduled; keep the pace from it.
      if (context && Date.now() < context.requestedAt + EVENT_REFRESH_INTERVAL_MS) scheduleRefresh();
      else void refresh();
    }, delay);
  }

  const stopAuth = auth.subscribe((state) => {
    const email = state.status === 'authenticated' ? state.user?.email ?? null : null;
    if (email === (context?.email ?? null)) return;
    context = email ? { email, busy: false, dirty: false, requestedAt: 0 } : null;
    navigationSummary.set(null);
    void refresh();
  });
  const stopEvents = wsClient.subscribe((event) => {
    if (
      dashboardRealtimeLoads(event.type, 'reason' in event ? event.reason : undefined).length
      || (event.type === 'scope_invalidated' && event.reason === 'executor_state_changed')
      || event.type === 'inbox_changed'
    ) scheduleRefresh();
  });
  let previousStatus = '';
  let connectedBefore = false;
  const stopState = wsState.subscribe((state) => {
    // Events may have been missed while disconnected. The first connection has missed none:
    // the read that starts with the shell already covers it.
    if (state.status === 'connected' && previousStatus !== 'connected') {
      if (connectedBefore) scheduleRefresh();
      connectedBefore = true;
    }
    previousStatus = state.status;
  });
  // A dismissed or restored notice changes what the dashboard badge counts on the server.
  let dismissedSeen: string | null = null;
  const stopDismissals = userPreferences.subscribe((preferences) => {
    const seen = JSON.stringify(Object.keys(preferences.display.dismissed_notices).sort());
    if (dismissedSeen !== null && seen !== dismissedSeen) scheduleRefresh();
    dismissedSeen = seen;
  });
  // Events keep an open window current; a reconnect or a return to the window reads again.
  const onFocus = () => { void refresh(); };
  window.addEventListener('focus', onFocus);
  document.addEventListener('visibilitychange', onFocus);
  return () => {
    stopped = true;
    context = null;
    stopAuth();
    stopEvents();
    stopState();
    stopDismissals();
    if (debounce !== null) window.clearTimeout(debounce);
    if (retry !== null) window.clearTimeout(retry);
    window.removeEventListener('focus', onFocus);
    document.removeEventListener('visibilitychange', onFocus);
    navigationSummary.set(null);
  };
}
