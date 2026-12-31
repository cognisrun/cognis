<script lang="ts">
  import { onMount, untrack } from 'svelte';
  // The document measure is set in Archivo; declaring the face lets the probe measure with it.
  import '$lib/components/rich/rich-fonts.css';
  import { registerFindWorkspace } from '$lib/find';
  import { conversationHoldsUnsentWork } from '$lib/chat-v2/unsent-work';
  import { portal } from '$lib/actions/portal';
  import AgentQuickChatModal from './AgentQuickChatModal.svelte';
  import DeferredPrivateView from '$lib/components/ui/DeferredPrivateView.svelte';
  import { focusedAttentionAction } from '$lib/components/attention/focused-definition';
  import DashboardEntityModal from './DashboardEntityModal.svelte';
  import DashboardDocument from './DashboardDocument.svelte';
  import DashboardSharedDocument from './DashboardSharedDocument.svelte';
  import WorkspaceDock from './WorkspaceDock.svelte';
  import WorkspaceWindow from './WorkspaceWindow.svelte';
  import WorkspaceVeil from './WorkspaceVeil.svelte';
  import WindowSwitcher from './WindowSwitcher.svelte';
  import {
    isDocumentKind,
    workspaceDeviceClass,
    visibleWindowLimit,
    workspaceSafeRectFromContent,
    workspaceSafeRectAboveDock,
    dispatchWorkspaceEscape,
    DEFAULT_WORKSPACE_CONTENT_WIDTHS,
    type WorkspaceManager,
    type WorkspaceSafeRect,
    type WorkspaceEscapeTarget,
    type WorkspaceWindowState,
  } from '$lib/dashboard/workspace';
  import type { Agent, AttentionActionDetail, Conversation, TaskBoardItem } from '$lib/types/api';
  import type { DockLauncher, DockProjectChip } from '$lib/dashboard/dock';
  import { blockingOverlayActive } from '$lib/stores/overlays';

  let {
    manager,
    agents = [],
    conversations = [],
    onConversationInitialLoaded,
    onAgentConversationResolved,
    onAttentionSettled,
    onAttentionUnavailable,
    onTaskMutationSettled,
    deviceClass,
    onContinueConversation,
    onOpenTask,
    canMutateSchedule = true,
    dockLauncher = null,
    dockProject = null,
    dockTasks = [],
  } = $props<{
    manager: WorkspaceManager;
    agents?: Agent[];
    conversations?: Conversation[];
    onConversationInitialLoaded?: (conversationId: string) => void | Promise<void>;
    onAgentConversationResolved?: (key: string, conversationId: string) => void;
    onAttentionSettled?: (action: AttentionActionDetail) => void | Promise<void>;
    onAttentionUnavailable?: (actionId: string) => void | Promise<void>;
    onTaskMutationSettled?: (taskId: string, changed: boolean) => void | Promise<void>;
    deviceClass?: 'desktop' | 'tablet' | 'phone';
    onContinueConversation?: (conversation: Conversation) => void;
    onOpenTask?: (taskId: string) => void;
    canMutateSchedule?: boolean;
    /** The dashboard's agents and apps for the dock's left group; without it the dock shows windows only. */
    dockLauncher?: DockLauncher | null;
    /** A project dashboard's project, which the dock shows first. */
    dockProject?: DockProjectChip | null;
    dockTasks?: TaskBoardItem[];
  }>();

  // On a tablet, a conversation or document window left minimized unmounts its
  // body, so it costs no memory where the system discards pages that hold much;
  // a chat reloads from resident stores and its persisted draft, a document from
  // the server. The mounted view vetoes parking while it still holds unsaved
  // state. A desktop parks only windows that start minimized; once opened, a
  // body stays mounted, so restoring it never reloads it.
  function parkable(windowState: WorkspaceWindowState): boolean {
    return windowState.kind === 'conversation' || isDocumentKind(windowState.kind);
  }

  let measuredDevice = $state<'desktop' | 'tablet' | 'phone'>('desktop');
  const device = $derived(deviceClass ?? measuredDevice);
  type WorkspaceEntityRef = WorkspaceEscapeTarget & {
    toggleInspector?: (open?: boolean) => Promise<void> | undefined;
    canPark?: () => boolean;
    sidebarWidth?: () => number | null;
  };

  let entityRefs = $state<Record<string, WorkspaceEntityRef | undefined>>({});
  const findRoots = new Map<string, HTMLElement>();
  function findWindow(node: HTMLElement, key: string) {
    findRoots.set(key, node);
    return { destroy: () => { findRoots.delete(key); } };
  }
  onMount(() => registerFindWorkspace(() => {
    const key = device === 'phone' ? null : manager.focusedTopVisibleKey();
    return key ? findRoots.get(key) ?? null : null;
  }));
  let inspectorStates = $state<Record<string, boolean | undefined>>({});
  let dock = $state<ReturnType<typeof WorkspaceDock>>();
  let dockLeft = $state(12);
  let dockTop = $state<number | null>(null);
  let snapPreview = $state<'left' | 'right' | 'maximize' | null>(null);
  let currentSafeRect = $state<WorkspaceSafeRect>({ x: 0, y: 0, width: 0, height: 0 });
  const visibleWindows = $derived(
    $manager.filter((window: WorkspaceWindowState) => !window.minimized),
  );
  // A phone has no windows, so nothing mounts there, also not a window restored from the saved workspace: a document's reader
  // takes the whole screen on a phone. A document window already mounted on a larger screen stays mounted (hidden) while the
  // screen is narrow, so its unsaved edits survive the way back.
  let mountedOnLargerScreen = $state<ReadonlySet<string>>(new Set());
  $effect(() => {
    if (device !== 'phone') mountedOnLargerScreen = new Set($manager.map((window: WorkspaceWindowState) => window.key));
  });
  const mountedWindows = $derived(device === 'phone'
    ? $manager.filter((window: WorkspaceWindowState) => isDocumentKind(window.kind) && mountedOnLargerScreen.has(window.key))
    : $manager);

  function closeWindow(key: string): void {
    entityRefs[key] = undefined;
    inspectorStates[key] = undefined;
    manager.close(key);
  }

  function closeFocusedConversationInspector(): boolean {
    const key = manager.focusedTopVisibleKey();
    if (!key || inspectorStates[key] !== true) return false;
    const entity = entityRefs[key];
    // The chat returns focus to its own inspector toggle in the title bar.
    return entity?.handleEscape() ?? false;
  }

  // A document window's panel is its sidebar. The window state holds it, so it follows the window through
  // revisions; the document reports its own default on mount.
  function isDocumentWindow(windowState: WorkspaceWindowState): boolean {
    return isDocumentKind(windowState.kind);
  }

  // Every window opens with its sidebar collapsed; the choice is kept by that window only, and a chat window
  // restored from a saved layout shows its inspector again when it was open.
  function inspectorOpen(key: string): boolean {
    const window = $manager.find((entry: WorkspaceWindowState) => entry.key === key);
    if (!window) return false;
    return isDocumentWindow(window) ? window.sidebarOpen ?? false : inspectorStates[key] ?? window.sidebar.open;
  }

  // A restored chat's open inspector grows its window, at the inspector's own width, once the chat has mounted.
  $effect(() => {
    for (const window of $manager) {
      if (isDocumentWindow(window) || !window.sidebar.open || inspectorStates[window.key] !== undefined) continue;
      if (entityRefs[window.key]) untrack(() => setInspectorOpen(window.key, true));
    }
  });

  function setInspectorOpen(key: string, open: boolean): void {
    const document = $manager.find((entry: WorkspaceWindowState) => entry.key === key && isDocumentWindow(entry));
    if (document) {
      // The window follows the panels the document shows (documentPanels).
      if (document.sidebarOpen !== open) manager.updateMetadata(key, { sidebarOpen: open });
      return;
    }
    // A chat window grows by the inspector when there is room beside the full chat column; otherwise the
    // inspector overlays the chat and the window keeps its size.
    manager.setSidebar(key, inspectorWidth(key), open);
    inspectorStates[key] = open;
  }

  const DEFAULT_INSPECTOR_WIDTH = 352;
  function inspectorWidth(key: string): number {
    return entityRefs[key]?.sidebarWidth?.() ?? DEFAULT_INSPECTOR_WIDTH;
  }

  // Reads the window so the template re-evaluates it whenever the window's geometry or panel changes.
  function inspectorDocked(windowState: WorkspaceWindowState): boolean {
    void windowState.rect;
    void windowState.sidebar;
    return manager.sidebarDocked(windowState.key);
  }

  function inspectorResized(key: string, width: number): void {
    if (inspectorStates[key]) manager.setSidebar(key, width, true);
  }

  /**
   * A document window is as wide as its text column plus the side panels it shows docked beside the text (its
   * Details sidebar and an inline Contents list), measured whenever the document changes, including panels that
   * appear after the document loads. Panels shown over the text take no width. Each panel decides whether it
   * docks from the window's room (`HostedWindow.panelRoom`).
   */
  function documentPanels(node: HTMLElement, key: string) {
    let frame = 0;
    // The docked panels' own sizes change without a DOM mutation too (the Contents track follows the window's
    // width through a container query), so each docked panel is also watched for size changes.
    const sized = new Set<HTMLElement>();
    const resized = new ResizeObserver(() => measure());
    const measure = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        let width = 0;
        let open = false;
        const docked = new Set<HTMLElement>();
        for (const panel of node.querySelectorAll<HTMLElement>('[data-testid="document-sidebar"]:not([role="dialog"])')) {
          open = true;
          // Layout widths: a minimizing window is scaled, and its panels keep their width.
          if (!panel.dataset.overlay && getComputedStyle(panel).position !== 'absolute') {
            width += panel.offsetWidth;
            docked.add(panel);
          }
        }
        // Contents shown as a drawer over the text are open and take no width.
        if (node.querySelector('[data-contents-open="true"]')) open = true;
        for (const contents of node.querySelectorAll<HTMLElement>('.inline-toc-sidebar > aside.rich-toc')) {
          const gap = Number.parseFloat(getComputedStyle(contents.parentElement!).columnGap) || 0;
          open = true;
          width += contents.offsetWidth + gap;
          docked.add(contents);
        }
        for (const panel of sized) if (!docked.has(panel)) { resized.unobserve(panel); sized.delete(panel); }
        for (const panel of docked) if (!sized.has(panel)) { resized.observe(panel); sized.add(panel); }
        manager.setSidebar(key, Math.round(width), open);
      });
    };
    const observer = new MutationObserver(measure);
    observer.observe(node, { subtree: true, childList: true, attributes: true, attributeFilter: ['class', 'role', 'data-contents-open', 'data-overlay'] });
    measure();
    return { destroy: () => { observer.disconnect(); resized.disconnect(); cancelAnimationFrame(frame); } };
  }

  // A hidden probe measures the reading measures at the live font sizes, so a new window is exactly as wide as
  // its text column under any theme, text size or zoom.
  let chatProbe = $state<HTMLElement>();
  let documentProbe = $state<HTMLElement>();
  $effect(() => {
    const chat = chatProbe;
    const document = documentProbe;
    if (!chat || !document) return;
    const measure = () => manager.setContentWidths({
      conversation: Math.ceil(chat.getBoundingClientRect().width),
      document: Math.ceil(document.getBoundingClientRect().width),
      compact: DEFAULT_WORKSPACE_CONTENT_WIDTHS.compact,
    });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(chat);
    observer.observe(document);
    return () => observer.disconnect();
  });

  // A chat window's inspector toggle is the chat's own, in the title bar's chat controls.
  function inspectorToggleHandler(windowState: WorkspaceWindowState): (() => void) | undefined {
    return isDocumentWindow(windowState)
      ? () => setInspectorOpen(windowState.key, !inspectorOpen(windowState.key))
      : undefined;
  }

  function handleKeydown(event: KeyboardEvent): void {
    if (event.defaultPrevented) return;
    if (event.key !== 'Escape') return;
    if ($blockingOverlayActive || document.querySelector('[data-blocking-overlay]')) return;
    // An open header "…" menu takes this Escape itself; it must not close the window it belongs to.
    if (event.target instanceof Element && event.target.closest('[data-header-menu]')) return;
    if (closeFocusedConversationInspector()) {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    const handled = dispatchWorkspaceEscape(
      manager,
      entityRefs,
      device !== 'phone',
      $blockingOverlayActive,
    );
    if (!handled) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  }

  $effect(() => {
    const mountedKeys = new Set(
      $manager.map((window: WorkspaceWindowState) => window.key),
    );
    for (const key of Object.keys(entityRefs)) {
      if (!mountedKeys.has(key)) entityRefs[key] = undefined;
    }
    for (const key of Object.keys(inspectorStates)) {
      if (!mountedKeys.has(key)) inspectorStates[key] = undefined;
    }
  });

  /**
   * Where the page area is laid out. An edge swipe back moves it with the finger (a transform), which is no new layout: measured
   * while the swipe takes the page off screen (a tablet), it would leave the windows no room at all.
   */
  function contentBounds(appContent: HTMLElement): { top: number; right: number; bottom: number; left: number } {
    const bounds = appContent.getBoundingClientRect();
    const transform = getComputedStyle(appContent).transform;
    if (!transform || transform === 'none') return bounds;
    const { m41: dx, m42: dy } = new DOMMatrixReadOnly(transform);
    return { top: bounds.top - dy, right: bounds.right - dx, bottom: bounds.bottom - dy, left: bounds.left - dx };
  }

  function safeRect(): WorkspaceSafeRect {
    const appContent = document.querySelector<HTMLElement>('[data-app-content="true"]');
    const bounds = appContent ? contentBounds(appContent) : undefined;
    const contentStyle = appContent ? getComputedStyle(appContent) : null;
    const rootStyle = getComputedStyle(document.documentElement);
    const number = (value: string | null | undefined): number => Number.parseFloat(value ?? '') || 0;
    const shellTop = number(rootStyle.getPropertyValue('--app-shell-top-offset'));
    return workspaceSafeRectFromContent(
      bounds ?? { top: 0, right: window.innerWidth, bottom: window.innerHeight, left: 0 },
      {
        top: number(contentStyle?.paddingTop),
        right: number(contentStyle?.paddingRight),
        bottom: number(contentStyle?.paddingBottom),
        left: number(contentStyle?.paddingLeft),
      },
      shellTop,
      window.innerWidth,
    );
  }

  /**
   * Publishes how far the dock reaches into the page's scroll area, as `--workspace-dock-clearance`, so the
   * page can pad its end by it and keep its last content reachable above the switcher. Zero without a
   * dock. Written only when it changes: the root style is observed, so an unchanged write would loop.
   */
  function publishDockClearance(appContent: HTMLElement | null): void {
    const dock = document.querySelector<HTMLElement>('[data-testid="workspace-dock"]');
    const pageBottom = appContent?.getBoundingClientRect().bottom ?? window.innerHeight;
    const value = dock ? `${Math.max(0, Math.ceil(pageBottom - dock.getBoundingClientRect().top)) + 8}px` : '0px';
    const root = document.documentElement;
    if (root.style.getPropertyValue('--workspace-dock-clearance') !== value) root.style.setProperty('--workspace-dock-clearance', value);
  }

  // Windows shown at once are bounded by the screen. Opening or restoring one beyond that minimizes the least recently
  // used shown window; one that holds a draft or a queued send stays, so nothing is stranded.
  let viewportWidth = $state(0);
  $effect(() => {
    void $manager;
    if (device === 'phone' || !viewportWidth) return;
    void manager.limitVisible(visibleWindowLimit(viewportWidth), async (windowState: WorkspaceWindowState) => {
      const conversationId = windowState.kind === 'conversation' ? windowState.entityId : windowState.resolvedConversationId;
      return conversationId ? conversationHoldsUnsentWork(conversationId) : false;
    });
  });

  function syncViewport(): void {
    viewportWidth = window.innerWidth;
    measuredDevice = workspaceDeviceClass(
      window.innerWidth,
      window.matchMedia?.('(any-pointer: coarse)').matches ?? false,
    );
    manager.setDevice(measuredDevice);
    publishDockClearance(document.querySelector<HTMLElement>('[data-app-content="true"]'));
    // A phone lays out no windows. Its page area is narrower than a window can be: laying the saved windows out in it
    // rewrote the layouts the larger screens share, and the windows and the retained chats never agreed on a size again
    // (the page hung).
    if (measuredDevice === 'phone') return;
    const baseSafe = safeRect();
    const renderedDockTop = document.querySelector<HTMLElement>('[data-testid="workspace-dock"]')
      ?.getBoundingClientRect().top ?? dockTop;
    const safe = workspaceSafeRectAboveDock(baseSafe, renderedDockTop);
    currentSafeRect = safe;
    dockLeft = baseSafe.x;
    manager.setSafeRect(safe);
  }

  function handleDockTop(top: number | null): void {
    if (top === dockTop) return;
    dockTop = top;
    syncViewport();
  }

  onMount(() => {
    syncViewport();
    const observer = new ResizeObserver(syncViewport);
    const rootStyleObserver = new MutationObserver(syncViewport);
    const appContent = document.querySelector<HTMLElement>('[data-app-content="true"]');
    if (appContent) observer.observe(appContent);
    rootStyleObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['style'],
    });
    window.addEventListener('resize', syncViewport, { passive: true });
    return () => {
      document.documentElement.style.removeProperty('--workspace-dock-clearance');
      observer.disconnect();
      rootStyleObserver.disconnect();
      window.removeEventListener('resize', syncViewport);
    };
  });
