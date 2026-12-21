<script lang="ts">
  import { onMount, untrack } from 'svelte';
  // The document measure is set in Archivo; declaring the face lets the probe measure with it.
  import '$lib/components/rich/rich-fonts.css';
  import { registerFindWorkspace } from '$lib/find';
  import { portal } from '$lib/actions/portal';
  import AgentQuickChatModal from './AgentQuickChatModal.svelte';
  import DeferredPrivateView from '$lib/components/ui/DeferredPrivateView.svelte';
  import { focusedAttentionAction } from '$lib/components/attention/focused-definition';
  import DashboardEntityModal from './DashboardEntityModal.svelte';
  import DashboardDocument from './DashboardDocument.svelte';
  import WorkspaceDock from './WorkspaceDock.svelte';
  import WorkspaceSwitcherPill from './WorkspaceSwitcherPill.svelte';
  import WorkspaceWindow from './WorkspaceWindow.svelte';
  import WorkspaceVeil from './WorkspaceVeil.svelte';
  import {
    workspaceDeviceClass,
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
    onCapacityCapped,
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
    onPhoneOpen = null,
    onPhoneEmptied = null,
  } = $props<{
    manager: WorkspaceManager;
    agents?: Agent[];
    conversations?: Conversation[];
    onConversationInitialLoaded?: (conversationId: string) => void | Promise<void>;
    onAgentConversationResolved?: (key: string, conversationId: string) => void;
    onCapacityCapped?: (limit: number) => void;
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
    /** On a phone, where windows do not show, the switcher pill opens a window's entity this way. */
    onPhoneOpen?: ((window: WorkspaceWindowState) => void) | null;
    /** The last window was closed from the phone's switcher with the keyboard: the page takes focus back. */
    onPhoneEmptied?: (() => void) | null;
    dockTasks?: TaskBoardItem[];
  }>();

  // A conversation window left minimized unmounts its body, so it costs no
  // rendering; the view reloads from resident stores and its persisted draft.
  // The mounted view vetoes parking while it still holds unsaved state.
  function parkable(windowState: WorkspaceWindowState): boolean {
    return windowState.kind === 'conversation';
  }

  let measuredDevice = $state<'desktop' | 'tablet' | 'phone'>('desktop');
  const device = $derived(deviceClass ?? measuredDevice);
  type WorkspaceEntityRef = WorkspaceEscapeTarget & {
    toggleInspector?: (open?: boolean) => Promise<void> | undefined;
    canPark?: () => boolean;
    sidebarWidth?: () => number | null;
  };
  type WorkspaceWindowRef = {
    focusInspectorToggle(): void;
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
  let windowRefs = $state<Record<string, WorkspaceWindowRef | undefined>>({});
  let inspectorStates = $state<Record<string, boolean | undefined>>({});
  let dockLeft = $state(12);
  let dockTop = $state<number | null>(null);
  let snapPreview = $state<'left' | 'right' | 'maximize' | null>(null);
  let currentSafeRect = $state<WorkspaceSafeRect>({ x: 0, y: 0, width: 0, height: 0 });
  const visibleWindows = $derived(
    $manager.filter((window: WorkspaceWindowState) => !window.minimized),
  );

  function closeWindow(key: string): void {
    entityRefs[key] = undefined;
    windowRefs[key] = undefined;
    inspectorStates[key] = undefined;
    manager.close(key);
  }

  function closeFocusedConversationInspector(): boolean {
    const key = manager.focusedTopVisibleKey();
    if (!key || inspectorStates[key] !== true) return false;
    const entity = entityRefs[key];
    if (!entity?.handleEscape()) return false;
    queueMicrotask(() => windowRefs[key]?.focusInspectorToggle());
    return true;
  }

  // A document window's panel is its sidebar. The window state holds it, so it follows the window through
  // revisions; the document reports its own default on mount.
  function isDocumentWindow(windowState: WorkspaceWindowState): boolean {
    return windowState.kind === 'artifact' || windowState.kind === 'deliverable';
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

  function setInspectorOpen(key: string, open: boolean, restoreFocus = false): void {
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
    if (restoreFocus && !open) queueMicrotask(() => windowRefs[key]?.focusInspectorToggle());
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

  function toggleInspector(key: string): void {
    const open = !inspectorOpen(key);
    setInspectorOpen(key, open);
    void entityRefs[key]?.toggleInspector?.(open);
  }

  function inspectorConversationId(windowState: WorkspaceWindowState): string | null {
    if (windowState.kind === 'conversation') return windowState.entityId;
    return windowState.resolvedConversationId ?? null;
  }

  function inspectorControlId(windowState: WorkspaceWindowState): string | undefined {
    const conversationId = inspectorConversationId(windowState);
    return conversationId ? `dashboard-conversation-inspector-${conversationId}` : undefined;
  }

  function inspectorToggleHandler(windowState: WorkspaceWindowState): (() => void) | undefined {
    return isDocumentWindow(windowState) || inspectorConversationId(windowState)
      ? () => toggleInspector(windowState.key)
      : undefined;
  }

  function handleKeydown(event: KeyboardEvent): void {
    if (event.defaultPrevented) return;
    if (event.key !== 'Escape') return;
    if ($blockingOverlayActive || document.querySelector('[data-blocking-overlay]')) return;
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
    for (const key of Object.keys(windowRefs)) {
      if (!mountedKeys.has(key)) windowRefs[key] = undefined;
    }
    for (const key of Object.keys(inspectorStates)) {
      if (!mountedKeys.has(key)) inspectorStates[key] = undefined;
    }
  });

  function safeRect(): WorkspaceSafeRect {
    const appContent = document.querySelector<HTMLElement>('[data-app-content="true"]');
    const bounds = appContent?.getBoundingClientRect();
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
    // The phone's switcher pill stands where the dock stands elsewhere.
    const dock = document.querySelector<HTMLElement>('[data-testid="workspace-dock"], [data-testid="workspace-switcher-pill"]');
    const pageBottom = appContent?.getBoundingClientRect().bottom ?? window.innerHeight;
    const value = dock ? `${Math.max(0, Math.ceil(pageBottom - dock.getBoundingClientRect().top)) + 8}px` : '0px';
    const root = document.documentElement;
    if (root.style.getPropertyValue('--workspace-dock-clearance') !== value) root.style.setProperty('--workspace-dock-clearance', value);
  }

  function syncViewport(): void {
    measuredDevice = workspaceDeviceClass(
      window.innerWidth,
      window.matchMedia?.('(any-pointer: coarse)').matches ?? false,
    );
    manager.setDevice(measuredDevice);
    const baseSafe = safeRect();
    const renderedDockTop = document.querySelector<HTMLElement>('[data-testid="workspace-dock"]')
      ?.getBoundingClientRect().top ?? dockTop;
    const safe = measuredDevice === 'phone'
      ? baseSafe
      : workspaceSafeRectAboveDock(baseSafe, renderedDockTop);
    currentSafeRect = safe;
    publishDockClearance(document.querySelector<HTMLElement>('[data-app-content="true"]'));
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
    {#each $manager.filter((window: WorkspaceWindowState) => device !== 'phone' || window.kind === 'artifact' || window.kind === 'deliverable') as workspaceWindow (workspaceWindow.key)}
      <WorkspaceWindow
        bind:this={windowRefs[workspaceWindow.key]}
        window={workspaceWindow}
        {manager}
        largeControls={device === 'tablet'}
        onSnapPreview={(target) => snapPreview = target}
        inspectorExpanded={inspectorOpen(workspaceWindow.key)}
        inspectorControlsId={inspectorControlId(workspaceWindow)}
        inspectorName={isDocumentWindow(workspaceWindow) ? 'document sidebar' : undefined}
        onToggleInspector={inspectorToggleHandler(workspaceWindow)}
        parkWhenMinimized={parkable(workspaceWindow)}
        canPark={() => entityRefs[workspaceWindow.key]?.canPark?.() ?? false}
        topicIcon={workspaceWindow.kind === 'conversation'
          ? conversations.find((item: Conversation) => item.conversation_id === workspaceWindow.entityId)?.icon ?? null
          : undefined}
      >
        {#snippet children()}
          <div class="contents" data-find-window inert={workspaceWindow.minimized} use:findWindow={workspaceWindow.key}>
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
                inspectorControlInHeader
                inspectorDocked={inspectorDocked(workspaceWindow)}
                onInspectorStateChange={(open) => setInspectorOpen(workspaceWindow.key, open, true)}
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
              inspectorControlInHeader={workspaceWindow.kind === 'conversation'}
              inspectorDocked={inspectorDocked(workspaceWindow)}
              onInspectorStateChange={(open) => setInspectorOpen(workspaceWindow.key, open, true)}
              onInspectorWidthChange={(width) => inspectorResized(workspaceWindow.key, width)}
            />
          {/if}
          </div>
        {/snippet}
      </WorkspaceWindow>
    {/each}
    {#if device !== 'phone'}
      <WorkspaceDock
        windows={$manager}
        {manager}
        {agents}
        {conversations}
        launcher={dockLauncher}
        project={dockProject}
        tasks={dockTasks}
        left={dockLeft}
        onTopChange={handleDockTop}
        {onCapacityCapped}
      />
    {/if}
  </div>
  {#if device === 'phone' && onPhoneOpen}
    <WorkspaceSwitcherPill
      onShownChange={() => publishDockClearance(document.querySelector<HTMLElement>('[data-app-content="true"]'))}
      windows={$manager}
      pinned={dockLauncher?.chats ?? []}
      {agents}
      {conversations}
      tasks={dockTasks}
      onOpen={onPhoneOpen}
      onClose={(window) => void manager.close(window.key)}
      onEmptiedFromKeyboard={onPhoneEmptied ?? undefined}
    />
  {/if}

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
