<script lang="ts">
  // The inspector loads on first open; most surfaces are read and written without it.
  import { loadInspectorTabs as loadInspector } from '$lib/components/lazy-component';
  import Button from '$lib/components/ui/Button.svelte';
  import { openHrefInWorkspace } from '$lib/dashboard/launcher';
  import { onDestroy, onMount, setContext, tick, untrack } from 'svelte';
  import { portal } from '$lib/actions/portal';
  import ChatHeaderActions from '$lib/components/chat/ChatHeaderActions.svelte';
  import { takeChatHeaderHost, takeChatHeaderSlot } from '$lib/components/chat/chat-header-slot';
  import { CommentWorkspace, provideCommentWorkspace } from '$lib/feedback/comment-workspace';
  import { forkAssistantMessageContext, type ForkAssistantMessage } from '$lib/chat-message-actions';
  import { SideThreadHub } from '$lib/side-threads/hub.svelte';
  import { provideSideThreads } from '$lib/side-threads/context';
  import { addToast } from '$lib/stores/toasts';
  import { asApiError } from '$lib/api/client';
  import DeferredView from '$lib/components/DeferredView.svelte';
  import SurfaceConversation from './SurfaceConversation.svelte';
  import SurfaceSession from './SurfaceSession.svelte';
  import SelectedSessionLead from './SelectedSessionLead.svelte';
  import { SessionNavigation } from './session-navigation.svelte';
  import { provideChatNavigation } from '$lib/chat-v2/navigation';
  import {
    conversationTimelineScope,
    sessionTimelineScope,
    type CommandV2Response,
    type RuntimeOverlaySnapshot,
    type WorkstreamRef,
    type TimelineScope,
    type WorkCategory,
  } from '$lib/chat-v2/types';
  import {
    activeRootSessionLineageIds,
  } from '$lib/ongoing-work';
  import {
    diagnosticsFreshness,
    FocusedSessionDiagnosticsController,
    type FocusedSessionDiagnosticsState,
  } from '$lib/focusedSessionDiagnostics';
  import { chatV2Api } from '$lib/chat-v2/api';
  import { holdConversation } from '$lib/chat-v2/conversation-controller.svelte';
  import { wsClient } from '$lib/ws/client';
  import {
    INSPECTOR_MAX_WIDTH,
    INSPECTOR_MIN_WIDTH,
  } from '$lib/stores/conversationInfo.svelte';
  import type { Agent, ContextUsage, Notification } from '$lib/types/api';
  import type { ConversationInfoTab } from '$lib/stores/conversationInfo.svelte';
  import { surfaceFeatures, type SurfaceLogsContext, type SurfaceVariant } from './features';

  /**
   * One conversation surface for every host. The conversation controller owns
   * the summary, the caller's access, the agent, the runtime and the send
   * pipeline; `variant` decides placement through `surfaceFeatures` only.
   * Hosts keep their chrome (title bars, tabs, sheets) and pass the
   * conversation id and layout callbacks, never conversation state.
   */
  let {
    conversationId,
    sessionId = '',
    variant,
    logsContext,
    agents = [],
    onInitialLoaded,
    composerFocusRequest = null,
    inspectorOpen = variant === 'window',
    keepInDock = true,
    inspectorDocked,
    onInspectorStateChange,
    onInspectorWidthChange,
    onSent,
    onCommandResponse,
    onRuntimeActiveChange,
    emptyLabel = 'Start the conversation.',
    composerAriaLabel,
    composerTestId,
    sendAriaLabel,
    sideThreadId = null,
    workItemId = null,
    onOpenAsWindow,
  }: {
    conversationId: string;
    /** Logs only: the session the transcript shows. Other variants follow the conversation's active session. */
    sessionId?: string;
    variant: SurfaceVariant;
    /** Logs only: the task step whose transcript this is, and display data for its deliverables. */
    logsContext?: SurfaceLogsContext;
    /** Agents the host already has, for naming delegates in the work tree. */
    agents?: Agent[];
    onInitialLoaded?: (conversationId: string) => void | Promise<void>;
    composerFocusRequest?: string | null;
    inspectorOpen?: boolean;
    /** Off for a chat that cannot be kept in the Dock (a task's control chat). */
    keepInDock?: boolean;
    /**
     * Set by a workspace window, which sizes itself for the inspector: true when the inspector fits beside the
     * full-width chat column, false when it should overlay the chat. Unset, the container width decides.
     */
    inspectorDocked?: boolean;
    onInspectorStateChange?: (open: boolean) => void;
    /** The reader resized the inspector with its separator. */
    onInspectorWidthChange?: (width: number) => void;
    onSent?: () => void | Promise<void>;
    onCommandResponse?: (response: CommandV2Response) => void | Promise<void>;
    onRuntimeActiveChange?: (active: boolean) => void;
    emptyLabel?: string;
    composerAriaLabel?: string;
    composerTestId?: string;
    sendAriaLabel?: string;
    /** Shows this side thread of the conversation (its own session) instead of the conversation; follow-ups go to it. */
    sideThreadId?: string | null;
    /** The work item that controls this conversation, when the host knows it; otherwise the conversation's detail names it. */
    workItemId?: string | null;
    /** Mini: a nested session opens the conversation as a window; the host decides how and closes itself. */
    onOpenAsWindow?: () => void;
  } = $props();
  const mountId = $props.id();

  const NARROW_WINDOW_WIDTH = 820;
  const DEFAULT_INSPECTOR_WIDTH = 352;
  const LEGACY_DEFAULT_INSPECTOR_WIDTH = 400;
  const MIN_CHAT_WIDTH = 480;
  const INSPECTOR_STORAGE_KEY = 'cognis.dashboardConversationInspector.width.v1';
  let inspectorTab = $state<ConversationInfoTab>('overview');
  let inspector = $state<{ openWork(category: WorkCategory): void } | undefined>();
  let pendingWork = $state<WorkCategory | null>(null);
  let chat: SurfaceConversation | undefined = $state();
  let displayedRoot = $state<WorkstreamRef | null>(null);
  let displayedRootScopeKey = $state('');
  let graphRequest = 0;
  let session: SurfaceSession | undefined = $state();

  let workspaceElement = $state<HTMLDivElement | null>(null);
  // The header actions live in the host's header row (see provideChatHeaderSlot); a host without one shows none.
  const headerSlot = takeChatHeaderSlot();
  const headerHost = takeChatHeaderHost();
  let headerControls = $state<HTMLElement | null>(null);
  let searchOpen = $state(false);
  let narrowInspectorElement = $state<HTMLElement | null>(null);
  let narrowLayout = $state(false);
  let containerWidth = $state(0);
  let inspectorWidth = $state(DEFAULT_INSPECTOR_WIDTH);
  let inspectorVisible = $state(untrack(() => inspectorOpen));
  // Named from the first render: a transcript's scope key does not contain the conversation id, so a first scope without one would stay in the shared timeline and drop its live frames.
  let effectiveConversationId = $state(untrack(() => conversationId));
  let displayedRuntimeActive = $state<boolean | null>(null);
  // The conversation's shared owner: live summary, the caller's access and the
  // agent, root session lineage and activity overviews through the shared cache.
  const held = holdConversation(() => effectiveConversationId || conversationId);
  const controller = $derived(held.controller);
  // Opened delegates, sub-sessions and managed conversations, with the way back.
  const navigation = new SessionNavigation({
    controller: () => controller,
    rootConversationId: () => effectiveConversationId,
    rootScope: () => rootScope,
    activeSessionId: () => activeSessionId,
  });
  const selectedSession = $derived(navigation.selected);
  // Hosts follow the conversation's own turn, also while a delegate is open in its place;
  // the logs drawer follows what it displays (a step run or the session it opened).
  const reportedRuntimeActive = $derived(selectedSession && variant !== 'logs'
    ? controller.turnActive
    : displayedRuntimeActive);
  $effect(() => {
    const active = reportedRuntimeActive;
    if (active === null) return;
    untrack(() => onRuntimeActiveChange?.(active));
  });
  /** Overviews apply only while the controller that read them is this view's and still current. */
  function holds(owner: typeof controller): boolean {
    return owner === controller && owner.current;
  }
  $effect(() => controller.watchLineage());
  // A transcript is read-only and names its step's agent itself; it may open before the step has a conversation.
  $effect(() => variant === 'logs' ? undefined : controller.watchAccess());
  let sessionDiagnostics = $state<FocusedSessionDiagnosticsState>({
    sessionId: null,
    contextUsage: null,
    freshness: 'unavailable',
  });
  // The root view's timeline already carries the active session's context
  // usage in its runtime overlay. It is shown when the measured session is the
  // displayed one; a selected child session, or a displayed session other than
  // the measured active one, uses the session-scoped diagnostics instead.
  let rootRuntimeScopeKey = $state<string | null>(null);
  let rootRuntimeLoadedScopeKey = $state<string | null>(null);
  let rootContextUsage = $state<{ scopeKey: string; usage: ContextUsage } | null>(null);
  const socketState = wsClient.state;
  let resizeCleanup: (() => void) | null = null;
  let resizeFrame: number | null = null;
  /** The root timeline: the task step or session transcript for logs, the conversation otherwise. */
  const rootScope = $derived.by<TimelineScope>(() => {
    // A side thread's events carry the parent conversation id, so its scope names only the session.
    if (sideThreadId) return sessionTimelineScope(sideThreadId);
    if (variant !== 'logs') return conversationTimelineScope(effectiveConversationId);
    const label = logsContext?.label;
    return logsContext?.stepRunId && logsContext.taskId
      ? { key: `task_step:${logsContext.stepRunId}`, kind: 'task_step', conversation_id: effectiveConversationId,
          session_id: sessionId, task_id: logsContext.taskId, step_run_id: logsContext.stepRunId, label }
      : { key: `session:${sessionId}`, kind: 'session', conversation_id: effectiveConversationId,
          session_id: sessionId, label };
  });
  const scope = $derived(navigation.scope);
  const controllingItemId = $derived(workItemId ?? controller.workItem?.id ?? null);
  const features = $derived(surfaceFeatures(variant, {
    readOnly: !controller.editableForCaller || Boolean(selectedSession),
    scopeKind: scope.kind,
    managed: selectedSession?.node?.kind === 'managed',
    sideThread: Boolean(sideThreadId),
    workItem: !controllingItemId ? null : controller.workItem?.closed ? 'closed' : 'usable',
  }));
  const rootAgent = $derived(variant === 'logs'
    ? agents.find((item: Agent) => item.agent_id === logsContext?.stepRun?.agent_id) ?? agents[0] ?? null
    : controller.agent);
  const selectedAgent = $derived(selectedSession?.node
    ? agents.find((item: Agent) => item.agent_id === selectedSession?.node?.agent_id)
      ?? (rootAgent?.agent_id === selectedSession.node.agent_id ? rootAgent : null)
    : rootAgent);
  /** The work tree names delegates by agent; the conversation's own agent is always among them. */
  const inspectorAgents = $derived(rootAgent && !agents.some((item: Agent) => item.agent_id === rootAgent.agent_id)
    ? [...agents, rootAgent] : agents);
  const canonicalRoot = $derived(displayedRootScopeKey === scope.key ? displayedRoot : null);
  const activeSessionId = $derived(variant === 'logs' ? sessionId : controller.summary?.active_session_id ?? '');
  const displayedSessionId = $derived(canonicalRoot?.session_id
    ?? selectedSession?.sessionId ?? activeSessionId);
  // A transcript's requests: those of its session lineage (the root's tree, also while a child is open) and its step.
  let lineageIds = $state<{ scopeKey: string; ids: Set<string> } | null>(null);
  const pendingModel = $derived(features.pendingInteractions !== 'lineage' ? null
    : logsContext?.taskId ? controller.pendingForTask(logsContext.taskId) : controller.pending);
  function belongsToTranscript(item: Notification): boolean {
    if (item.session_id) {
      // The opened delegate counts even when the work tree is unavailable or truncated.
      if (item.session_id === sessionId || item.session_id === selectedSession?.sessionId) return true;
      if (selectedSession?.node?.backing_session_ids?.includes(item.session_id)) return true;
      if (lineageIds?.scopeKey === rootScope.key && lineageIds.ids.has(item.session_id)) return true;
    }
    if (item.step_run_id && item.step_run_id === logsContext?.stepRunId) return true;
    // A request without a session or step run (a gate, a conversation-level request) is shown rather than hidden.
    return !item.session_id && !item.step_run_id && (!item.step_name || item.step_name === (logsContext?.stepRun?.step_name ?? logsContext?.label));
  }
  $effect(() => {
    void scope.key;
    displayedRoot = null;
    untrack(() => { void refreshDisplayedRoot(false); });
  });
  async function refreshDisplayedRoot(refresh = true): Promise<void> {
    const currentScope = scope;
    const request = ++graphRequest;
    const owner = controller;
    try {
      const overview = await owner.overview(currentScope, { refresh });
      // Also a cache hit handed out before an account or authority change.
      if (scope.key !== currentScope.key || request !== graphRequest || !holds(owner)) return;
      displayedRoot = overview.workstreams.find(node => node.key === node.root_key) ?? null;
      displayedRootScopeKey = currentScope.key;
      if (features.pendingInteractions === 'lineage') {
        const rootKey = rootScope.key;
        const tree = currentScope.key === rootKey ? overview : await owner.overview(rootScope, { refresh });
        if (rootScope.key !== rootKey || request !== graphRequest || !holds(owner)) return;
        lineageIds = { scopeKey: rootKey, ids: new Set(tree.workstreams.flatMap(node => [node.session_id, ...(node.backing_session_ids ?? [])])) };
      }
    } catch {
      // Retain the selected session while graph metadata is unavailable.
    }
  }
  const activeRootSessionIds = $derived(activeRootSessionLineageIds(controller.rootSessions, activeSessionId));
  const controllerSessionIds = $derived(selectedSession
    ? [
        displayedSessionId,
        ...(selectedSession.node?.backing_session_ids ?? []),
      ].filter(Boolean)
    : activeRootSessionIds.size > 0
      ? [...activeRootSessionIds]
      : [activeSessionId].filter(Boolean));
  const displayedControllerSessionIds = $derived(canonicalRoot?.backing_session_ids?.length
    ? canonicalRoot.backing_session_ids
    : controllerSessionIds);
  const diagnosticsScope = $derived(displayedSessionId
    ? sessionTimelineScope(
        displayedSessionId,
        selectedSession?.conversationId ?? effectiveConversationId,
      )
    : null);
  const inspectorIdBase = $derived(`dashboard-conversation-inspector-${effectiveConversationId}`);
  // One conversation can be open in several surfaces; each toggle controls its own inspector.
  const inspectorElementId = `${mountId}-inspector`;
  export function getInspectorState(): { open: boolean; controlsId: string } {
    return { open: inspectorVisible, controlsId: inspectorElementId };
  }

  const focusedDiagnosticsController = new FocusedSessionDiagnosticsController(
    wsClient,
    (selectedScope, options) => chatV2Api.snapshot(selectedScope, options),
    (state) => { sessionDiagnostics = state; },
  );

  const timelineContextUsage = $derived(
    !selectedSession
      && rootContextUsage
      && rootContextUsage.scopeKey === scope.key
      && Boolean(displayedSessionId)
      && rootContextUsage.usage.session_id === displayedSessionId
      ? rootContextUsage.usage
      : null,
  );
  // The root runtime measures the conversation's active session. Without a
  // measurement it is still authoritative for that session: the session
  // snapshot reads the same runtime metadata, at the cost of a second full
  // timeline download.
  const rootRuntimeCoversDisplayedSession = $derived(
    !selectedSession
      && rootRuntimeLoadedScopeKey === scope.key
      && Boolean(displayedSessionId)
      && (rootContextUsage?.scopeKey === scope.key
        ? Boolean(timelineContextUsage)
        : displayedSessionId === activeSessionId),
  );
  // Until the timeline's first load settles the inspector waits for it rather
  // than loading the same session separately.
  const sessionDiagnosticsNeeded = $derived(
    Boolean(selectedSession) || (rootRuntimeScopeKey === scope.key && !rootRuntimeCoversDisplayedSession),
  );

  const focusedDiagnostics = $derived.by((): FocusedSessionDiagnosticsState => {
    if (sessionDiagnosticsNeeded) return sessionDiagnostics;
    return {
      sessionId: displayedSessionId || null,
      contextUsage: timelineContextUsage,
      freshness: diagnosticsFreshness(timelineContextUsage, null, $socketState.status === 'connected'),
    };
  });

  function handleRootRuntime(runtime: RuntimeOverlaySnapshot | null): void {
    if (selectedSession) return;
    rootRuntimeScopeKey = scope.key;
    rootRuntimeLoadedScopeKey = runtime ? scope.key : null;
    // A failed or cleared timeline drops its measurement; an overlay without
    // usage keeps the last one, as the timeline's own merge does.
    if (!runtime) rootContextUsage = null;
    else if (runtime.context_usage) rootContextUsage = { scopeKey: scope.key, usage: runtime.context_usage };
  }

  $effect(() => {
    effectiveConversationId = conversationId;
    untrack(() => navigation.reset());
    void sessionId;
    void logsContext?.stepRunId;
  });

  $effect(() => {
    focusedDiagnosticsController.select(
      sessionDiagnosticsNeeded ? diagnosticsScope : null,
      selectedSession?.node ?? null,
      inspectorVisible,
    );
  });

  function handleCommandResponse(response: CommandV2Response): void {
    // A command can move the chat to another conversation (/new); the surface follows it in place.
    if (typeof response.data?.conversation_id === 'string' && response.data.conversation_id) {
      effectiveConversationId = response.data.conversation_id;
    }
    if (response.result_type === 'side_thread_started') {
      void sideThreads.startBtw(response.data?.thread as import('$lib/side-threads/types').SideThread);
    }
    void onCommandResponse?.(response);
  }

  async function viewSession(selectedSessionId: string, node?: WorkstreamRef): Promise<void> {
    if (features.navigation === 'window') {
      onOpenAsWindow?.();
      return;
    }
    // An overlaid inspector covers the chat; opening a session from it shows that session.
    if (await navigation.view(selectedSessionId, node) && narrowLayout) setInspectorOpen(false);
  }
  provideChatNavigation(() => scope, viewSession);

  // The conversation-wide comment list, side threads and forking, as on the conversation page.
  const comments = new CommentWorkspace(() => controller.editableForCaller);
  const commentState = comments.state;
  provideCommentWorkspace(comments);
  $effect(() => { comments.reset(effectiveConversationId); });
  $effect(() => comments.setRevealer(source => chat?.revealCommentSource(source) ?? Promise.resolve(false)));
  const sideThreads = new SideThreadHub();
  provideSideThreads(sideThreads);
  $effect(() => {
    const id = variant === 'logs' ? null : effectiveConversationId;
    const writable = controller.editableForCaller;
    untrack(() => sideThreads.bind(id, writable));
  });
  const forkAssistantMessage: ForkAssistantMessage = async (sourceSessionId, sourceSeq) => {
    try {
      const fork = await chatV2Api.forkAssistantMessage(effectiveConversationId, {
        source_session_id: sourceSessionId,
        source_seq: sourceSeq,
      });
      addToast('Conversation forked.', 'success');
      openHrefInWorkspace(`/chat/${encodeURIComponent(fork.conversation_id)}`);
    } catch (caught) {
      addToast(asApiError(caught).message, 'error', 4000, 'Unable to fork conversation');
      throw caught;
    }
  };
  setContext(forkAssistantMessageContext, forkAssistantMessage);

  async function openWork(category: WorkCategory): Promise<void> {
    inspectorTab = 'work';
    pendingWork = category;
    await toggleInspector(true);
  }

  // The inspector loads lazily; a work request made before it mounted applies once it has.
  $effect(() => {
    const category = pendingWork;
    if (!inspector || !category) return;
    untrack(() => {
      inspector?.openWork(category);
      pendingWork = null;
    });
  });

  function clampInspectorWidth(width: number): number {
    // A window hosting the chat grows by the inspector instead of narrowing the chat.
    const containerMaximum = containerWidth > 0 && inspectorDocked === undefined
      ? Math.max(INSPECTOR_MIN_WIDTH, containerWidth - MIN_CHAT_WIDTH)
      : INSPECTOR_MAX_WIDTH;
    return Math.round(Math.max(
      INSPECTOR_MIN_WIDTH,
      Math.min(INSPECTOR_MAX_WIDTH, containerMaximum, width),
    ));
  }

  function setContainerWidth(width: number): void {
    containerWidth = width;
    if (features.inspector === 'overlay') applyLayout(true);
    else applyLayout(inspectorDocked === undefined ? width < NARROW_WINDOW_WIDTH : !inspectorDocked);
  }

  function applyLayout(nextNarrowLayout: boolean): void {
    // A window that hosts the chat keeps the inspector open and only moves it over the chat.
    if (nextNarrowLayout && !narrowLayout && inspectorDocked === undefined) setInspectorOpen(false);
    narrowLayout = nextNarrowLayout;
    if (!nextNarrowLayout) inspectorWidth = clampInspectorWidth(inspectorWidth);
  }

  $effect(() => {
    if (features.inspector === 'adaptive' && inspectorDocked !== undefined) untrack(() => applyLayout(!inspectorDocked));
  });

  function focusableInspectorElements(): HTMLElement[] {
    if (!narrowInspectorElement) return [];
    return [...narrowInspectorElement.querySelectorAll<HTMLElement>(
      'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    )].filter((element) => !element.hasAttribute('hidden'));
  }

  function setInspectorOpen(open: boolean): void {
    if (inspectorVisible === open) return;
    inspectorVisible = open;
    onInspectorStateChange?.(open);
  }

  export async function toggleInspector(open?: boolean, restoreFocus = true): Promise<void> {
    const nextOpen = open ?? !inspectorVisible;
    setInspectorOpen(nextOpen);
    await tick();
    if (nextOpen && narrowLayout) {
      (focusableInspectorElements()[0] ?? narrowInspectorElement)?.focus({ preventScroll: true });
    } else if (!nextOpen && restoreFocus) {
      headerControls?.querySelector<HTMLButtonElement>('[data-testid="chat-header-info"]')?.focus({ preventScroll: true });
    }
  }

  function handleNarrowInspectorKeydown(event: KeyboardEvent): void {
    if (!narrowLayout || !inspectorVisible) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopImmediatePropagation();
      void toggleInspector(false);
      return;
    }
    if (event.key !== 'Tab') return;
    const focusable = focusableInspectorElements();
    if (focusable.length === 0) {
      event.preventDefault();
      narrowInspectorElement?.focus({ preventScroll: true });
      return;
    }
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  /**
   * True when unmounting this view loses no in-flight send or input. A selected
   * managed session keeps its unsaved instruction form only in component state.
   */
  export function canPark(): boolean {
    return selectedSession ? (session?.canPark() ?? true) : (chat?.canPark() ?? true);
  }

  /** The width the inspector takes beside the chat when there is room for it. */
  export function sidebarWidth(): number {
    return inspectorWidth;
  }

  export function handleEscape(): boolean {
    if (!narrowLayout || !inspectorVisible) return false;
    void toggleInspector(false, false);
    return true;
  }

  function cleanupResize(): void {
    if (resizeFrame !== null) cancelAnimationFrame(resizeFrame);
    resizeFrame = null;
    resizeCleanup?.();
    resizeCleanup = null;
  }

  function startResize(event: PointerEvent): void {
    if (event.button !== 0) return;
    const pointerId = event.pointerId;
    const startX = event.clientX;
    const startWidth = inspectorWidth;
    event.preventDefault();
    const move = (next: PointerEvent): void => {
      if (next.pointerId !== pointerId) return;
      if (resizeFrame !== null) cancelAnimationFrame(resizeFrame);
      resizeFrame = requestAnimationFrame(() => {
        inspectorWidth = clampInspectorWidth(startWidth + startX - next.clientX);
      });
    };
    const stop = (next: PointerEvent): void => {
      if (next.pointerId !== pointerId) return;
      cleanupResize();
      commitInspectorWidth(startWidth + startX - next.clientX);
    };
    document.addEventListener('pointermove', move, true);
    document.addEventListener('pointerup', stop, true);
    document.addEventListener('pointercancel', stop, true);
    resizeCleanup = () => {
      document.removeEventListener('pointermove', move, true);
      document.removeEventListener('pointerup', stop, true);
      document.removeEventListener('pointercancel', stop, true);
    };
  }

  function resizeWithKeyboard(event: KeyboardEvent): void {
    const step = event.shiftKey ? 40 : 10;
    let next = inspectorWidth;
    if (event.key === 'ArrowLeft') next += step;
    else if (event.key === 'ArrowRight') next -= step;
    else if (event.key === 'Home') next = INSPECTOR_MIN_WIDTH;
    else if (event.key === 'End') next = INSPECTOR_MAX_WIDTH;
    else return;
    event.preventDefault();
    commitInspectorWidth(next);
  }

  /** The reader set the inspector's width with its separator (pointer or keyboard). */
  function commitInspectorWidth(width: number): void {
    inspectorWidth = clampInspectorWidth(width);
    onInspectorWidthChange?.(inspectorWidth);
    try {
      window.localStorage.setItem(INSPECTOR_STORAGE_KEY, String(inspectorWidth));
    } catch {
      // Inspector width persistence is best effort.
    }
  }

  onMount(() => {
    try {
      const savedWidth = Number.parseFloat(window.localStorage.getItem(INSPECTOR_STORAGE_KEY) ?? '');
      if (Number.isFinite(savedWidth)) {
        inspectorWidth = savedWidth === LEGACY_DEFAULT_INSPECTOR_WIDTH
          ? DEFAULT_INSPECTOR_WIDTH
          : clampInspectorWidth(savedWidth);
      }
    } catch {
      // Keep the default width when browser storage is unavailable.
    }
    // A hosting window sizes itself by the inspector's real width, also when it restores an open inspector.
    onInspectorWidthChange?.(inspectorWidth);
    const element = workspaceElement;
    if (!element) return;
    setContainerWidth(element.getBoundingClientRect().width);
    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? element.getBoundingClientRect().width;
      setContainerWidth(width);
    });
    observer.observe(element);
    const unsubscribe = wsClient.subscribe(message => {
      if ('conversation_id' in message && message.conversation_id === scope.conversation_id
        && (['conversation_runtime_snapshot', 'conversation_state_delta', 'turn_started', 'turn_settled'].includes(message.type)
          || message.type === 'scope_invalidated'
            && ['chat_scope_changed', 'event_store_session_invalidated'].includes(message.reason))) {
        void refreshDisplayedRoot();
      }
    });
    return () => { observer.disconnect(); unsubscribe(); };
  });

  onDestroy(() => {
    navigation.reset();
    cleanupResize();
    focusedDiagnosticsController.dispose();
    comments.dispose();
    sideThreads.dispose();
  });
