<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import { afterNavigate, beforeNavigate, goto } from '$app/navigation';
  import { page } from '$app/stores';
  import WorkspaceDock from '$lib/components/dashboard/WorkspaceDock.svelte';
  import { prefersReducedMotion, releaseVelocity, type Sample } from '$lib/gestures/dom';
  import { FLICK_VELOCITY, SLOP, sheetDrag, type SheetDragParams } from '$lib/gestures/sheet-drag';
  import { api, asApiError } from '$lib/api/client';
  import {
    PHONE_DOCK_WIDTH, confirmPageLeave, isChatPath, leaveTo, registerCloseOpenChat, registerCloseOpenItem,
  } from '$lib/navigation/document-return';
  import { readChildConversation } from '$lib/dashboard/child-conversations';
  import { withKnownRead } from '$lib/dashboard/conversation-read';
  import { dockChangeSaved } from '$lib/dashboard/dock-entries';
  import { recentItems } from '$lib/dashboard/recent-items';
  import { loadMainAssistant, mainAssistantId } from '$lib/stores/main-assistant';
  import {
    appsLauncher, openPageItem, phoneDock, phoneDockPage, phoneDockScope, phonePageDocument, phoneProjectDock, phoneWindowHref,
  } from '$lib/dashboard/phone-dock';
  import { workspaceLinkTarget } from '$lib/dashboard/launcher';
  import { moveDockPin, setDockPinned, userPreferences } from '$lib/stores/userPreferences';
  import { addToast } from '$lib/stores/toasts';
  import type { Agent, Conversation, PackageConfigurationSummary } from '$lib/types/api';
  import { WorkspaceManager, workspaceKey, type WorkspaceWindowState } from '$lib/dashboard/workspace';
  import { holdWorkspace } from '$lib/dashboard/workspace-session';
  import { auth } from '$lib/stores/auth';
  import { blockingOverlayActive } from '$lib/stores/overlays';
  import { viewportMetrics } from '$lib/stores/viewport';
  import { dashboardConversationPatch, type DashboardConversationPatch, type DashboardRealtimeEvent } from '$lib/dashboard/realtime';
  import { wsClient } from '$lib/ws/client';
  import { DASHBOARD_WORK_STATES } from '$lib/dashboard/home';
  import { entityActivityState } from '$lib/dashboard/workspace-activity';
  import { workScope, type WorkScopeView } from '$lib/stores/workItems';
  import type { WorkItemState } from '$lib/types/api';

  /**
   * The phone's bottom bar, in place of a tab bar. It switches between the pinned chats and the open items
   * (any kind, newest activity first): the dock's own tiles with a label under each, scrolling sideways. Home
   * (away from the dashboard) and the chevrons sit at the right edge; the chevrons, or a swipe up, bring up the
   * drawer: a new chat and the launcher rows (agents, apps, projects), each listing all its items.
   * The drawer follows the finger both ways (up from the bar, down from itself) and snaps open or closed by
   * distance and speed. The page's bottom edge is reserved through
   * `--app-shell-bottom-offset`, like the tab bar before it. It hides while the keyboard is open.
   */
  let { hidden = false }: { hidden?: boolean } = $props();

  // Inside a project, and on the items opened from it, the dock and its open items are the project's, as on a desktop;
  // anywhere else they are the main dashboard's.
  let scope = $state<string | null>(null);
  $effect(() => { scope = phoneDockScope($page.url.pathname, untrack(() => scope)); });
  $effect(() => { if (!scope) phoneProjectDock.set(null); });
  const model = $derived(scope ? ($phoneProjectDock?.scope === scope ? $phoneProjectDock : null) : $phoneDock);
  // A page the dashboard never mounted has no dock model: its apps come from the list the Apps launcher reads, so an
  // app's document is shown as the app.
  let coldApps = $state<PackageConfigurationSummary[] | null>(null);
  let coldAgents = $state<Agent[] | null>(null);
  let coldLoading = false;
  $effect(() => {
    if (!narrow || !email || model || coldApps || coldLoading) return;
    coldLoading = true;
    void loadMainAssistant();
    // The apps and agents the dashboard would have loaded: the bar draws avatars and icons only once it has both.
    Promise.all([
      api.packages.configurations().catch(() => []),
      api.agents.listAll({ include_system: false, include_contacts: true })
        .then((items) => items.filter((agent) => !agent.hidden && !agent.disabled && !agent.is_system)).catch(() => []),
    ]).then(([apps, agents]) => { coldApps = apps; coldAgents = agents; }).finally(() => { coldLoading = false; });
  });
  // The open chats' own state (what they are, a running turn, unread, waiting for you), read once per chat while the
  // dashboard is not on screen and kept current from the same live conversation events the dashboard follows. The
  // dashboard's own list is a snapshot once it unmounts, so it cannot say what a chat does afterwards.
  let tracked = $state<Record<string, Conversation>>({});
  let coldPending = $state(0);
  const asked = new Set<string>();
  // Live changes that arrive while a chat is being read apply on top of the read.
  const patches = new Map<string, DashboardConversationPatch>();
  function readConversation(id: string): void {
    asked.add(id);
    coldPending += 1;
    api.conversations.detail(id, { includeState: false })
      .then((conversation) => { tracked = { ...tracked, [id]: withKnownRead({ ...conversation, ...patches.get(id) }) }; }, () => undefined)
      .finally(() => { coldPending -= 1; });
  }
  $effect(() => {
    if (!email || dashboardActive) return;
    for (const window of windows) {
      const id = window.kind === 'conversation' ? window.entityId : window.resolvedConversationId;
      if (id && !asked.has(id)) readConversation(id);
    }
  });
  $effect(() => {
    if (!narrow || !email) return;
    return wsClient.subscribe((event) => {
      // A reconnect may have missed changes: read the chats again.
      if (event.type === 'reconnected') {
        patches.clear();
        for (const id of asked) readConversation(id);
        return;
      }
      const patch = dashboardConversationPatch(event as DashboardRealtimeEvent);
      if (!patch || !asked.has(patch.conversation_id)) return;
      const id = patch.conversation_id;
      patches.set(id, { ...patches.get(id), ...patch });
      if (tracked[id]) tracked = { ...tracked, [id]: { ...tracked[id], ...patch } };
    });
  });
  const identityReady = $derived(model !== null || (coldApps !== null && coldAgents !== null && coldPending === 0));
  const reportPinError = (caught: unknown) => addToast(asApiError(caught).message || 'Could not update the Dock.', 'error');
  const reportOpenError = (caught: unknown) => addToast(asApiError(caught).message || 'Could not open this agent.', 'error');
  const launcher = $derived(model?.launcher ?? (coldApps && !scope ? appsLauncher(coldApps, $recentItems, $userPreferences.display.dock_pins, {
    navigate: (href) => void goto(href),
    setPinned: (key, pinned) => dockChangeSaved(setDockPinned(key, pinned), reportPinError),
    movePin: (key, position) => dockChangeSaved(moveDockPin(key, position), reportPinError),
    openAgent: (agent) => void api.conversations.resolve({ agent_id: agent.agent_id, scope: 'agent_direct' })
      .then((conversation) => goto(`/chat/${encodeURIComponent(conversation.conversation_id)}`), reportOpenError),
  }, coldAgents?.find((agent) => agent.agent_id === $mainAssistantId) ?? null) : null));
  // The open items are the workspace's windows. The dashboard runs its own manager while it is on screen; on
  // every other page, and on a cold load, the bar runs one of its own over the same saved workspace (the project's
  // inside a project).
  // The bar holds that workspace's one manager: a project page on screen holds the same one.
  const idle = new WorkspaceManager('phone', { x: 0, y: 0, width: 390, height: 844 });
  let own = $state<WorkspaceManager | null>(null);
  const dashboardActive = $derived(model?.active ?? false);
  const manager = $derived(model && dashboardActive ? model.manager : own ?? idle);
  let windows = $state<WorkspaceWindowState[]>([]);
  $effect(() => manager.subscribe((next: WorkspaceWindowState[]) => { windows = next; }));
  // On the dashboard its own list is live; anywhere else the bar's reads lead and the dashboard's last list fills the gaps.
  const conversations = $derived(dashboardActive
    ? model?.conversations ?? []
    : [...(model?.conversations ?? []).filter((item) => !tracked[item.conversation_id]), ...Object.values(tracked)]);

  let narrow = $state(false);
  const email = $derived($auth.user?.email ?? null);
  // Task and schedule items show what the work store says (the dashboard's Work list: one read, refetched on its
  // `work_invalidated` frames and after a reconnect) while the dashboard, which writes it from its own board, is off screen.
  const work = workScope({ states: DASHBOARD_WORK_STATES });
  let workView = $state<WorkScopeView>({ items: [], loaded: false, error: null });
  $effect(() => {
    if (!narrow || hidden || !email || dashboardActive) return;
    return work.subscribe((view) => { workView = view; });
  });
  const WINDOW_STATUS: Record<WorkItemState, string> = {
    queued: 'queued', running: 'running', waiting_for_you: 'waiting', paused: 'paused', failed: 'failed', done: 'done', cancelled: 'done',
  };
  // A schedule window reports its running or failed task; once that leaves the list it is not known to be idle, so only
  // a window this work set marked itself goes back to quiet.
  const marked = new Set<string>();
  $effect(() => {
    if (dashboardActive || !workView.loaded) return;
    for (const window of windows) {
      if (window.kind !== 'task' && window.kind !== 'schedule') continue;
      const item = workView.items.find((candidate) => candidate.kind === 'task' && (window.kind === 'task'
        ? candidate.id === `task:${window.entityId}`
        : candidate.origin?.type === 'schedule' && candidate.origin.id === window.entityId));
      let status: string | undefined;
      if (item) { status = WINDOW_STATUS[item.state]; marked.add(window.key); }
      else if (window.kind === 'task' || marked.delete(window.key)) status = 'done';
      // A window whose own status is already quiet stays as it is.
      if (status === undefined || status === window.status || (!item && entityActivityState(window.status).label === 'No new activity')) continue;
      const next = status;
      untrack(() => manager.updateMetadata(window.key, { status: next }));
    }
  });
  $effect(() => {
    if (dashboardActive || !email || !narrow) return;
    const session = holdWorkspace(email, scope, 'phone');
    own = session.manager;
    return () => { own = null; session.release(); };
  });
  // The page on screen is an open item, as long as it is the page on screen: a later navigation supersedes it. A child
  // conversation reached from its parent's page (or from a child of it) is a step inside the parent's item instead: it adds
  // nothing, and the parent's tile stays the current one.
  let navigation = 0;
  let leaving: { path: string; owner: WorkspaceWindowState | null } | null = null;
  const drillOwners = new Map<string, string>();
  let pageOwner = $state<string | null>(null);
  beforeNavigate(({ from }) => {
    if (from) leaving = { path: from.url.pathname, owner: windows.find((window) => window.key === pageOwner) ?? windows.find(isCurrent) ?? null };
  });
  const chatId = (path: string): string | null => (isChatPath(path) ? decodeURIComponent(path.slice('/chat/'.length)) : null);
  /** The parent item a child conversation's page belongs to, when it was reached from that item's page. */
  async function drillOwner(path: string, from: typeof leaving): Promise<string | null> {
    const child = chatId(path);
    const fromChat = from ? chatId(from.path) : null;
    if (!child || !fromChat || !from?.owner || fromChat === child) return null;
    const ownerChat = from.owner.kind === 'conversation' ? from.owner.entityId : from.owner.resolvedConversationId;
    try {
      const { parents } = await readChildConversation(child);
      return parents.includes(fromChat) || (ownerChat !== undefined && ownerChat !== null && parents.includes(ownerChat)) ? from.owner.key : null;
    } catch {
      return null;
    }
  }
  $effect(() => {
    const url = $page.url;
    const token = ++navigation;
    const session = own;
    const from = leaving;
    leaving = null;
    // A page outside the dashboard's context (the Chat app) is not an open item of the dock.
    if (!session || hidden) return;
    untrack(() => {
      const current = () => token === navigation && own === session;
      const kept = drillOwners.get(url.pathname);
      pageOwner = kept ?? null;
      if (kept) return;
      void drillOwner(url.pathname, from).then((owner) => {
        if (!current()) return;
        if (owner) { drillOwners.set(url.pathname, owner); pageOwner = owner; return; }
        void openPageItem(session, url, model, current);
      });
    });
  });
  let barEl = $state<HTMLElement | null>(null);
  let barHeight = $state(0);
  const visible = $derived(narrow && !hidden && !$viewportMetrics.keyboardOpen && !$blockingOverlayActive);
  // The page on screen is the dashboard's: a document page keeps its reader above the bar.
  $effect(() => {
    phoneDockPage.set(narrow && !hidden);
    return () => phoneDockPage.set(false);
  });

  // The drawer: `y` is how far down it is (0 open, `drawerH` closed). `shown` keeps its content mounted
  // while it moves or rests open.
  let open = $state(false);
  let shown = $state(false);
  let dragging = $state(false);
  let drawerH = $state(480);
  let y = $state(480);

  function settle(target: 'open' | 'closed'): void {
    dragging = false;
    open = target === 'open';
    y = open ? 0 : drawerH;
    // Without a transition nothing reports the end of the move.
    if (!open && prefersReducedMotion()) shown = false;
  }
  function toggleDrawer(): void {
    if (open) { settle('closed'); return; }
    shown = true;
    // One frame at rest below the bar, so the move up has somewhere to start from.
    requestAnimationFrame(() => settle('open'));
  }
  function drawerMoved(event: TransitionEvent): void {
    if (event.target === event.currentTarget && event.propertyName === 'transform' && !open && !dragging) shown = false;
  }
  $effect(() => { if (!visible) { open = false; shown = false; dragging = false; y = drawerH; } });

  const dragParams: SheetDragParams = {
    enabled: () => open,
    expandable: () => false,
    onDrag: (offset, isDragging) => { dragging = isDragging; y = Math.max(0, offset); },
    onExpand: () => undefined,
    onDismiss: () => settle('closed'),
  };

  /** A tile in the drawer opens its page. */
  function drawerClick(event: MouseEvent): void {
    if ((event.target as Element).closest('.dock-it, .dock-new')) settle('closed');
  }

  // The dashboard of the dock's scope: the project's inside a project, else the main one.
  const root = $derived(scope ? `/projects/${encodeURIComponent(scope)}` : '/');
  const onRoot = $derived($page.url.pathname === root);
  // The page's item by identity: one document has more than one address (`/d/<id>`, `/library/deliverable/<id>`).
  const pageItem = $derived(workspaceLinkTarget($page.url));
  const isCurrent = (window: WorkspaceWindowState): boolean => (pageItem !== null && (window.key === workspaceKey(pageItem.kind, pageItem.id)
    || (pageItem.kind === 'conversation' && window.resolvedConversationId === pageItem.id)))
    || [window.canonicalHref, phoneWindowHref(window, launcher)]
      .some((href) => Boolean(href) && ($page.url.pathname === href || $page.url.pathname.startsWith(`${href}/`)));
  // The tile the bar marks: the page's own item, or the parent item a child conversation's page belongs to.
  const shownWindow = $derived(windows.find(isCurrent) ?? windows.find((window) => window.key === pageOwner) ?? null);
  /** Back to where the page was opened from (its dashboard), restoring it as it was left. The item stays open. */
  function goDashboard(): void {
    if (!onRoot) leaveTo(root);
  }
  /** Close, wherever it is asked: the item leaves the open set, and closing the page on screen leaves it for the dashboard. */
  async function closeItem(window: WorkspaceWindowState): Promise<void> {
    const current = isCurrent(window);
    // The page on screen may refuse to be left (unsaved changes): its item then stays open.
    if (current && !confirmPageLeave()) return;
    await manager.close(window.key);
    if (current) goDashboard();
  }
  // The document on screen names its open item (title, icon, app), as a window's document does on a larger screen.
  $effect(() => {
    const shown = $phonePageDocument;
    if (dashboardActive || !shown || shown.pathname !== $page.url.pathname) return;
    const window = windows.find(isCurrent);
    if (!window) return;
    const metadata = { title: shown.title, icon: shown.icon, appConfigurationId: shown.appConfigurationId };
    if (window.title !== metadata.title || JSON.stringify(window.icon ?? null) !== JSON.stringify(metadata.icon)
      || (window.appConfigurationId ?? null) !== metadata.appConfigurationId) untrack(() => manager.updateMetadata(window.key, metadata));
  });
  // The × of a page opened from the dashboard is this same Close.
  $effect(() => {
    if (!narrow || hidden) return;
    return registerCloseOpenItem(async () => {
      const window = windows.find(isCurrent);
      if (window) await closeItem(window);
      else goDashboard();
    });
  });
  // A child conversation left for its parent leaves no open item behind.
  $effect(() => {
    if (!narrow || hidden) return;
    return registerCloseOpenChat(async (conversationId) => {
      const window = windows.find((candidate) => candidate.key === workspaceKey('conversation', conversationId)
        || candidate.resolvedConversationId === conversationId);
      if (window) await manager.close(window.key);
    });
  });

  // Tapping an item raises it, so the bar's recency follows what the person opens; tapping the one on screen goes back to the dashboard.
  // (The page's effect adds the item on screen.)
  function openItem(window: WorkspaceWindowState): void {
    if (model) model.openWindow(window);
    else if (window.canonicalHref) void goto(phoneWindowHref(window, launcher));
  }
  function openTapped(window: WorkspaceWindowState): void {
    if (isCurrent(window)) { goDashboard(); return; }
    manager.raise(window.key);
    openItem(window);
  }
  /**
   * Touch events on the bar. `touch-action: pan-x` leaves the sideways pan to the row of slots and gives every
   * vertical drag to this handler, which moves the drawer with the finger; a sideways drag is the row's, untouched.
   */
  function barGestures(node: HTMLElement) {
    let id: number | null = null;
    let origin: Sample | null = null;
    let mode: 'drawer' | 'scroll' | null = null;
    let from = 0;
    let samples: Sample[] = [];

    const reset = () => { id = null; origin = null; mode = null; samples = []; };
    const find = (event: TouchEvent) => Array.from(event.touches).find((touch) => touch.identifier === id) ?? null;

    function start(event: TouchEvent): void {
      reset();
      if (event.touches.length !== 1) return;
      const touch = event.touches[0];
      id = touch.identifier;
      origin = { x: touch.clientX, y: touch.clientY, t: event.timeStamp };
      samples = [origin];
    }
    function move(event: TouchEvent): void {
      const touch = find(event);
      if (!touch || !origin) return;
      const sample = { x: touch.clientX, y: touch.clientY, t: event.timeStamp };
      if (!mode) {
        const dx = sample.x - origin.x;
        const dy = sample.y - origin.y;
        if (Math.max(Math.abs(dx), Math.abs(dy)) < SLOP) return;
        mode = Math.abs(dy) > Math.abs(dx) ? 'drawer' : 'scroll';
        if (mode === 'drawer') {
          from = open ? 0 : drawerH;
          shown = true;
          dragging = true;
          origin = sample;
          samples = [];
        }
      }
      if (mode !== 'drawer') return;
      if (event.cancelable) event.preventDefault();
      samples.push(sample);
      if (samples.length > 12) samples.shift();
      if (origin) y = Math.min(drawerH, Math.max(0, from + sample.y - origin.y));
    }
    function end(event: TouchEvent): void {
      const done = mode;
      const speed = releaseVelocity(samples, 'y');
      const completed = event.type === 'touchend';
      reset();
      if (done !== 'drawer') return;
      const target = speed < -FLICK_VELOCITY ? 'open' : speed > FLICK_VELOCITY ? 'closed' : y < drawerH / 2 ? 'open' : 'closed';
      settle(completed ? target : open ? 'open' : 'closed');
    }

    node.addEventListener('touchstart', start, { passive: true });
    node.addEventListener('touchmove', move, { passive: false });
    node.addEventListener('touchend', end, { passive: true });
    node.addEventListener('touchcancel', end, { passive: true });
    return {
      destroy() {
        node.removeEventListener('touchstart', start);
        node.removeEventListener('touchmove', move);
        node.removeEventListener('touchend', end);
        node.removeEventListener('touchcancel', end);
      },
    };
  }

  // Any navigation closes the drawer.
  afterNavigate(() => { if (open) settle('closed'); });

  function keydown(event: KeyboardEvent): void {
    // A tile's menu takes the Escape first.
    if (event.key === 'Escape' && open && !event.defaultPrevented && !document.querySelector('[data-testid="workspace-dock-menu"]')) settle('closed');
  }

  function setBottomOffset(value: number): void {
    document.documentElement.style.setProperty('--app-shell-bottom-offset', `${Math.max(0, Math.round(value))}px`);
  }
  function sync(): void {
    narrow = window.innerWidth < PHONE_DOCK_WIDTH;
    drawerH = Math.round(Math.min(window.innerHeight * 0.6, 420));
    if (!open && !dragging) y = drawerH;
    barHeight = barEl?.offsetHeight ?? 0;
    setBottomOffset(visible ? barHeight : 0);
    document.documentElement.toggleAttribute('data-phone-dock', visible);
  }
  $effect(() => {
    void visible;
    void barEl;
    const frame = requestAnimationFrame(sync);
    return () => cancelAnimationFrame(frame);
  });
  $effect(() => {
    if (!barEl) return;
    const observer = new ResizeObserver(sync);
    observer.observe(barEl);
    return () => observer.disconnect();
  });
  onMount(() => {
    sync();
    window.addEventListener('resize', sync);
    return () => {
      window.removeEventListener('resize', sync);
      setBottomOffset(0);
      document.documentElement.removeAttribute('data-phone-dock');
    };
  });
