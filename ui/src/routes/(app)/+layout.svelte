<script lang="ts">
  import { request } from '$lib/api/client';
  import { installFeedbackTransport } from '$lib/feedback/transport';
  installFeedbackTransport(request);
  import { provideDocumentChatV2, provideDocumentPeopleLoader } from '$lib/document-sharing-context';
  provideDocumentPeopleLoader(() => import('$lib/components/rich/DocumentPeopleAccess.svelte'));
  provideDocumentChatV2(() => import('$lib/components/rich/document-chat-v2-entry').then(entry => entry.loadDocumentChatV2()));
  import { provideContentImageResolver } from '$lib/content-images';
  import { signedContentImageUrl } from '$lib/attachments/content-image-urls';
  provideContentImageResolver(signedContentImageUrl);
  import { provideConversationChooser } from '$lib/feedback/conversation-chooser';
  provideConversationChooser(() => import('$lib/components/feedback/ConversationChooser.svelte'));
  import { provideConversationOpener } from '$lib/feedback/conversation-opener';
  provideConversationOpener(({ conversationId, ...rest }) =>
    openMiniChat({ href: `/chat/${encodeURIComponent(conversationId)}`, ...rest }));
  import { provideDocumentExplainer } from '$lib/feedback/document-explainer';
  provideDocumentExplainer((...args) => import('$lib/side-threads/document-explain').then(module => module.explainDocument(...args)));
  import CognisLogo from '$lib/components/CognisLogo.svelte';
  import PaletteHost from '$lib/components/palette/PaletteHost.svelte';
  import QuickChatHost from '$lib/components/chat/QuickChatHost.svelte';
  import DeferredView from '$lib/components/DeferredView.svelte';
  import { closeMiniChat, miniChatRequest, openMiniChat, type MiniChatRequest } from '$lib/chat/mini-chat';
  import { openHrefInWorkspace } from '$lib/dashboard/launcher';
  import { isMobile } from '$lib/stores/viewport';
  /** A mini chat's conversation as a window, or its page on a phone (which returns to here). */
  function openMiniChatAsWindow(request: MiniChatRequest): void {
    closeMiniChat();
    void ($isMobile ? goto(request.href) : openHrefInWorkspace(request.href));
  }
  import TaskDetailsHost from '$lib/components/tasks/TaskDetailsHost.svelte';
  import Search from 'lucide-svelte/icons/search';
  let commandPalette = $state<PaletteHost>();
  import { afterNavigate, goto } from '$app/navigation';
  import { page } from '$app/stores';
  import { PHONE_DOCK_WIDTH, documentReturn, isDashboardContext, leaveTo, openNotificationTarget, recordDocumentReturn } from '$lib/navigation/document-return';
  import { backTarget, edgeBack } from '$lib/gestures/edge-back';
  import { coveringOverlayActive } from '$lib/stores/overlays';
  import { recordRecentItem } from '$lib/dashboard/recent-items';
  afterNavigate((navigation) => {
    recordDocumentReturn(navigation, window.innerWidth < PHONE_DOCK_WIDTH);
    // A reload or Back onto a page is not a new open.
    if (navigation.to && navigation.type !== 'popstate') {
      recordRecentItem(`${navigation.to.url.pathname}${navigation.to.url.search}`);
    }
  });
  import { provideUsageHistory } from '$lib/usage/history.svelte';
  import type { Snippet } from 'svelte';
  import { onMount, tick, untrack } from 'svelte';
  import { availableNavigationItems, navigationItemActive, navigationItems } from '$lib/navigation';