</script>

<div
  bind:this={workspaceElement}
  class="flex min-h-0 flex-1 flex-col"
  data-layout={narrowLayout ? 'narrow' : 'wide'}
  data-variant={variant}
  data-testid="chat-surface"
>
  {#if $headerSlot}
    <div bind:this={headerControls} use:portal={$headerSlot} class="flex shrink-0 items-center"
      data-testid="chat-header-controls" data-find-actions>
      <ChatHeaderActions conversation={controller.summary && { ...controller.summary, context: controller.context }} {keepInDock} origin={controller.origin}
        host={headerHost}
        {searchOpen}
        onToggleSearch={() => { if (searchOpen) chat?.closeSearch(); else void chat?.openSearch(); }}
        onOpenSearch={() => { void chat?.openSearch(); }}
        {comments}
        infoOpen={inspectorVisible} infoControls={inspectorElementId}
        onToggleInfo={() => { void toggleInspector(); }} />
    </div>
  {/if}
  {#if $commentState.active || $commentState.list}
    <DeferredView load={() => import('$lib/components/feedback/FeedbackConversationWorkspace.svelte')} label="Loading comments…">
      {#snippet children(loaded)}<loaded.default workspace={comments} conversationId={effectiveConversationId} viewport={workspaceElement} />{/snippet}
    </DeferredView>
  {/if}
  <div class="relative flex min-h-0 flex-1">
    <div
      class="flex min-w-0 flex-1 flex-col overflow-hidden"
      class:invisible={narrowLayout && inspectorVisible}
      data-testid="dashboard-conversation-chat"
      inert={narrowLayout && inspectorVisible}
      aria-hidden={narrowLayout && inspectorVisible}
    >
      {#if selectedSession}
        <SurfaceSession
          bind:this={session}
          session={selectedSession}
          {scope}
          parentConversationId={navigation.parentConversationId}
          agent={selectedAgent}
          controllerSessionIds={displayedControllerSessionIds}
          managedControls={features.managedControls}
          pending={pendingModel}
          pendingBelongs={pendingModel ? belongsToTranscript : null}
          deliverableFreshness={logsContext?.deliverableFreshness}
          onBack={() => { void navigation.back(); }}
          onNavigateParent={(id) => navigation.toParentConversation(id)}
          onOpenConversation={(id) => openHrefInWorkspace(`/chat/${encodeURIComponent(id)}`)}
          onViewSession={viewSession}
          onOpenWork={openWork}
          onRuntimeActiveChange={(active) => {
            displayedRuntimeActive = active;
            void refreshDisplayedRoot();
          }}
        />
      {:else}
      <div class="min-h-0 flex-1">
      <SurfaceConversation
        bind:this={chat}
        bind:searchOpen
        onRuntimeChange={handleRootRuntime}
        {composerFocusRequest}
        conversationId={effectiveConversationId}
        {sideThreadId}
        workItemId={features.composerTarget === 'work_item' ? controllingItemId : null}
        workClosed={controller.workItem?.closed ?? false}
        ongoingWork={features.ongoingWork}
        timelineScope={scope}
        controllerSessionIds={displayedControllerSessionIds}
        agent={rootAgent}
        readOnly={features.composerTarget !== 'conversation' && features.composerTarget !== 'side_thread'}
        stepRun={logsContext?.stepRun ?? null}
        deliverableFreshness={logsContext?.deliverableFreshness}
        {emptyLabel}
        {composerAriaLabel}
        {composerTestId}
        {sendAriaLabel}
        embedded
        initialAutoTail
        onCommandResponse={handleCommandResponse}
        onInitialLoaded={() => { held.recover(); void onInitialLoaded?.(effectiveConversationId); }}
        onViewSession={viewSession}
        onOpenWork={openWork}
        pending={pendingModel}
        pendingBelongs={pendingModel ? belongsToTranscript : null}
        {onSent}
        onRuntimeActiveChange={(active) => {
          displayedRuntimeActive = active;
          void refreshDisplayedRoot();
        }}
      />
      </div>
      {/if}
    </div>
    {#if narrowLayout && inspectorVisible && features.inspector}
      <Button
        variant="ghost"
        size="inline"
        aria-label="Close conversation inspector"
        class="absolute inset-0 z-10 h-full w-full appearance-none rounded-none border-0 bg-scrim/35 p-0 backdrop-blur-[1px]"
        onclick={() => { void toggleInspector(false); }}
      />
      <div
        bind:this={narrowInspectorElement}
        id={inspectorElementId}
        class="absolute inset-0 z-20 isolate w-full overflow-y-auto bg-canvas p-4"
        data-testid={`${inspectorIdBase}-mobile`}
        data-dashboard-conversation-inspector-overlay
        role={features.inspectorRole}
        aria-label="Conversation inspector"
        aria-modal={features.inspectorRole === 'region' ? undefined : 'false'}
        tabindex="-1"
        onkeydown={handleNarrowInspectorKeydown}
      >
        {@render inspectorTabs()}
      </div>
    {/if}
    {#if !narrowLayout && inspectorVisible && features.inspector}
      <aside
        id={inspectorElementId}
        class="relative shrink-0 overflow-y-auto border-l border-separator p-4"
        style={`width:${inspectorWidth}px`}
        data-testid={`${inspectorIdBase}-desktop`}
      >
        <!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
        <div
          role="separator"
          tabindex="0"
          aria-label="Resize conversation inspector"
          aria-orientation="vertical"
          aria-valuemin={INSPECTOR_MIN_WIDTH}
          aria-valuemax={INSPECTOR_MAX_WIDTH}
          aria-valuenow={inspectorWidth}
          aria-valuetext={`${inspectorWidth} pixels wide`}
          class="touch-resize-handle touch-resize-handle--left absolute -left-1 top-0 z-20 h-full w-2 cursor-col-resize touch-none focus-visible:bg-accent-subtle"
          data-testid={`${inspectorIdBase}-desktop-resizer`}
          onpointerdown={startResize}
          onkeydown={resizeWithKeyboard}
        ></div>
        {@render inspectorTabs()}
      </aside>
    {/if}
  </div>
</div>

{#snippet inspectorTabs()}
  <DeferredView load={loadInspector} label="Loading inspector…">
    {#snippet children(Inspector)}
      <Inspector
        bind:this={inspector}
        bind:activeTab={inspectorTab}
        {scope}
        treeScope={rootScope}
        sessionId={displayedSessionId}
        agents={inspectorAgents}
        initialTab="overview"
        testIdPrefix={inspectorIdBase}
        diagnosticStore={() => (navigation.selected ? session?.diagnosticStore() : chat?.diagnosticStore()) ?? null}
        onViewSession={viewSession}
        contextUsage={focusedDiagnostics.contextUsage}
        diagnosticsFreshness={focusedDiagnostics.freshness}
      >
        {#snippet lead()}
          {#if selectedSession}
            <SelectedSessionLead
              title={selectedSession.title}
              node={selectedSession.node}
              agents={inspectorAgents}
              onBack={() => { void navigation.back(); }}
            />
          {:else if variant !== 'logs' && !sideThreadId}
            <!-- Lazy, like the inspector: the same Conversation section as the conversation page. -->
            {#await import('./SurfaceConversationDetails.svelte') then { default: SurfaceConversationDetails }}
              <SurfaceConversationDetails {controller} contextUsage={focusedDiagnostics.contextUsage} />
            {/await}
          {/if}
        {/snippet}
      </Inspector>
    {/snippet}
  </DeferredView>
{/snippet}