</script>

<svelte:window onkeydown={keydown} />

{#if visible}
  <nav bind:this={barEl} class="phone-dock-bar" aria-label="Dock" data-testid="phone-dock-bar" use:barGestures>
    <WorkspaceDock
      variant="bar"
      {windows}
      {manager}
      agents={model?.agents ?? coldAgents ?? []}
      {conversations}
      tasks={model?.tasks ?? []}
      {launcher}
      currentHref={shownWindow?.canonicalHref ?? $page.url.pathname}
      onOpenWindow={openTapped}
      onCloseWindow={closeItem}
      onMore={toggleDrawer}
      drawerOpen={open}
      onDashboard={goDashboard}
      dashboardCurrent={onRoot}
      loading={!identityReady}
    />
  </nav>

  {#if shown}
    <div class="phone-dock-layer" style:bottom={`${barHeight}px`} data-testid="phone-dock-layer">
      <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
      <div class="phone-dock-backdrop" data-dragging={dragging} style:opacity={1 - y / drawerH} onclick={() => settle('closed')}></div>
      <div
        class="phone-dock-drawer"
        role="dialog"
        aria-label="Dock"
        data-testid="phone-dock-drawer-panel"
        data-dragging={dragging}
        style:height={`${drawerH}px`}
        style:transform={`translateY(${y}px)`}
        ontransitionend={drawerMoved}
        use:sheetDrag={dragParams}
      >
        <div class="phone-dock-grabber" data-sheet-drag-surface><span></span></div>
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <div class="phone-dock-drawer-body" data-testid="phone-dock-drawer" onclick={drawerClick}>
          <WorkspaceDock
            variant="rows"
            {windows}
            {manager}
            agents={model?.agents ?? coldAgents ?? []}
            {conversations}
            tasks={model?.tasks ?? []}
            {launcher}
            currentHref={$page.url.pathname}
            onOpenWindow={openTapped}
          />
        </div>
      </div>
    </div>
  {/if}
{/if}

<style>
  /* The bar owns the bottom safe area, so the page above it adds none of its own. */
  :global([data-phone-dock] #main-content) { --app-bottom-control-inset: 0px; }
  /* A translucent bar as on iOS: the material and a hairline above, running under the home indicator;
     the tiles sit above the safe-area inset the page keeps free. Sideways pans are the slots', vertical ones the drawer's. */
  .phone-dock-bar {
    position: fixed; inset: auto 0 0 0; z-index: 60; touch-action: pan-x; -webkit-touch-callout: none;
    padding: 4px max(8px, env(safe-area-inset-right)) 0 max(8px, env(safe-area-inset-left));
    padding-bottom: var(--app-bottom-control-inset);
    background: var(--app-bottom-chrome-bg);
    border-top: 0.5px solid rgb(var(--color-separator));
    -webkit-backdrop-filter: blur(20px); backdrop-filter: blur(20px);
  }
  /* The drawer rises out of the bar: the layer ends at the bar's top edge and clips what has slid back under it. It sits
     over the page's header and over a document's full view, which ends at the bar (RichDeliverable `dockInset`). */
  .phone-dock-layer { position: fixed; inset: 0 0 auto 0; z-index: 76; overflow: hidden; }
  .phone-dock-backdrop { position: absolute; inset: 0; background: rgb(var(--color-scrim) / 0.55); touch-action: none; transition: opacity 320ms cubic-bezier(0.32, 0.72, 0, 1); }
  .phone-dock-drawer {
    position: absolute; inset: auto 0 0 0; display: flex; flex-direction: column; overflow: hidden;
    border-radius: 14px 14px 0 0; background: rgb(var(--color-elevated)); box-shadow: var(--shadow-overlay);
    transition: transform 320ms cubic-bezier(0.32, 0.72, 0, 1);
  }
  .phone-dock-backdrop[data-dragging='true'], .phone-dock-drawer[data-dragging='true'] { transition: none; }
  .phone-dock-grabber { display: grid; flex: none; place-items: center; height: 24px; }
  .phone-dock-grabber span { width: 36px; height: 5px; border-radius: 3px; background: rgb(var(--color-foreground) / 0.25); }
  .phone-dock-drawer-body { min-height: 0; flex: 1; overflow-y: auto; overscroll-behavior: contain; padding: 0 12px 16px; }
  @media (prefers-reduced-motion: reduce) { .phone-dock-backdrop, .phone-dock-drawer { transition: none; } }
</style>