import ChevronsLeft from 'lucide-svelte/icons/chevrons-left';
import ChevronsRight from 'lucide-svelte/icons/chevrons-right';
import Menu from 'lucide-svelte/icons/menu';
import RefreshCw from 'lucide-svelte/icons/refresh-cw';
import X from 'lucide-svelte/icons/x';

  import ToastViewport from '$lib/components/ToastViewport.svelte';
  import InboxBell from '$lib/components/InboxBell.svelte';
  import { startInbox } from '$lib/stores/inbox';
  import NavigationAttentionBadge from '$lib/components/NavigationAttentionBadge.svelte';
  import { navigationBadges, startNavigationAttention } from '$lib/stores/navigationAttention';
  import { startLegacyConversationPinMigration } from '$lib/dashboard/legacy-conversation-pins';
  import { isNativeHost, isWorkspaceReplica } from '$lib/native/host';
  import ConnectionBanner from '$lib/components/ConnectionBanner.svelte';
  import { observeConnectionNotice } from '$lib/connection-notice-layout';
  import { deviceDataReady, deviceDataError, installOfflineSession } from '$lib/offline/session';

  // Before child pages mount: they read the per-user offline cache on open.
  installOfflineSession();
  import ConfirmDialog from '$lib/components/ui/ConfirmDialog.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { adaptiveBottomInset } from '$lib/actions/adaptiveBottomInset';
  import { edgeSwipe } from '$lib/actions/edgeSwipe';
  import { scrollPersist } from '$lib/actions/scrollPersist';
  import { sidebarTooltip } from '$lib/actions/sidebarTooltip';
  // Loaded after the first paint: the dock tiles stay off the chat's critical path.
  let PhoneDockBar = $state<typeof import('$lib/components/PhoneDockBar.svelte').default | null>(null);
  import LoadingState from '$lib/components/LoadingState.svelte';
  import { auth, readLastVerifiedUser } from '$lib/stores/auth';
  import { mobileNavOpen as mobileNavOpenStore, mobileNavOpenSignal } from '$lib/stores/mobileNav';
   import { resetOverlayState } from '$lib/stores/overlays';
  import { usageAnalyticsEnabled, workspaceHealth } from '$lib/system';
  const visibleNavigation = $derived(availableNavigationItems($usageAnalyticsEnabled));
  const settingsItem = navigationItems.find((item) => item.href === '/settings')!;
  import { wsClient, wsState } from '$lib/ws/client';
  import { invalidateAllWorkScopes, invalidateWorkFromSocket } from '$lib/work/workViewState';
  import { userPreferences } from '$lib/stores/userPreferences';
  import { keymapProfile } from '$lib/rich/keymap';

  let { children }: { children: Snippet } = $props();
  // Every app answers to the person's keyboard profile, kept with their preferences.
  $effect(() => keymapProfile.set($userPreferences.display.keymap));
  const usageHistory = provideUsageHistory(() => $page.state);
  export const snapshot = usageHistory;

  let bootstrapped = $state(false);
  let mobileNavOpen = $state(false);
  let sidebarCollapsed = $state(false);
  let mobileHeaderEl = $state<HTMLElement | null>(null);
  let connectionNoticeSlotEl = $state<HTMLElement | null>(null);
  let workspaceRunning = false;
  let workspaceLoadingSlow = $state(false);
  let workspaceLoadingSlowTimer: number | null = null;
  // Binding the account's device storage takes a few frames on a start; a label flashed for that
  // long reads as a reload, so it shows only when binding is actually slow.
  let preparingVisible = $state(false);
  $effect(() => {
    if ($deviceDataReady || $deviceDataError) {
      preparingVisible = false;
      return;
    }
    const timer = window.setTimeout(() => { preparingVisible = true; }, 1_000);
    return () => window.clearTimeout(timer);
  });
  // Likewise while a returning account is resumed from the device (app.html hides the splash for it).
  let loadingVisible = $state(readLastVerifiedUser() === null);
  $effect(() => {
    if (loadingVisible) return;
    const timer = window.setTimeout(() => { loadingVisible = true; }, 1_000);
    return () => window.clearTimeout(timer);
  });

  function openMobileNav(): void {
    mobileNavOpen = true;
  }

  function closeMobileNav(): void {
    mobileNavOpen = false;
  }

  async function openMobileSearch(): Promise<void> {
    closeMobileNav();
    // Release the drawer's focus trap before opening the palette.
    await tick();
    await commandPalette?.show();
  }

  // Mirror the local mobileNavOpen state into the shared store so
  // child routes (chat detail) can read it and gate their own swipe
  // gestures. The layout is the sole writer; readers treat the store
  // as read-only and call `requestOpenMobileNav()` to open the drawer.
  $effect(() => {
    mobileNavOpenStore.set(mobileNavOpen);
  });

  // Edge-swipe handlers. The `edgeSwipe` action owns the gesture
  // detection (touch + pointer) and prevents iOS from claiming the
  // bezel swipe for native back/forward navigation. Left edge opens
  // the mobile nav drawer on non-chat routes; right edge closes it
  // (active everywhere, including chat detail, so the user can always
  // swipe right to dismiss the open drawer).
  function handleLeftEdgeSwipe(): void {
    if (mobileNavOpen) return;
    openMobileNav();
  }

  function handleRightEdgeSwipe(): void {
    if (!mobileNavOpen) return;
    closeMobileNav();
  }

  function restoreSidebarState(): void {
    if (typeof window === 'undefined') return;
    const stored = window.localStorage.getItem('cognis-sidebar-collapsed');
    if (stored !== null) {
      sidebarCollapsed = stored === '1';
    } else {
      // Default: collapsed below lg (1024px). On desktop chat routes, also
      // start collapsed so the conversation view gets more width by default.
      sidebarCollapsed = window.innerWidth < 1024 || $page.url.pathname.startsWith('/chat/');
    }
  }

  function toggleSidebar(): void {
    sidebarCollapsed = !sidebarCollapsed;
    if (typeof window !== 'undefined') {
      window.localStorage.setItem('cognis-sidebar-collapsed', sidebarCollapsed ? '1' : '0');
    }
  }

  // Sidebar state is fully controlled by the explicit collapse toggle.
  // The previous design also expanded on hover, but that made the
  // desktop layout shift every time the user moved their cursor across
  // the left edge. Users can see icon labels via the native `title`
  // tooltip when collapsed, and expand via the chevron button when
  // they want the full labels.
  let sidebarExpanded = $derived(!sidebarCollapsed);

  function currentTitle(url: URL): string {
    return navigationItems.find((item) => navigationItemActive(item.href, url))?.label ?? 'Workspace';
  }

  function setShellOffsetVariable(name: string, value: number): void {
    if (typeof document === 'undefined') return;
    document.documentElement.style.setProperty(name, `${Math.max(0, Math.round(value))}px`);
  }

  function syncMobileHeaderOffset(): void {
    if (typeof window === 'undefined') return;
    const shouldReserve = showMobileHeader && window.innerWidth < 1024;
    setShellOffsetVariable('--app-shell-top-offset', shouldReserve ? mobileHeaderEl?.offsetHeight ?? 0 : 0);
  }

  $effect(() => {
    const element = connectionNoticeSlotEl;
    if (!element) return;
    return observeConnectionNotice(element, (height) => {
      setShellOffsetVariable('--app-shell-notice-height', height);
    });
  });

  let isChatRoute = $derived($page.url.pathname.startsWith('/chat'));
  let isChatDetailRoute = $derived(/^\/chat\/[^/]+/.test($page.url.pathname));
  let isChatWindowMode = $derived(isChatDetailRoute && $page.url.searchParams.get('window') === '1');
  let isProjectWindowMode = $derived(/^\/projects\/[^/]+\/?$/.test($page.url.pathname) && $page.url.searchParams.get('window') === '1');
  let isDeliverableWindowMode = $derived(/^\/library\/deliverable\/[^/]+\/?$/.test($page.url.pathname) && $page.url.searchParams.get('window') === '1');
  let isWindowMode = $derived(isChatWindowMode || isProjectWindowMode || isDeliverableWindowMode);
  let isDashboardRoute = $derived($page.url.pathname === '/');
  // The phone's dock belongs to the dashboard's context: the dashboard and the pages opened from it. The Chat app and the other
  // areas reached from the menu have none.
  let inDashboardContext = $derived(isDashboardContext($page.url, $documentReturn));
  // A page with a back target goes back from the left edge; the other pages open the navigation there.
  let swipeBack = $derived(
    isWindowMode || $page.url.searchParams.get('window') === '1'
      ? null
      : backTarget($page.url.pathname, $page.url.searchParams, $documentReturn)
  );
  function swipeBackNow(): void {
    if (!swipeBack) return;
    if (swipeBack.kind === 'origin') leaveTo(swipeBack.fallback);
    else void goto(swipeBack.href, { replaceState: true });
  }
  // A document page is its docked full view, portaled to the body: it is the page that follows the finger.
  const dockedPageSurface = (): HTMLElement | null => document.querySelector<HTMLElement>('.rich-full[data-dock-inset]');
  let showMobileHeader = $derived(!isChatDetailRoute && !isWindowMode);
  let shouldReserveBottomTabSpace = $derived(!isChatDetailRoute && !isWindowMode);
  let contentShellClass = $derived.by(() => {
    if (isChatWindowMode) {
      return 'min-h-0 min-w-0 flex-1 overflow-hidden';
    }
    if (isChatRoute) {
      return `min-h-0 min-w-0 flex-1 overflow-hidden ${
        showMobileHeader
          ? 'pt-[var(--app-shell-top-offset,0px)] lg:pt-0'
          : 'app-chat-mobile-safe-top lg:pt-0'
      }`;
    }
    // The dashboard is the one non-chat route with a viewport-bounded desktop/
    // tablet layout: at md+ this scroll surface should never need to scroll
    // because ControlCenter fills it exactly (fixed chrome, internal list
    // scrolling). It keeps `overflow-y-auto` (rather than `overflow-hidden`)
    // so it still degrades safely if content ever exceeds the viewport, and
    // narrow/phone widths keep the natural page-scroll behavior below md.
    const dashboardMdLayout = isDashboardRoute ? 'md:flex md:h-full md:min-h-0 md:flex-col' : '';
    return `min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-hidden overscroll-contain px-3 sm:px-4 lg:px-0 ${dashboardMdLayout} pt-3 lg:pt-0`;
  });

  // Non-chat routes drop the shell's right padding so the data-app-content
  // scroll surface reaches the viewport right edge (no decorative scrollbar
  // gutter). Chat detail/window mode keep symmetric left/right padding so
  // their layout is not regressed to an asymmetric one-sided gutter.
  let shellSpacingClass = $derived(
    isChatRoute
      ? 'app-chat-shell-safe lg:gap-4 lg:px-4'
      : 'app-shell-safe-block lg:gap-4 lg:pl-4'
  );

  $effect(() => {
    if (typeof window === 'undefined') return;
    void showMobileHeader;
    void mobileHeaderEl;
    const rafId = window.requestAnimationFrame(syncMobileHeaderOffset);
    return () => window.cancelAnimationFrame(rafId);
  });

  $effect(() => {
    if (typeof ResizeObserver === 'undefined') return;
    const element = mobileHeaderEl;
    if (!element) {
      syncMobileHeaderOffset();
      return;
    }
    const observer = new ResizeObserver(syncMobileHeaderOffset);
    observer.observe(element);
    return () => observer.disconnect();
  });

  function startWorkspace(): void {
    if (isNativeHost()) return;
    if (workspaceRunning) return;
    workspaceRunning = true;
    wsClient.connect();
    workspaceHealth.start();
  }

  function stopWorkspace(): void {
    if (isNativeHost()) return;
    if (!workspaceRunning) return;
    workspaceRunning = false;
    wsClient.disconnect();
    workspaceHealth.stop();
  }

  function clearWorkspaceLoadingSlowTimer(): void {
    if (workspaceLoadingSlowTimer !== null) {
      window.clearTimeout(workspaceLoadingSlowTimer);
      workspaceLoadingSlowTimer = null;
    }
  }

  function startAuthBootstrap(): void {
    bootstrapped = false;
    workspaceLoadingSlow = false;
    clearWorkspaceLoadingSlowTimer();
    void auth.bootstrap().finally(() => {
      bootstrapped = true;
    });
  }

  function retryWorkspaceLoad(): void {
    startAuthBootstrap();
  }

  // Like the connection banner, a brief reconnect after a connection (an app resume, a network
  // handover) keeps showing Connected; a persisting outage shows after the same delay.
  const WS_STATUS_SETTLE_MS = 2_500;
  let shownWs = $state({ status: $wsState.status, offline: $wsState.offline });
  // Counted from the moment the socket left Connected, not from its latest retry.
  let wsLeftConnectedAt: number | null = null;
  $effect(() => {
    const next = { status: $wsState.status, offline: $wsState.offline };
    if (next.status === 'connected' || untrack(() => shownWs.status) !== 'connected') {
      wsLeftConnectedAt = null;
      shownWs = next;
      return;
    }
    wsLeftConnectedAt ??= Date.now();
    const timer = window.setTimeout(() => { shownWs = next; }, Math.max(0, wsLeftConnectedAt + WS_STATUS_SETTLE_MS - Date.now()));
    return () => window.clearTimeout(timer);
  });

  function websocketStatusLabel(): string {
    if (shownWs.status === 'connected') return 'Connected';
    if (shownWs.offline) return 'Offline';
    if (shownWs.status === 'stalled') return 'Disconnected';
    if (shownWs.status === 'reconnecting') return 'Reconnecting';
    if (shownWs.status === 'connecting') return 'Connecting';
    return 'Idle';
  }

  function websocketStatusTone(): string {
    if (shownWs.status === 'connected') return 'bg-success';
    if (shownWs.status === 'stalled') return 'bg-danger';
    return 'bg-accent';
  }

  onMount(() => {
    void import('$lib/components/PhoneDockBar.svelte').then((module) => { PhoneDockBar = module.default; });
    const stopPinMigration = isWorkspaceReplica() ? () => {} : startLegacyConversationPinMigration();
    const stopInbox = isNativeHost() ? () => {} : startInbox();
    const stopNavigationAttention = isWorkspaceReplica() ? () => {} : startNavigationAttention();
    restoreSidebarState();
    startAuthBootstrap();

     window.addEventListener('resize', syncMobileHeaderOffset);
    const handleServiceWorkerMessage = (event: MessageEvent): void => {
      const data = event.data as { type?: unknown; url?: unknown } | null;
      if (data?.type !== 'OPEN_NOTIFICATION_TARGET' || typeof data.url !== 'string') return;
      const target = new URL(data.url, window.location.origin);
      if (target.origin !== window.location.origin) return;
      openNotificationTarget(`${target.pathname}${target.search}${target.hash}`);
    };
    navigator.serviceWorker?.addEventListener('message', handleServiceWorkerMessage);

    // Pages that hide the global mobile header (chat detail) use this
    // signal to open the main nav drawer from their own hamburger button.
    let firstSignal = true;
    const unsubscribeMobileNav = mobileNavOpenSignal.subscribe(() => {
      if (firstSignal) {
        firstSignal = false;
        return;
      }
      openMobileNav();
    });
    const unsubscribeWork = wsClient.subscribe((event) => {
      if (event.type === 'work_invalidated') invalidateWorkFromSocket(event);
    });
    let previousWsStatus = $wsState.status;
    const unsubscribeWsState = wsState.subscribe((state) => {
      if (state.status === 'connected' && (previousWsStatus === 'reconnecting' || previousWsStatus === 'stalled')) {
        invalidateAllWorkScopes();
      }
      previousWsStatus = state.status;
    });

    return () => {
      stopPinMigration();
      stopInbox();
      stopNavigationAttention();
      resetOverlayState();
       window.removeEventListener('resize', syncMobileHeaderOffset);
      navigator.serviceWorker?.removeEventListener('message', handleServiceWorkerMessage);
      setShellOffsetVariable('--app-shell-top-offset', 0);
      unsubscribeMobileNav();
      unsubscribeWork();
      unsubscribeWsState();
      clearWorkspaceLoadingSlowTimer();
      stopWorkspace();
    };
  });

  $effect(() => {
    if (typeof window === 'undefined') return;
    const loadingWorkspace = $auth.status !== 'authenticated' && (!bootstrapped || $auth.status === 'loading');
    if (!loadingWorkspace) {
      workspaceLoadingSlow = false;
      clearWorkspaceLoadingSlowTimer();
      return;
    }
    if (workspaceLoadingSlowTimer !== null) return;
    workspaceLoadingSlowTimer = window.setTimeout(() => {
      workspaceLoadingSlowTimer = null;
      workspaceLoadingSlow = true;
    }, 10_000);
  });

  $effect(() => {
    if (!bootstrapped) {
      return;
    }

    if ($auth.status === 'authenticated') {
      // A screen shown from the last verified account connects once the server confirmed it; a resume that is
      // confirming again keeps its socket, which reconnects by itself.
      if (!$auth.provisional) {
        startWorkspace();
        // Connect again after a resume's confirmation: reconnect attempts made while it was pending were held.
        wsClient.connect();
      }
      return;
    }

     stopWorkspace();
     if ($auth.status !== 'anonymous') return;
    // Another window changed the account, server or login: the place on screen belonged to the
    // old one, so the next sign-in opens home.
    if ($auth.ended === 'changed') {
      void goto('/login', { replaceState: true });
      return;
    }
     const returnTo = `${$page.url.pathname}${$page.url.search}`;
    void goto(`/login?returnTo=${encodeURIComponent(returnTo)}`, { replaceState: true });
  });

  async function handleLogout(): Promise<void> {
    await auth.logout();
    wsClient.disconnect();
    await goto('/login', { replaceState: true });
  }
