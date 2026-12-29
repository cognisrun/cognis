<script lang="ts">
  import '../app.css';

  import type { Snippet } from 'svelte';
  import { onMount, setContext, untrack } from 'svelte';
  import { page } from '$app/stores';
  import { goto, afterNavigate, beforeNavigate } from '$app/navigation';
  import { installNativeRuntime } from '$lib/native/runtime';
  import { isNativeHost, isWorkspaceReplica, postNative, forwardNativeReference } from '$lib/native/host';
  import { auth } from '$lib/stores/auth';
  import { startUserPreferences } from '$lib/stores/userPreferences';
  import { startAppearance } from '$lib/theme/appearance';
  import { wsClient } from '$lib/ws/client';
  import { DOCUMENT_WATCH, type DocumentWatcher } from '$lib/components/rich/live-data';
  import { startInbox } from '$lib/stores/inbox';
  import { installOfflineSession } from '$lib/offline/session';

  import PwaBanner from '$lib/components/PwaBanner.svelte';
  import UpdateOffer from '$lib/components/UpdateOffer.svelte';
  import AppScreenBoundary from '$lib/components/AppScreenBoundary.svelte';
  import { installSelectionCopy } from '$lib/selection-copy';
  import { installFind, invalidateFindContext } from '$lib/find';
  import { installLazyCodeHighlighting } from '$lib/syntax/lazy-highlight';
  import { registerServiceWorker } from '$lib/stores/pwa';
  import { provideCognisRefElement } from '$lib/cognis-ref';
  // Every page of the app, including native pinned chats, shows IDs in Markdown as chips; the
  // account-less standalone export (its own entry) keeps them as written.
  provideCognisRefElement(() => import('$lib/cognis-ref-element'));
  // Subscribe so visualViewport-backed CSS vars are published as soon as
  // the shell mounts.
  import { viewportMetrics } from '$lib/stores/viewport';

  let { children }: { children: Snippet } = $props();
  setContext('reader-app-icon', () => import('$lib/components/rich/RichAppIcon.svelte'));
  setContext<DocumentWatcher>(DOCUMENT_WATCH, (viewId, id, mode, changed, accessorConversationId) => {
    const unsubscribe = wsClient.subscribe(event => {
      if (event.type === 'document_changed' && event.view_id === viewId) changed(event);
    });
    const unwatch = wsClient.watchDocument(viewId, id, mode, accessorConversationId);
    return () => { unwatch(); unsubscribe(); };
  });
  const publicFeedback = $derived($page.url.pathname === '/feedback' || $page.url.pathname.startsWith('/s/'));
  let mounted = $state(false);
  onMount(() => { mounted = true; });
  beforeNavigate((navigation) => {
    if (navigation.type === 'link' && navigation.to && forwardNativeReference(navigation.to.url)) navigation.cancel();
  });
  afterNavigate(({ to }) => {
    invalidateFindContext();
    if (to) postNative('route', { path: to.url.pathname + to.url.search });
  });

  $effect(() => {
    if (!mounted) return;
    if (publicFeedback) {
      // Public hydration does not depend on private session setup or source loading.
      (window as Window & { __cognisStartupRecoverySuccess?: () => void }).__cognisStartupRecoverySuccess?.();
      const uninstall = installSelectionCopy();
      const stopViewport = viewportMetrics.subscribe(() => {});
      return () => { uninstall(); stopViewport(); };
    }
    return untrack(() => {
    if (isNativeHost()) installOfflineSession();
    (window as Window & { __cognisStartupRecoverySuccess?: () => void }).__cognisStartupRecoverySuccess?.();
    if (!isNativeHost()) void registerServiceWorker();
    const stopAppearance = startAppearance();
    const stopNative = installNativeRuntime(goto);
    const stopPreferences = startUserPreferences();
    const stopInbox = isNativeHost() && !isWorkspaceReplica() ? startInbox() : () => {};
    const stopAuth = isNativeHost() ? auth.subscribe((state) => {
      if (state.status === 'authenticated' && !state.provisional && !isWorkspaceReplica()) wsClient.connect();
      else if (state.status === 'anonymous') wsClient.disconnect();
    }) : () => {};
    if (isNativeHost()) void auth.bootstrap();
    const uninstallSelectionCopy = installSelectionCopy();
    const uninstallFind = installFind();
    const uninstallCodeHighlighting = installLazyCodeHighlighting();
    // Keep subscription alive.
    const unsub = viewportMetrics.subscribe(() => {});
    return () => {
      stopNative();
      stopPreferences();
      stopAppearance();
      stopInbox();
      stopAuth();
      if (isNativeHost()) wsClient.disconnect();
      uninstallSelectionCopy();
      uninstallFind();
      uninstallCodeHighlighting();
      unsub();
    };
    });
  });
</script>

{#if !isNativeHost() && !publicFeedback}<PwaBanner /><UpdateOffer />{/if}
<AppScreenBoundary>{@render children()}</AppScreenBoundary>