</script>

<svelte:window onkeydowncapture={handleKeydown} />

  <div
    use:portal
    class="pointer-events-none fixed inset-0 z-[70]"
    class:hidden={device === 'phone'}
    inert={device === 'phone'}
    data-testid="workspace-layer"
  >
    {#if device !== 'phone'}
      <div class="workspace-measure-probe" aria-hidden="true">
        <span bind:this={chatProbe} class="workspace-measure-chat"></span>
        <span bind:this={documentProbe} class="workspace-measure-document"></span>
      </div>
    {/if}
    {#if device !== 'phone' && visibleWindows.length > 0}
      <WorkspaceVeil />
      <button
        type="button"
        tabindex="-1"
        aria-label="Minimize all windows"
        class="pointer-events-auto fixed inset-0 cursor-default border-0 bg-transparent p-0"
        style:outline="none"
        style:box-shadow="none"
        data-testid="workspace-dismiss-backdrop"
        onpointerdown={(event) => { event.preventDefault(); event.stopPropagation(); }}
        onclick={(event) => { event.stopPropagation(); manager.showDashboard(); }}
      ></button>
    {/if}
    {#if device !== 'phone' && snapPreview}
      {@const previewRect = snapPreview === 'maximize'
        ? currentSafeRect
        : {
            ...currentSafeRect,
            x: snapPreview === 'right'
              ? currentSafeRect.x + currentSafeRect.width / 2
              : currentSafeRect.x,
            width: currentSafeRect.width / 2,
          }}
      <div
        aria-hidden="true"
        class="workspace-snap-preview pointer-events-none fixed rounded-2xl border-2 border-accent/70 bg-accent-subtle shadow-overlay"
        data-snap-target={snapPreview}
        data-testid="workspace-snap-preview"
        style={`left:${previewRect.x}px;top:${previewRect.y}px;width:${previewRect.width}px;height:${previewRect.height}px;z-index:79`}
      ></div>
    {/if}
    <!-- One stacking context for all windows: their z-index grows with their number, and must never pass the dock's. -->
    <div class="isolate" data-testid="workspace-windows">
    {#each mountedWindows as workspaceWindow (workspaceWindow.key)}
      <WorkspaceWindow
        window={workspaceWindow}
        {manager}
        onSnapPreview={(target) => snapPreview = target}
        inspectorExpanded={inspectorOpen(workspaceWindow.key)}
        inspectorName={isDocumentWindow(workspaceWindow) ? 'document sidebar' : undefined}
        onToggleInspector={inspectorToggleHandler(workspaceWindow)}
        parkWhenMinimized={parkable(workspaceWindow)}
        keepOpened={device === 'desktop'}
        canPark={() => entityRefs[workspaceWindow.key]?.canPark?.() ?? false}
        holdsUnsentWork={workspaceWindow.kind === 'conversation' ? () => conversationHoldsUnsentWork(workspaceWindow.entityId) : undefined}
        topicIcon={workspaceWindow.kind === 'conversation'
          ? conversations.find((item: Conversation) => item.conversation_id === workspaceWindow.entityId)?.icon ?? null
          : undefined}
      >
        {#snippet children()}
          <div class="contents" data-find-window use:findWindow={workspaceWindow.key}>
           {#if workspaceWindow.kind === 'attention'}
               {#key workspaceWindow.entityId}
                 <DeferredPrivateView
                   definition={focusedAttentionAction}
                   label="attention action"
                   viewProps={{
                     actionId: workspaceWindow.entityId,
                     onUnavailable: onAttentionUnavailable,
                     onDismiss: () => closeWindow(workspaceWindow.key),
                     onSettled: async (action: AttentionActionDetail) => {
                       closeWindow(workspaceWindow.key);
                       await onAttentionSettled?.(action);
                     },
                   }}
                 />
               {/key}
           {:else if workspaceWindow.kind === 'agent'}
             {@const agent = agents.find((item: Agent) => item.agent_id === workspaceWindow.entityId)}
            {#if agent}
              <AgentQuickChatModal
                bind:this={entityRefs[workspaceWindow.key]}
                {agent}
                embedded
                onClose={() => closeWindow(workspaceWindow.key)}
                onResolved={async (conversationId) => {
                  await manager.setResolvedConversation(workspaceWindow.key, conversationId);
                  if (!manager.snapshot().some((entry: WorkspaceWindowState) => entry.key === workspaceWindow.key)) return;
                  manager.updateMetadata(workspaceWindow.key, {
                    title: agent.display_name ?? agent.name,
                    status: 'active',
                  });
                  onAgentConversationResolved?.(workspaceWindow.key, conversationId);
                }}
                {onConversationInitialLoaded}
                inspectorOpen={inspectorOpen(workspaceWindow.key)}
                inspectorDocked={inspectorDocked(workspaceWindow)}
                onInspectorStateChange={(open) => setInspectorOpen(workspaceWindow.key, open)}
                onInspectorWidthChange={(width) => inspectorResized(workspaceWindow.key, width)}
              />
            {/if}
          {:else if workspaceWindow.kind === 'artifact' || workspaceWindow.kind === 'deliverable'}
            <div class="contents" use:documentPanels={workspaceWindow.key}>
              <DashboardDocument
                bind:this={entityRefs[workspaceWindow.key]}
                kind={workspaceWindow.kind}
                id={workspaceWindow.entityId}
                {manager}
                windowKey={workspaceWindow.key}
                sidebarOpen={workspaceWindow.sidebarOpen}
                onSidebarChange={(open) => setInspectorOpen(workspaceWindow.key, open)}
              />
            </div>
          {:else if workspaceWindow.kind === 'shared'}
            <div class="contents" use:documentPanels={workspaceWindow.key}>
              <DashboardSharedDocument bind:this={entityRefs[workspaceWindow.key]} itemId={workspaceWindow.entityId} {manager} windowKey={workspaceWindow.key}
                sidebarOpen={workspaceWindow.sidebarOpen} onSidebarChange={(open) => setInspectorOpen(workspaceWindow.key, open)} />
            </div>
          {:else}
            <DashboardEntityModal
              bind:this={entityRefs[workspaceWindow.key]}
              kind={workspaceWindow.kind}
              taskId={workspaceWindow.kind === 'task' ? workspaceWindow.entityId : null}
              conversationId={workspaceWindow.kind === 'conversation' ? workspaceWindow.entityId : null}
              scheduleId={workspaceWindow.kind === 'schedule' ? workspaceWindow.entityId : null}
              {agents}
              modalRefreshToken={workspaceWindow.refreshToken}
              embedded
               onClose={() => closeWindow(workspaceWindow.key)}
               {onConversationInitialLoaded}
               {onTaskMutationSettled}
               {onContinueConversation}
               {onOpenTask}
               {canMutateSchedule}
              onMetadataChange={(metadata) => manager.updateMetadata(workspaceWindow.key, metadata)}
              inspectorOpen={inspectorOpen(workspaceWindow.key)}
              inspectorDocked={inspectorDocked(workspaceWindow)}
              onInspectorStateChange={(open) => setInspectorOpen(workspaceWindow.key, open)}
              onInspectorWidthChange={(width) => inspectorResized(workspaceWindow.key, width)}
            />
          {/if}
          </div>
        {/snippet}
      </WorkspaceWindow>
    {/each}
    </div>
    {#if device !== 'phone'}
      <WorkspaceDock
        bind:this={dock}
        windows={$manager}
        {manager}
        {agents}
        {conversations}
        launcher={dockLauncher}
        project={dockProject}
        tasks={dockTasks}
        left={dockLeft}
        onTopChange={handleDockTop}
      />
      <WindowSwitcher
        {manager}
        tileOf={(window: WorkspaceWindowState) => dock?.switcherTile(window) ?? null}
        onFocusDock={() => dock?.focusDock()}
      />
    {/if}
  </div>

<style>
  .workspace-measure-probe {
    position: fixed; top: 0; left: 0; visibility: hidden; pointer-events: none; contain: layout style;
  }
  .workspace-measure-probe > span { display: block; height: 0; box-sizing: content-box; }
  /* A chat window: `--chat-assistant-measure` (70ch, a registered length resolved on the message element at the
     message size in the inherited UI font, not the prose font its text uses; ChatMessage.svelte) plus what the
     window adds around it, measured from the rendered layout: the window border, the timeline inset, the leading
     avatar and its gap, and the bubble inset (the bubble caps its text 2 px under 70ch). Paper has no avatar or
     bubble. */
  .workspace-measure-chat {
    width: 70ch; padding-right: 96.5px;
    font-size: var(--chat-message-font-size);
  }
  :global([data-theme-family='paper']) .workspace-measure-chat { padding-right: 51px; }
  /* A document window: the Rich markdown 70ch at its body font (rich-publication.css `.rich-markdown`) plus what
     the hosted document adds around it: its 16 px side padding (rich-conversation.css), the embedded body's
     padding (RichDeliverable.svelte `.embedded .rich-body`, in the same rem and viewport units), and the 1 px window
     frame on each side. */
  .workspace-measure-document {
    width: 70ch; font: 400 16.5px Archivo, system-ui, sans-serif;
    padding-right: calc(2 * 16px + 2 * clamp(0.85rem, 1.9vw, 1.2rem) + 2px);
  }

  .workspace-snap-preview {
    transition:
      left 180ms cubic-bezier(0.2, 0.8, 0.2, 1),
      top 180ms cubic-bezier(0.2, 0.8, 0.2, 1),
      width 180ms cubic-bezier(0.2, 0.8, 0.2, 1),
      height 180ms cubic-bezier(0.2, 0.8, 0.2, 1),
      opacity 180ms ease;
  }

  @media (prefers-reduced-motion: reduce) {
    .workspace-snap-preview {
      transition: none;
    }
  }
</style>