</script>

<svelte:head>
  <title>{currentTitle($page.url)} · Cognis</title>
</svelte:head>

<!-- The account's screens exist only while it is signed in: signed out, they would run for an
     account that is gone while the redirect to sign-in is pending. -->
<!-- The last verified account's screen shows at once on a cold start and stays through a resume while the server
     confirms it (auth `provisional`); a rejected session or another account ends it. -->
{#if $auth.status !== 'authenticated'}
  <div class="app-fullscreen-safe mx-auto flex max-w-5xl items-center justify-center">
    {#if workspaceLoadingSlow}
      <section class="mx-4 max-w-md rounded-3xl border border-accent/30 bg-accent-subtle px-6 py-8 text-center text-sm text-accent shadow-card">
        <p class="font-medium">Workspace is still loading.</p>
        <p class="mt-2 text-accent/80">The app shell is taking longer than expected to restore your session.</p>
        <div class="mt-5 flex justify-center">
          <Button variant="secondary" onclick={retryWorkspaceLoad}>Retry</Button>
        </div>
      </section>
    {:else if loadingVisible}
      <LoadingState label="Loading workspace" description="Restoring your Cognis session and preparing the UI shell." />
    {/if}
  </div>
{:else}
  <a class="skip-link" href="#main-content">Skip to content</a>
  <ToastViewport />
  <ConfirmDialog />
  <PaletteHost bind:this={commandPalette} />
  <QuickChatHost />
  {#if $miniChatRequest}
    {@const mini = $miniChatRequest}
    <!-- The mini chat loads on first open, off the critical path. -->
    <DeferredView load={() => import('$lib/components/chat-surface/ChatPanel.svelte').then((module) => module.default)} label="">
      {#snippet children(ChatPanel)}
        {#key mini.id}
          <ChatPanel conversationId={mini.conversationId} sideThreadId={mini.sideThreadId ?? null} workItemId={mini.workItemId ?? null} title={mini.title}
            context={mini.context ?? ''} anchor={mini.anchor} onClose={closeMiniChat}
            onOpenAsWindow={mini.sideThreadId ? undefined : () => openMiniChatAsWindow(mini)} />
        {/key}
      {/snippet}
    </DeferredView>
  {/if}
  <TaskDetailsHost />
  <div class="app-shell-viewport app-viewport-frame fixed inset-x-0 overflow-hidden overscroll-none bg-chrome flex flex-col">
    <div bind:this={connectionNoticeSlotEl} class="max-h-[50%] shrink-0 overflow-y-auto" data-testid="connection-notice-slot">
      <ConnectionBanner />
    </div>
    <div class={`flex min-h-0 flex-1 w-full min-w-0 overflow-hidden ${shellSpacingClass}`}>
      {#if !isWindowMode}
      <aside
        class={`mb-3 hidden min-h-0 shrink-0 overflow-hidden whitespace-nowrap rounded-3xl border border-separator/80 bg-chrome shadow-card transition-all duration-200 ease-in-out lg:flex lg:flex-col lg:justify-between ${sidebarExpanded ? 'w-64 p-4' : 'w-14 p-2'}`}
      >
        <div class="min-w-0 min-h-0 flex-1 overflow-y-auto">
          <div class="border-b border-separator/80 pb-4">
            <a
              class={`group flex w-full min-w-0 items-center rounded-xl transition-colors hover:bg-raised/60 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-accent ${sidebarExpanded ? 'gap-3 px-2 py-2' : 'justify-center py-1'}`}
              href="/"
              aria-label="Open Dashboard"
              data-testid="sidebar-logo-link"
            >
              <CognisLogo class={sidebarExpanded ? 'h-10 w-10' : 'h-8 w-8'} />
              {#if sidebarExpanded}
                <span data-wordmark class="min-w-0 truncate text-sm font-semibold uppercase tracking-[0.25em] text-accent group-hover:text-accent-hover">Cognis</span>
              {/if}
            </a>
          </div>

          <!--
            Nav links. When the sidebar is collapsed each link uses the
            \`sidebarTooltip\` action, which renders the label as a
            \`position: fixed\` element appended to \`document.body\`.
            That way the tooltip is not a descendant of the sidebar's
            overflow-hidden / overflow-y-auto ancestors, and can cross
            the sidebar's right edge without forcing a horizontal
            scrollbar on the nav column.
          -->
          <nav class={`space-y-1 ${sidebarExpanded ? 'mt-6 space-y-2' : 'mt-4'}`}>
            {#each visibleNavigation as item}
              {#if sidebarExpanded}
                <a
                  aria-label={`Open ${item.label}`}
                   class={`flex items-center rounded-2xl text-sm transition ${navigationItemActive(item.href, $page.url) ? 'bg-accent-subtle text-strong' : 'text-secondary hover:bg-raised hover:text-strong'} gap-3 px-4 py-3`}
                  href={item.href}
                >
                  <item.icon class="h-4 w-4 shrink-0" />
                  <span>{item.label}</span>
                  <NavigationAttentionBadge badge={$navigationBadges[item.href]} />
                </a>
              {:else}
                <a
                  use:sidebarTooltip={item.label}
                  aria-label={`Open ${item.label}`}
                   class={`flex items-center justify-center rounded-2xl px-2 py-3 text-sm transition ${navigationItemActive(item.href, $page.url) ? 'bg-accent-subtle text-strong' : 'text-secondary hover:bg-raised hover:text-strong'}`}
                  href={item.href}
                >
                  <span class="relative">
                    <item.icon class="h-4 w-4 shrink-0" />
                    <NavigationAttentionBadge badge={$navigationBadges[item.href]} collapsed />
                  </span>
                </a>
              {/if}
            {/each}
          </nav>
        </div>

        <div class={`shrink-0 space-y-4 border-t border-separator/80 ${sidebarExpanded ? 'pt-6' : 'pt-4'}`}>
          <div class="space-y-1" data-testid="pinned-search-and-notifications">
            <button type="button" aria-label="Search Cognis" title="Search Cognis (⌘K / Ctrl+K)"
              class={`flex min-h-10 w-full items-center rounded-xl text-muted hover:bg-raised hover:text-strong ${sidebarExpanded ? 'gap-3 px-3 text-xs' : 'justify-center'}`}
              onclick={() => void commandPalette?.show()}>
              <Search class="h-4 w-4 shrink-0" />
              {#if sidebarExpanded}<span>Search anything</span><kbd class="ml-auto text-[10px] opacity-60">⌘K</kbd>{/if}
            </button>
            <InboxBell expanded={sidebarExpanded} />
          </div>
          {#if sidebarExpanded}
            <!-- Compact footer keeps the navigation visible on short screens. -->
            <div class="flex items-center gap-2" data-testid="sidebar-account">
              <div class="min-w-0 flex-1">
                <p class="truncate text-sm font-medium text-strong">{$auth.user?.name ?? $auth.user?.email}</p>
                <p class="flex items-center gap-1.5 text-xs text-muted">
                  <span class={`inline-flex h-2 w-2 shrink-0 rounded-full ${websocketStatusTone()}`} aria-hidden="true"></span>
                  <span class="truncate">{websocketStatusLabel()}</span>
                </p>
              </div>
              <Button size="sm" variant="ghost" onclick={handleLogout}>Sign out</Button>
            </div>
            {#if $wsState.status === 'stalled'}
              <Button class="w-full justify-center" size="sm" variant="secondary" onclick={() => wsClient.reconnectNow()}>
                <RefreshCw class="mr-1.5 h-3.5 w-3.5" />
                Reconnect
              </Button>
            {/if}
          {:else}
            <!--
              Collapsed footer icons. Each icon uses the same
              fixed-position \`sidebarTooltip\` action as the nav links
              above so the label crosses the sidebar edge without
              producing a scrollbar.
            -->
            <div class="flex flex-col items-center gap-2">
              <span
                use:sidebarTooltip={`WebSocket ${websocketStatusLabel()}`}
                class={`inline-flex h-2.5 w-2.5 rounded-full ${websocketStatusTone()}`}
                aria-label={`WebSocket ${$wsState.status}`}
              ></span>
              {#if $wsState.status === 'stalled'}
                <div use:sidebarTooltip={'Reconnect WebSocket'} class="inline-flex">
                  <Button aria-label="Reconnect WebSocket" class="h-9 w-9" size="icon" variant="ghost" onclick={() => wsClient.reconnectNow()}>
                    <RefreshCw class="h-4 w-4" />
                  </Button>
                </div>
              {/if}
            </div>
          {/if}
          {#if sidebarCollapsed}
            <button
              use:sidebarTooltip={'Expand sidebar'}
              class="flex w-full items-center justify-center rounded-xl py-2 text-xs text-muted transition hover:bg-raised hover:text-strong"
              onclick={toggleSidebar}
              type="button"
              aria-label="Expand sidebar"
            >
              <ChevronsRight class="h-4 w-4" />
            </button>
          {:else}
            <button
              class="flex w-full items-center justify-center gap-2 rounded-xl px-3 py-2 text-xs text-muted transition hover:bg-raised hover:text-strong"
              onclick={toggleSidebar}
              type="button"
              aria-label="Collapse sidebar"
            >
              <ChevronsLeft class="h-4 w-4" />
              <span>Collapse</span>
            </button>
          {/if}
        </div>
      </aside>
      {/if}

      <!--
        The main content container used to wrap everything in a rounded,
        bordered, backdrop-blurred card on lg+. On iPad/desktop that created
        a stack of three nested darker boxes (outer app frame, chat
        sidebar card, chat main card) that looked heavy and wasted
        horizontal breathing room. Follow the Apple "content first"
        principle: content sits directly on the page background, and
        sections rely on subtle dividers and typography for hierarchy.
      -->
      <main class={`flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-transparent ${!isChatRoute ? 'pt-[var(--app-shell-top-offset,0px)] pb-[var(--app-shell-bottom-offset,0px)] lg:pt-0 lg:pb-0' : 'pb-[var(--app-shell-bottom-offset,0px)] lg:pb-0'}`} id="main-content">
        {#if showMobileHeader}
        <!-- The iOS-managed viewport already starts below the status area. -->
        <header bind:this={mobileHeaderEl} class="app-keyboard-stable-header fixed inset-x-0 z-[70] flex shrink-0 items-center justify-between gap-2 border-b border-separator/80 bg-chrome px-3 py-1 sm:gap-3 sm:px-4 sm:py-1 lg:hidden" style="top: var(--app-shell-notice-height, 0px); padding-left: max(0.75rem, env(safe-area-inset-left)); padding-right: max(0.75rem, env(safe-area-inset-right));">
          <div class="flex min-w-0 flex-1 items-center gap-2 lg:hidden">
            <Button aria-label="Open navigation" class="h-10 w-10 lg:hidden md:h-9 md:w-9 min-h-[44px] min-w-[44px]" size="icon" variant="secondary" onclick={openMobileNav}>
              <Menu class="h-5 w-5" />
            </Button>
            <div class="min-w-0">
              <h2 class="truncate text-base font-semibold text-strong sm:text-lg">{currentTitle($page.url)}</h2>
            </div>
          </div>

          <div class="flex shrink-0 items-center gap-2">
            <InboxBell />
            <span
              class={`inline-flex h-2.5 w-2.5 rounded-full ${websocketStatusTone()}`}
              aria-label={`WebSocket ${shownWs.status}`}
              title={`WebSocket ${$wsState.status}${$wsState.status === 'reconnecting' || $wsState.status === 'stalled' ? ` (attempt ${$wsState.attempts}/10)` : ''}`}
            ></span>
            {#if $wsState.status === 'stalled'}
              <Button
                aria-label="Reconnect WebSocket"
                class="h-10 w-10 md:h-9 md:w-9"
                size="icon"
                variant="secondary"
                onclick={() => wsClient.reconnectNow()}
                title="Reconnect"
              >
                <RefreshCw class="h-4 w-4" />
              </Button>
            {/if}
          </div>
        </header>
        {/if}

        <!--
          Non-chat pages support a left-edge swipe gesture to open the
          mobile nav drawer — the same affordance iOS and Android apps
          use. Chat detail has its own edge gesture (back-to-list), so
          the handler is only attached when the route is not a chat
          detail. Pointer-based gesture; mouse input is ignored.
        -->
        <div
          class={contentShellClass}
          data-app-content="true"
          role="presentation"
          use:adaptiveBottomInset={{ disabled: !isChatRoute || !shouldReserveBottomTabSpace }}
          use:scrollPersist={{ key: $page.url.pathname, disabled: isChatDetailRoute }}
          use:edgeBack={{ disabled: !swipeBack || $coveringOverlayActive, key: $page.url.pathname, onBack: swipeBackNow, surface: dockedPageSurface }}
          use:edgeSwipe={{ edge: 'left', onTrigger: handleLeftEdgeSwipe, disabled: isChatDetailRoute || mobileNavOpen || isWindowMode || swipeBack !== null }}
          use:edgeSwipe={{ edge: 'right', onTrigger: handleRightEdgeSwipe, disabled: !mobileNavOpen }}
        >
            {#if $deviceDataReady}
        {@render children()}
             {:else if $deviceDataError}
               <p class="p-6 text-sm text-warning" role="alert">{$deviceDataError} Local data remains preserved; sending is disabled.</p>
              {:else if preparingVisible}
                <LoadingState label="Preparing workspace" description="Binding verified account storage." />
            {/if}
        </div>
      </main>
    </div>
  </div>

  <!--
    Mobile navigation sheet: opens from the LEFT edge, aligned with the
    hamburger button on the left of the mobile header. Matches the
    iOS/Android convention where the side drawer slides out from under
    the menu icon. The Sheet also pads its top/bottom/left by the safe
    area so content does not render under the Dynamic Island or the
    home indicator.
  -->
  <Sheet open={mobileNavOpen} onClose={closeMobileNav} side="left" label="Navigation menu">
    {#snippet header()}
      <div class="flex items-center justify-between gap-3">
        <div class="flex min-w-0 items-center gap-3">
          <CognisLogo class="h-11 w-11" />
          <div class="min-w-0">
            <p data-wordmark class="text-sm uppercase tracking-[0.25em] text-accent">Cognis</p>
            <p class="mt-1 truncate text-sm text-muted">{$auth.user?.email}</p>
          </div>
        </div>
        <div class="flex shrink-0 items-center gap-2">
          <Button aria-label="Search Cognis" title="Search Cognis" class="h-11 w-11 md:h-9 md:w-9" size="icon" variant="secondary" onclick={openMobileSearch}>
            <Search class="h-4 w-4" />
          </Button>
          <Button aria-label="Close navigation" class="h-11 w-11 md:h-9 md:w-9" size="icon" variant="secondary" onclick={closeMobileNav}>
            <X class="h-4 w-4" />
          </Button>
        </div>
      </div>
    {/snippet}

    {#snippet footer()}
      <!-- Settings is not a bottom-bar area; it stays pinned here so it is one tap from the menu. -->
      <a
        class={`flex min-h-[48px] items-center gap-3 rounded-2xl px-4 py-3 text-base transition ${navigationItemActive(settingsItem.href, $page.url) ? 'bg-accent-subtle text-strong' : 'text-secondary hover:bg-surface hover:text-strong'}`}
        href={settingsItem.href}
        onclick={closeMobileNav}
      >
        <settingsItem.icon class="h-5 w-5" />
        <span>{settingsItem.label}</span>
      </a>
    {/snippet}

    <nav class="space-y-2">
      {#each visibleNavigation.filter((item) => item.href !== settingsItem.href) as item}
        <a
           class={`flex min-h-[48px] items-center gap-3 rounded-2xl px-4 py-3 text-base transition ${navigationItemActive(item.href, $page.url) ? 'bg-accent-subtle text-strong' : 'text-secondary hover:bg-surface hover:text-strong'}`}
          href={item.href}
          onclick={closeMobileNav}
        >
           <item.icon class="h-5 w-5" />
          <span>{item.label}</span>
          <NavigationAttentionBadge badge={$navigationBadges[item.href]} />
        </a>
      {/each}
    </nav>

    <div class="mt-6 space-y-3 border-t border-separator pt-5">
      <div class="space-y-2 rounded-2xl border border-separator/80 bg-chrome/60 px-3 py-3 text-sm text-secondary">
        <div class="flex items-center justify-between gap-3">
          <span class="text-xs font-medium uppercase tracking-[0.2em] text-muted">Workspace</span>
          <span class={`inline-flex h-2.5 w-2.5 rounded-full ${websocketStatusTone()}`} aria-label={`WebSocket ${$wsState.status}`}></span>
        </div>
        <div class="flex items-center justify-between gap-3 text-xs text-muted">
          <span>WebSocket</span>
          <span class="text-right">{websocketStatusLabel()}</span>
        </div>
        <div class="flex gap-2">
          {#if $wsState.status === 'stalled'}
            <Button class="w-full justify-center" variant="secondary" onclick={() => { closeMobileNav(); wsClient.reconnectNow(); }}>
              <RefreshCw class="mr-1.5 h-3.5 w-3.5" />
              Reconnect
            </Button>
          {/if}
        </div>
      </div>
      <Button class="w-full justify-center" variant="secondary" onclick={handleLogout}>Sign out</Button>
    </div>
  </Sheet>

  <!-- The phone's dock bar replaces the tab bar in the dashboard's context; the menu keeps the five areas. -->
  {#if PhoneDockBar}<PhoneDockBar hidden={isWindowMode || !inDashboardContext} />{/if}
{/if}
