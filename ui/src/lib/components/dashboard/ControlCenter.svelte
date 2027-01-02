<script lang="ts">
  import { WaitingActivity } from '$lib/complete-waiting';
  import { startWorkspaceSession } from '$lib/dashboard/workspace-session';
  import { openHrefInWorkspace, registerDashboardLauncher, type DashboardLaunchInput } from '$lib/dashboard/launcher';
  import { workspaceOpenFailureMessage } from '$lib/dashboard/workspace-open-result';
  import type { WorkspaceOpenResult } from '$lib/dashboard/workspace';
  import { setWorkItemOpener } from '$lib/components/work/work-opener';
  import { onMount, untrack } from 'svelte';
  import { nativeVisibility } from '$lib/native/host';
  import { get } from 'svelte/store';

  import { goto } from '$app/navigation';
  import { openQuickChat } from '$lib/chat/quick-chat';
  import AttentionActionDialog from '$lib/components/attention/AttentionActionDialog.svelte';
  import type ResourceModalComponent from '$lib/components/library/ResourceModal.svelte';
  import CreateTaskModal from '$lib/components/tasks/CreateTaskModal.svelte';
  import AgentsDock from '$lib/components/dashboard/AgentsDock.svelte';
  import AppsDock from '$lib/components/dashboard/AppsDock.svelte';
  import HomeHeading from '$lib/components/dashboard/HomeHeading.svelte';
  import NeedsYouSection from '$lib/components/dashboard/NeedsYouSection.svelte';
  import PaletteLauncher from '$lib/components/dashboard/PaletteLauncher.svelte';
  import RecentConversationsSection from '$lib/components/dashboard/RecentConversationsSection.svelte';
  import RecentDocumentsSection from '$lib/components/dashboard/RecentDocumentsSection.svelte';
  import StarredSection from '$lib/components/dashboard/StarredSection.svelte';
  import UsageCard from '$lib/components/dashboard/UsageCard.svelte';
  import WorkInFlightSection from '$lib/components/dashboard/WorkInFlightSection.svelte';
  import type WorkspaceLayerComponent from '$lib/components/dashboard/WorkspaceLayer.svelte';
  import { api, asApiError } from '$lib/api/client';
  import { agentStripEntries, DASHBOARD_WORK_STATES, isHomeConversation, needsYouWork } from '$lib/dashboard/home';
  import { refreshWork, seedWorkScope, workScope, type ShownWorkItem } from '$lib/stores/workItems';
  import {
    dashboardSettling, flushSnapshots, readSnapshot, settleInitialLoads, trackInitialLoad, writeSnapshot,
  } from '$lib/dashboard/snapshot';
  import { preloadRichViewer } from '$lib/components/rich/preload';
  import { APP_LAUNCH_MARKER } from '$lib/share-links';
  import { recentItems, recordRecentItem } from '$lib/dashboard/recent-items';
  import { DOCK_CAPS, type DockAgentEntry, type DockAppEntry, type DockLauncher } from '$lib/dashboard/dock';
  import { dockAgentEntry, dockAppEntries, dockChangeSaved, dockChatEntries, dockProjectEntries } from '$lib/dashboard/dock-entries';
  import { dockChatSummaries, followDockChats, loadDockChats, markDockChatRead } from '$lib/dashboard/dock-chats';
  import { dockChatPinIds } from '$lib/dashboard/dock';
  import { phoneDock, phoneItemHref, phoneWindowHref } from '$lib/dashboard/phone-dock';
  import { keepDashboardContext } from '$lib/navigation/document-return';
  import { chatWork } from '$lib/stores/chatWork';
  import { appLaunchHref } from '$lib/packages';
  import { addToast } from '$lib/stores/toasts';
  import { useSectionConnectivity } from '$lib/connectivity-section.svelte';
  import { auth } from '$lib/stores/auth';
  import { shouldOfferOnboarding } from '$lib/setup';
   import { loadMainAssistant, mainAssistantId } from '$lib/stores/main-assistant';
  import {
    gettingStartedIssue,
    mergeDashboardIssues,
    providerNoticeIssues,
  } from '$lib/provider-notices';
  import { workspaceHealth } from '$lib/system';
  import { endedPageNotices } from '$lib/dashboard/notices';
  import {
    loadUserPreferences,
    saveUserPreferences,
    moveDockPin,
    setDockPinned as storeDockPinned,
    restoreNotice,
    userPreferences,
    userPreferencesReady,
  } from '$lib/stores/userPreferences';
  import {
    isDocumentKind,
    WorkspaceManager,
    workspaceDeviceClass,
    type WorkspaceWindowState,
  } from '$lib/dashboard/workspace';
  import { wsClient } from '$lib/ws/client';
  import {
    dashboardBatchRefreshesModal,
    subscribeDashboardRealtime,
    type DashboardRealtimeBatch,
  } from '$lib/dashboard/realtime';
  import {
    DashboardConversationProjectionGate,
    DashboardConversationReadTracker,
    withConversationRead,
    withKnownRead,
  } from '$lib/dashboard/conversation-read';
  import { loadCompletePausedColumn, reconcileTaskBoard } from '$lib/dashboard/task-board';
  import {
    AttentionActionTombstones,
    reconcileConversationProjection,
  } from '$lib/dashboard/conversation-reconciliation';
  import { LatestRequestGate } from '$lib/dashboard/request-gate';
  import { onSharesChanged } from '$lib/components/federation/shares-changed';
  import { federationAvailable } from '$lib/federation';
  import { loadSharedProjects, type ListedProject } from '$lib/projects/shared';
  import { RefreshCooldown, SidebarRefreshController } from '$lib/sidebar-refresh';
  import type {
    Agent,
    AgentDirectChat,
    AttentionActionDetail,
    AttentionActionSummary,
    Conversation,
    DashboardIssuesResponse,
    PackageConfigurationSummary,
    Project,
    Schedule,
    Skill,
    SystemDiagnostics,
    TaskBoard,
    Workflow
  } from '$lib/types/api';

  /**
   * `/` — the Control Center: a lightweight, independently-loading dashboard
   * composed from existing bounded APIs (task board, schedules, conversation
   * sidebar, agents, dashboard issues). Every section loads and errors
   * independently, and section refresh retains prior data on partial
   * failure so one flaky source never blanks the whole page.
   */

  // Coming back to the dashboard paints the picture of the last visit at once; every read below then
  // revalidates it in the background.
  interface HomeSnapshot {
    issues: DashboardIssuesResponse | null;
    diagnostics: SystemDiagnostics | null;
    agents: Agent[];
    board: TaskBoard | null;
    boardScopeKey: string;
    schedules: Schedule[] | null;
    conversations: Conversation[] | null;
    waitingConversations: Conversation[];
    waitingScopeKey: string | null;
    conversationsScopeKey: string;
    conversationsCursor: string | null;
    conversationsHasMore: boolean;
    directChats: AgentDirectChat[];
    projects: Project[];
    apps: PackageConfigurationSummary[];
    selectedProjectId: string;
    work: ShownWorkItem[];
  }
  function readDirectChat(chat: AgentDirectChat): AgentDirectChat {
    return { ...chat, conversation: withKnownRead(chat.conversation) };
  }
  const snapshotOwner = auth.getSnapshot().user?.email ?? null;
  const home = readSnapshot<HomeSnapshot>(snapshotOwner, 'home');
  if (home) seedWorkScope({ states: DASHBOARD_WORK_STATES, project_id: home.selectedProjectId || null }, home.work);
  // A cold dashboard shows its sections together once their first reads answered (or after a moment).
  let revealed = $state(home !== null);

  // Server data below is replaced whole, never mutated: raw state keeps it plain, so a return paints and
  // snapshots it without building and walking deep proxies over every list.
  let issues = $state.raw<DashboardIssuesResponse | null>(home?.issues ?? null);
  let issuesLoading = $state(!home);
  let issuesError = $state<string | null>(null);
  let diagnostics = $state.raw<SystemDiagnostics | null>(home?.diagnostics ?? null);
  const pageIssues = $derived([
    ...providerNoticeIssues($workspaceHealth.health),
    ...gettingStartedIssue(Boolean(
      diagnostics
      && shouldOfferOnboarding(diagnostics)
    )),
  ]);
  const displayedIssues = $derived(mergeDashboardIssues(issues, pageIssues));

  // A page-only notice that is gone has ended its incident: its dismissal must not hide the next one.
  // Only judged from what this visit has read (the snapshot's diagnostics may be old), once per key.
  let diagnosticsRead = $state(false);
  const endedAttempted = new Set<string>();
  $effect(() => {
    if (!$workspaceHealth.health || !diagnosticsRead || !$userPreferencesReady) return;
    const choices = $userPreferences.display.dismissed_notices;
    // A forgotten dismissal may be made and forgotten again later in this visit.
    for (const key of endedAttempted) if (!(key in choices)) endedAttempted.delete(key);
    for (const key of endedPageNotices(choices, pageIssues)) {
      if (endedAttempted.has(key)) continue;
      endedAttempted.add(key);
      void restoreNotice(key).catch(() => undefined);
    }
  });

  let agents = $state.raw<Agent[]>(home?.agents ?? []);
  let agentsError = $state<string | null>(null);

  let board = $state.raw<TaskBoard | null>(home?.board ?? null);
  let boardScopeKey = $state(home?.boardScopeKey ?? '');
  let boardLoading = $state(!home?.board);
  let boardError = $state<string | null>(null);
  let boardLoadGeneration = 0;
  let boardLoadController: AbortController | null = null;
  const recentTaskAppendGate = new LatestRequestGate();
  let recentTasksLoading = $state(false);
  let recentTasksError = $state<string | null>(null);

  let schedules = $state.raw<Schedule[] | null>(home?.schedules ?? null);
  let schedulesError = $state<string | null>(null);

  let conversations = $state.raw<Conversation[] | null>(home?.conversations?.map(withKnownRead) ?? null);
  let waitingConversations = $state.raw<Conversation[]>((home?.waitingConversations ?? []).map(withKnownRead));
  let waitingLoadError = $state<string | null>(null);
  let waitingScopeKey = $state<string | null>(home?.waitingScopeKey ?? null);
  const waitingActivity = new WaitingActivity();
  let workspaceConversationMetadata = $state.raw<Record<string, Conversation>>({});
  const pendingConversationInitialLoads = new Set<string>();
  const pendingWorkspaceConversationPatches = new Map<string, {
    generation: number;
    patch: DashboardRealtimeBatch['conversationPatches'][number];
  }>();
  const appliedWorkspaceConversationGenerations = new Map<string, number>();
  let workspaceConversationGeneration = 0;
  const requestedWorkspaceConversationIds = new Set<string>();
  const attentionActionTombstones = new AttentionActionTombstones();
  let conversationsLoading = $state(!home?.conversations);
  let conversationsError = $state<string | null>(null);
  let conversationsAppendError = $state<string | null>(null);
  let conversationsCursor = $state<string | null>(home?.conversationsCursor ?? null);
  let conversationsHasMore = $state(home?.conversationsHasMore ?? false);
  let conversationsAppendLoading = $state(false);

  // Notice precedence ($lib/connectivity): sections hide load errors while the
  // global connection banner applies, and everything that failed reloads once
  // the connection is restored.
  const net = useSectionConnectivity({
    hasError: () => Boolean(
      issuesError || agentsError || boardError || recentTasksError || schedulesError
      || waitingLoadError || conversationsError || conversationsAppendError
    ),
    retry: () => refreshAll(),
  });
  const shown = (error: string | null): string | null => (net.hideErrors ? null : error);
  // A section whose first load failed meanwhile shows its loading state.
  const waiting = (error: string | null): boolean => net.hideErrors && Boolean(error);
  let conversationsScopeKey = $state(home?.conversationsScopeKey ?? '');
  let conversationLoadController: AbortController | null = null;
  let conversationAppendController: AbortController | null = null;
  let selectedProjectId = $state(home?.selectedProjectId ?? '');
  let projects = $state.raw<Project[]>(home?.projects ?? []);
  // Projects of other instances. Only the dock has them: nothing here can be filtered by them or put into them.
  let sharedProjects = $state.raw<ListedProject[]>([]);
  let apps = $state.raw<PackageConfigurationSummary[]>(home?.apps ?? []);
  let appLoadGeneration = 0;
  let projectLoadGeneration = 0;
  let directChats = $state.raw<AgentDirectChat[]>((home?.directChats ?? []).map(readDirectChat));
  let directChatsGeneration = 0;
  let selectedAgent = $state<Agent | null>(null);
  let selectedDocument = $state<{ kind: 'artifact' | 'deliverable'; id: string } | null>(null);
  let documentModal = $state<ResourceModalComponent | undefined>();

  let selectedAttentionId = $state<string | null>(null);
  let selectedAttentionTitle = $state('');
  let selectedAttentionOrigin = $state<HTMLElement | null>(null);
  let selectedAttentionFallback = $state<HTMLElement | null>(null);
  const attentionOrigins = new Map<
    string,
    { origin: HTMLElement; fallback: HTMLElement | null }
  >();
  let selectedEntity = $state<
    | { kind: 'task' | 'conversation'; id: string }
    | { kind: 'schedule'; id: string }
    | null
  >(null);
  let modalRefreshToken = $state(0);
  let workspaceGateEnabled = $state(false);
  let workspaceGateCaptured = $state(false);
  let workspacePersistenceStarted = false;
  let mounted = $state(false);
  let workspaceOwner: string | null = null;
  // Default to the safe blocking-modal mode until the browser viewport is measured.
  let workspaceDevice = $state<'desktop' | 'tablet' | 'phone'>('phone');
  const conversationProjectionGate = new DashboardConversationProjectionGate();
  const readTracker = new DashboardConversationReadTracker({
    markRead: (conversationId) => api.conversations.markRead(conversationId),
    // Every source an unread indicator reads is cleared with the read: the agents' dock dots read the direct
    // chats, the kept chats their summaries and the windows their cached metadata.
    optimisticRead: (conversationId, readThrough) => {
      const read = <T extends Conversation>(item: T): T => (
        item.conversation_id === conversationId ? withConversationRead(item, readThrough) : item
      );
      waitingConversations = waitingConversations.map(read);
      directChats = directChats.map((chat) => (
        chat.conversation.conversation_id === conversationId
          ? { ...chat, conversation: withConversationRead(chat.conversation, readThrough) }
          : chat
      ));
      const cached = workspaceConversationMetadata[conversationId];
      if (cached) workspaceConversationMetadata = { ...workspaceConversationMetadata, [conversationId]: withConversationRead(cached, readThrough) };
      markDockChatRead(conversationId, readThrough);
      if (conversations) conversations = conversations.map(read);
    },
    reconcile: async () => {
      await Promise.all([loadConversations({ observeOpenUnread: false }), loadDirectChats()]);
    },
    isRetryable: (error) => {
      const status = asApiError(error).status ?? 0;
      return status === 0 || status === 408 || status === 429 || status >= 500;
    },
  });
  $effect(() => {
    void $nativeVisibility;
    untrack(() => readTracker.resume([
      ...(conversations ?? []),
      ...waitingConversations,
      ...directChats.map((chat) => chat.conversation),
      ...Object.values(workspaceConversationMetadata),
    ]));
  });
  const workspaceManager = new WorkspaceManager(
    'desktop',
    { x: 0, y: 0, width: 1440, height: 900 },
    (window: WorkspaceWindowState) => {
      if (window.kind === 'attention') {
        const focusTarget = attentionOrigins.get(window.key);
        attentionOrigins.delete(window.key);
        queueMicrotask(() => restoreAttentionFocus(focusTarget));
      }
      const conversationId = window.kind === 'conversation'
        ? window.entityId
        : window.resolvedConversationId;
      if (conversationId) {
        pendingConversationInitialLoads.delete(conversationId);
        readTracker.close(conversationId);
      }
    },
    (window: WorkspaceWindowState, visible: boolean) => {
      const conversationId = window.kind === 'conversation'
        ? window.entityId
        : window.resolvedConversationId;
      if (!conversationId) return;
      if (!visible || effectiveWorkspaceDevice() === 'phone') {
        readTracker.suspend(conversationId);
        return;
      }
      readTracker.open(conversationId);
      // A reply that arrived while the window was out of the way is read when it comes back in front.
      const unread = [
        workspaceConversationMetadata[conversationId],
        directChats.find((chat) => chat.conversation.conversation_id === conversationId)?.conversation,
        waitingConversations.find((item) => item.conversation_id === conversationId),
      ].find((item) => item?.has_unread);
      if (unread) void readTracker.observe([unread]);
    },
  );
  const openWorkspaceConversationIds = $derived(
    workspaceDevice === 'phone'
      ? []
      : $workspaceManager.filter((window) => !window.minimized).flatMap((window) => (
          window.kind === 'conversation'
            ? [window.entityId]
            : window.resolvedConversationId ? [window.resolvedConversationId] : []
        )),
  );
  const agentEntries = $derived(agentStripEntries(agents, directChats, waitingConversations));

  // The dock's left group (desktop and tablet). An agent's tile shows the state of its main chat
  // only. Its last activity follows the design's definition.
  const dockAgents = $derived.by((): DockAgentEntry[] => {
    const now = Date.now();
    const work = $chatWork;
    return agentEntries.map((entry) => {
      const agentId = entry.agent.agent_id;
      const mainId = entry.conversation?.conversation_id;
      return dockAgentEntry({
        agent: entry.agent,
        directActivity: entry.lastActivity,
        // The tile opens the agent's main chat; every other chat of the agent is a topic.
        chats: entry.conversation ? [entry.conversation] : [],
        topics: [
          ...(conversations ?? []),
          ...waitingConversations,
        ].filter((conversation) => conversation.agent_id === agentId && conversation.conversation_id !== mainId),
        work,
        openConversationIds: openWorkspaceConversationIds,
      }, now);
    });
  });
  onMount(() => void loadMainAssistant());
  const dockApps = $derived.by((): DockAppEntry[] => dockAppEntries(apps, $recentItems, Date.now()));
  const dockLauncher = $derived<DockLauncher>({
    agents: dockAgents,
    apps: dockApps,
    projects: dockProjectEntries([...projects, ...sharedProjects]),
    chats: dockChatEntries({
      pins: $userPreferences.display.dock_pins, summaries: $dockChatSummaries, agents, work: $chatWork,
      openConversationIds: openWorkspaceConversationIds,
    }),
    pins: $userPreferences.display.dock_pins,
    lead: dockAgents.find((entry) => entry.agent.agent_id === $mainAssistantId)?.key,
    caps: workspaceDevice === 'tablet' ? DOCK_CAPS.tablet : DOCK_CAPS.desktop,
    openAgent: (agent) => void selectAgent(agent),
    newTopicChat: (agent) => openNewChat(agent.agent_id),
    showRunningWork: (entry) => {
      if (entry.runningWorkConversationId) void openConversation(entry.runningWorkConversationId);
    },
    // Like an app tile: the entry document opens in a window, an app without one on its page.
    openApp: (app) => void openHrefInWorkspace(appLaunchHref({ id: app.id, entry: app.entry })),
    openProject: (project) => void goto(`/projects/${encodeURIComponent(project.project_id)}`),
    openChat: (conversation) => void openConversation(conversation.conversation_id),
    setPinned: setDockPinned,
    movePin: (key, position) => dockChangeSaved(moveDockPin(key, position), reportDockError),
    // No agent, so the quick composer routes; the project is the dashboard's own.
    newChat: () => openQuickChat(),
  });
  const dockShown = $derived(workspaceGateEnabled && workspaceDevice !== 'phone');
  // A phone opens chats, tasks and documents as pages and shows no windows, so the window layer and
  // the modals (with the chat and document viewers they carry) load only on a larger screen or when
  // one is opened. Once loaded they stay, so windows opened on a larger screen remain mounted.
  let surfaces = $state<{
    WorkspaceLayer: typeof WorkspaceLayerComponent;
    ResourceModal: typeof ResourceModalComponent;
    DashboardEntityModal: typeof import('$lib/components/dashboard/DashboardEntityModal.svelte').default;
    AgentQuickChatModal: typeof import('$lib/components/dashboard/AgentQuickChatModal.svelte').default;
  } | null>(null);
  let surfacesRequested = false;
  $effect(() => {
    if (surfacesRequested || (workspaceDevice === 'phone' && !selectedEntity && !selectedDocument && !selectedAgent)) return;
    surfacesRequested = true;
    void Promise.all([
      import('$lib/components/dashboard/WorkspaceLayer.svelte'),
      import('$lib/components/library/ResourceModal.svelte'),
      import('$lib/components/dashboard/DashboardEntityModal.svelte'),
      import('$lib/components/dashboard/AgentQuickChatModal.svelte'),
    ]).then(([layer, resource, entity, agentChat]) => {
      surfaces = { WorkspaceLayer: layer.default, ResourceModal: resource.default, DashboardEntityModal: entity.default, AgentQuickChatModal: agentChat.default };
    });
  });
  // Kept chats are read once each and follow live changes; the phone lists them in its switcher.
  $effect(() => loadDockChats($auth.user?.email ?? null, dockChatPinIds($userPreferences.display.dock_pins)));
  onMount(followDockChats);
  const dockTasks = $derived(Object.values(board?.columns ?? {}).flatMap((column) => column.items));

  /** Keeps or removes a dock item; the pins live in display preferences, which agents manage too. */
  function setDockPinned(key: string, pinned: boolean): Promise<boolean> {
    return dockChangeSaved(storeDockPinned(key, pinned), reportDockError);
  }

  const reportDockError = (caught: unknown) => addToast(asApiError(caught).message || 'Could not update the Dock.', 'error');
  // Needs you and Work in flight read one live list of the person's work (the project's, when one is chosen).
  const workView = $derived(workScope({ states: DASHBOARD_WORK_STATES, project_id: selectedProjectId || null }));
  const waitingItems = $derived(needsYouWork($workView.items));
  const canonicalWorkspaceConversations = $derived(
    Object.values(workspaceConversationMetadata),
  );

  let showCreateTaskModal = $state(false);
  let creatingTask = $state(false);
  let createTaskDeps = $state<{ workflows: Workflow[]; projects: Project[]; skills: Skill[]; conversations: Conversation[] } | null>(null);

  async function loadIssues(): Promise<void> {
    issuesLoading = true;
    try {
      issues = await api.dashboard.issues();
      issuesError = null;
    } catch (caught) {
      issuesError = asApiError(caught).message || 'Could not load system issues.';
    } finally {
      issuesLoading = false;
    }
  }

  async function loadDiagnostics(): Promise<void> {
    try {
      if (auth.getSnapshot().user?.role !== 'admin') {
        diagnostics = null;
        return;
      }
      try {
        diagnostics = await api.system.diagnostics();
      } catch {
        diagnostics = null;
        return;
      }
    } finally {
      diagnosticsRead = true;
    }
  }

  async function loadAgents(): Promise<void> {
    try {
      const items = await api.agents.listAll({ include_system: false, include_contacts: true });
      agents = items.filter((agent) => !agent.hidden && !agent.disabled && !agent.is_system);
      agentsError = null;
    } catch (caught) {
      agentsError = asApiError(caught).message || 'Could not load agents.';
    }
  }

  async function loadBoard(
    { invalidatedTaskIds = new Set<string>() }: {
      invalidatedTaskIds?: Set<string>;
    } = {},
  ): Promise<void> {
    const generation = ++boardLoadGeneration;
    const requestScopeKey = selectedProjectId;
    if (waitingScopeKey !== requestScopeKey) {
      waitingScopeKey = requestScopeKey;
      waitingConversations = [];
      waitingLoadError = null;
    }
    boardLoadController?.abort();
    const controller = new AbortController();
    boardLoadController = controller;
    boardLoading = true;
    try {
      let nextBoard = await api.tasks.board({
        // Deep enough to count what finished today.
        limit: 20,
        project_id: selectedProjectId || null,
        include_progress_summary: 1,
        include_attention_actions: 1,
        progress_limit: 5
      }, { signal: controller.signal });
      if (controller.signal.aborted || generation !== boardLoadGeneration) return;
      const initialPaused = nextBoard.columns.paused;
      if (initialPaused?.has_more) {
        const completePaused = await loadCompletePausedColumn(
          initialPaused,
          (cursor, signal) => api.tasks.boardColumn('paused', {
            cursor,
            limit: 100,
            include_progress_summary: 1,
            progress_limit: 100,
            project_id: selectedProjectId || null,
            include_attention_actions: 1,
          }, { signal }),
          controller.signal,
          () => generation === boardLoadGeneration,
        );
        if (!completePaused) return;
        nextBoard.columns.paused = completePaused;
      }
      if (controller.signal.aborted || generation !== boardLoadGeneration) return;
      if (
        board?.columns.done
        && boardScopeKey === requestScopeKey
      ) {
        nextBoard = reconcileTaskBoard(board, nextBoard, invalidatedTaskIds);
      }
      board = nextBoard;
      boardScopeKey = requestScopeKey;
      boardError = null;
    } catch (caught) {
      if (controller.signal.aborted || generation !== boardLoadGeneration) return;
      boardError = asApiError(caught).message || 'Could not load tasks.';
    } finally {
      if (generation === boardLoadGeneration) {
        boardLoading = false;
        boardLoadController = null;
      }
    }
  }

  function mergeTaskItems(
    current: TaskBoard['columns'][string]['items'],
    incoming: TaskBoard['columns'][string]['items'],
  ): TaskBoard['columns'][string]['items'] {
    const seen = new Set(current.map((item) => item.task_id));
    return [...current, ...incoming.filter((item) => !seen.has(item.task_id))];
  }

  async function loadMoreRecentTasks(): Promise<void> {
    const done = board?.columns.done;
    if (boardLoading || !done?.has_more || !done.cursor || recentTasksLoading) return;
    const requestScope = selectedProjectId;
    const appendTicket = recentTaskAppendGate.start();
    const appendController = appendTicket.controller;
    const requestCursor = done.cursor;
    recentTasksLoading = true;
    recentTasksError = null;
    try {
      const page = await api.tasks.boardColumn('done', {
        cursor: done.cursor,
        limit: 20,
        project_id: selectedProjectId || null,
        include_attention_actions: 1,
      }, { signal: appendController.signal });
      if (
        appendController.signal.aborted
        || !board
        || requestScope !== selectedProjectId
        || !recentTaskAppendGate.isCurrent(appendTicket)
      ) return;
      board = {
        ...board,
        columns: {
          ...board.columns,
          done: {
            ...page,
            cursor: page.cursor === requestCursor ? null : page.cursor,
            has_more: page.has_more && page.cursor !== requestCursor,
            items: mergeTaskItems(board.columns.done.items, page.items),
            groups: [...(board.columns.done.groups ?? []), ...(page.groups ?? []).filter(
              (group) => !(board?.columns.done.groups ?? []).some((item) => item.key === group.key),
            )],
          },
        },
      };
    } catch (caught) {
      if (
        !appendController.signal.aborted
        && requestScope === selectedProjectId
        && recentTaskAppendGate.isCurrent(appendTicket)
      ) {
        recentTasksError = asApiError(caught).message || 'Could not load more tasks.';
      }
    } finally {
      if (recentTaskAppendGate.finish(appendTicket)) {
        recentTasksLoading = false;
      }
    }
  }

  function invalidateRecentTaskAppend(): void {
    recentTaskAppendGate.invalidate();
    recentTasksLoading = false;
    recentTasksError = null;
    if (!board?.columns.done) return;
    board = {
      ...board,
      columns: {
        ...board.columns,
        done: {
          ...board.columns.done,
          cursor: null,
          has_more: false,
        },
      },
    };
  }

  let schedulesRequest = 0;

  async function loadSchedules(): Promise<void> {
    // Only the latest load may commit; an older one can settle later.
    const request = ++schedulesRequest;
    try {
      const next = await api.schedules.list({ enabled: true });
      if (request !== schedulesRequest) return;
      schedules = next;
      schedulesError = null;
    } catch (caught) {
      if (request !== schedulesRequest) return;
      schedulesError = asApiError(caught).message || 'Could not load schedules.';
    }
  }

  async function loadConversations(
    { observeOpenUnread = true, append = false, reset = false, reconcileIds = new Set<string>() }: {
      observeOpenUnread?: boolean;
      append?: boolean;
      reset?: boolean;
      reconcileIds?: Set<string>;
    } = {},
  ): Promise<void> {
    if (append && (!conversationsHasMore || !conversationsCursor || conversationsAppendLoading)) {
      return;
    }
    const requestScopeKey = selectedProjectId;
    const metadataGeneration = ++workspaceConversationGeneration;
    const loadGeneration = append ? null : conversationProjectionGate.begin();
    if (!append) {
      conversationLoadController?.abort();
      conversationLoadController = new AbortController();
      if (reset) {
        conversations = null;
        waitingConversations = [];
        conversationsCursor = null;
        conversationsHasMore = false;
      }
    } else {
      conversationAppendController = new AbortController();
    }
    const requestController = append ? conversationAppendController : conversationLoadController;
    const requestCursor = append ? conversationsCursor : null;
    if (append) conversationsAppendLoading = true;
    else conversationsLoading = true;
    if (append) conversationsAppendError = null;
    const isCurrent = () => (
      !requestController?.signal.aborted
      && requestScopeKey === selectedProjectId
      && (loadGeneration === null || conversationProjectionGate.isCurrent(loadGeneration))
    );
    // Waiting has its own completion boundary; a failed or slow history read
    // must neither discard fresh unread rows nor suppress its freshness state.
    if (!append) {
      void api.conversations.waiting({
        contextType: 'web',
        projectId: selectedProjectId || null,
      }, {
        signal: requestController?.signal, activity: waitingActivity,
        scope: JSON.stringify([auth.getSnapshot().user?.email, requestScopeKey]),
      }).then(items => {
        if (!isCurrent()) return;
        waitingConversations = items.filter(isHomeConversation)
          .map(item => cacheConversationMetadata(item, metadataGeneration));
        waitingLoadError = null;
        if (observeOpenUnread) void readTracker.observe(waitingConversations);
      }).catch(caught => {
        if (isCurrent()) waitingLoadError = asApiError(caught).message;
      });
    }
    try {
      const [page, reconciledDetails] = await Promise.all([
        api.conversations.list(requestCursor, {
          status: 'active',
          contextType: 'web',
          includeAgentDirect: false,
          includeAttentionActions: true,
          projectId: selectedProjectId || null,
          limit: 20,
        }, { signal: requestController?.signal }),
        Promise.all([...reconcileIds].map((conversationId) => (
          api.conversations.detail(conversationId, {
            includeState: false,
            includeAttentionActions: true,
          }).catch(() => null)
        ))),
      ]);
      if (
        requestScopeKey !== selectedProjectId
        || (loadGeneration !== null && !conversationProjectionGate.isCurrent(loadGeneration))
      ) return;
      const next = page.items.filter(isHomeConversation);
      const canonicalNext = next.map((conversation) => (
        cacheConversationMetadata(conversation, metadataGeneration)
      ));
      if (append) {
        const seen = new Set((conversations ?? []).map((item) => item.conversation_id));
        const appended = reconcileConversationProjection(
          [],
          canonicalNext.filter((item) => !seen.has(item.conversation_id)),
          [],
          attentionActionTombstones,
        );
        conversations = [...(conversations ?? []), ...appended];
      } else {
        const reconciled = reconciledDetails
          .filter((item): item is Conversation => Boolean(item));
        conversations = reconcileConversationProjection(
          conversations ?? [],
          canonicalNext,
          reconciled,
          attentionActionTombstones,
          matchesDashboardConversationFilters,
        ).map((item) => (
          canonicalNext.some((canonical) => canonical.conversation_id === item.conversation_id)
            ? item
            : cacheConversationMetadata(item, metadataGeneration)
        ));
      }
      const repeatedCursor = append && page.cursor === requestCursor;
      const preserveLoadedTail = (
        !append
        && !reset
        && conversationsScopeKey === requestScopeKey
      );
      const retainedCursor = preserveLoadedTail ? conversationsCursor : null;
      const retainedHasMore = preserveLoadedTail ? conversationsHasMore : false;
      // A refresh must not reopen a tail already paged to its end: the first page's cursor would repeat rows.
      const exhaustedTail = preserveLoadedTail && !conversationsHasMore && (conversations?.length ?? 0) > page.items.length;
      conversationsCursor = repeatedCursor || exhaustedTail ? null : (retainedCursor ?? page.cursor);
      conversationsHasMore = (retainedCursor ? retainedHasMore : page.has_more) && !repeatedCursor && !exhaustedTail;
      conversationsScopeKey = requestScopeKey;
      conversationsError = null;
      if (observeOpenUnread) void readTracker.observe([
        ...canonicalNext, ...waitingConversations,
        ...reconciledDetails.filter((item): item is Conversation => Boolean(item)),
      ]);
    } catch (caught) {
      if (
        requestScopeKey !== selectedProjectId
        || (loadGeneration !== null && !conversationProjectionGate.isCurrent(loadGeneration))
      ) return;
      if (append) {
        conversationsAppendError = asApiError(caught).message || 'Could not load more conversations.';
      } else {
        conversationsError = asApiError(caught).message || 'Could not load conversations.';
      }
    } finally {
      if (append && requestController === conversationAppendController) {
        conversationsAppendLoading = false;
        conversationAppendController = null;
      }
      else if (requestController === conversationLoadController) conversationsLoading = false;
    }
  }

  function matchesDashboardConversationFilters(conversation: Conversation): boolean {
    if (!isHomeConversation(conversation) || conversation.status !== 'active') return false;
    return !selectedProjectId || conversation.project_id === selectedProjectId;
  }

  // The agents' direct chats feed the agents strip (what waits for an answer, what is unread). They are
  // not part of the paged conversation list.
  async function loadDirectChats(): Promise<void> {
    const generation = ++directChatsGeneration;
    try {
      const read = await api.conversations.backgroundWork({ includeAgentDirect: true });
      if (generation !== directChatsGeneration) return;
      directChats = (read.agent_direct_chats ?? []).map(readDirectChat);
      // A chat that is open stays read when a reply arrives.
      void readTracker.observe(directChats.map((chat) => chat.conversation));
    } catch {
      // The strip keeps its last badges; the next refresh retries.
    }
  }

  async function selectAgent(agent: Agent): Promise<void> {
    if (effectiveWorkspaceDevice() === 'phone') {
      await openAgentChatPage(agent);
      return;
    }
    if (useWorkspaceWindows()) {
      const result = await workspaceManager.requestOpen({
        kind: 'agent',
        entityId: agent.agent_id,
        title: agent.display_name ?? agent.name,
        status: 'direct chat',
        agentId: agent.agent_id,
        canonicalHref: `/chat/new?agent=${encodeURIComponent(agent.agent_id)}`,
      });
      reportWorkspaceOpen(result);
      return;
    }
    selectedAgent = agent;
  }

  function changeProject(event: Event): void {
    setProjectFilter((event.currentTarget as HTMLSelectElement).value);
  }

  function toggleProjectFilter(projectId: string): void {
    setProjectFilter(selectedProjectId === projectId ? '' : projectId);
  }

  function setProjectFilter(projectId: string): void {
    invalidateRecentTaskAppend();
    selectedProjectId = projectId;
    void Promise.allSettled([loadBoard(), loadConversations({ reset: true })]);
  }

  async function toggleConversationStar(conversation: Conversation): Promise<void> {
    if (auth.getSnapshot().user?.role === 'viewer' || conversation.is_readonly_for_caller) return;
    try {
      await api.conversations.update(conversation.conversation_id, { starred: !conversation.starred_at });
      await loadConversations({ reset: true });
    } catch (error) {
      addToast(error instanceof Error ? error.message : 'Could not update bookmark', 'error');
    }
  }

  function cacheConversationMetadata(
    conversation: Conversation,
    responseGeneration = ++workspaceConversationGeneration,
  ): Conversation {
    const appliedGeneration = appliedWorkspaceConversationGenerations.get(
      conversation.conversation_id,
    ) ?? 0;
    const appliedConversation = workspaceConversationMetadata[conversation.conversation_id];
    if (responseGeneration < appliedGeneration && appliedConversation) {
      return appliedConversation;
    }
    const pendingPatch = pendingWorkspaceConversationPatches.get(conversation.conversation_id);
    const canonical = withKnownRead(pendingPatch && pendingPatch.generation > responseGeneration
      ? { ...conversation, ...pendingPatch.patch }
      : conversation);
    if (pendingPatch && pendingPatch.generation <= responseGeneration) {
      pendingWorkspaceConversationPatches.delete(conversation.conversation_id);
    }
    appliedWorkspaceConversationGenerations.set(
      conversation.conversation_id,
      Math.max(appliedGeneration, responseGeneration),
    );
    workspaceConversationMetadata = {
      ...workspaceConversationMetadata,
      [canonical.conversation_id]: canonical,
    };
    if (pendingConversationInitialLoads.delete(canonical.conversation_id)) {
      void readTracker.initialLoaded(canonical);
    }
    for (const window of workspaceManager.snapshot()) {
      const conversationId = window.kind === 'conversation'
        ? window.entityId
        : window.resolvedConversationId;
      if (conversationId !== canonical.conversation_id) continue;
      const title = canonical.title ?? 'Conversation';
      const status = canonical.status ?? null;
      if (
        window.title !== title
        || window.status !== status
        || window.agentId !== (canonical.agent_id ?? null)
      ) {
        workspaceManager.updateMetadata(window.key, {
          title,
          status,
          agentId: canonical.agent_id ?? null,
        });
      }
    }
    return canonical;
  }

  function patchConversationMetadata(
    patch: DashboardRealtimeBatch['conversationPatches'][number],
  ): void {
    const generation = ++workspaceConversationGeneration;
    waitingConversations = waitingConversations.map((item) => item.conversation_id === patch.conversation_id
      ? { ...item, ...patch }
      : item);
    // The agents strip reads the direct chats: a reply, a read or a running turn shows on its avatar at once.
    directChats = directChats.map((chat) => chat.conversation.conversation_id === patch.conversation_id
      ? { ...chat, conversation: { ...chat.conversation, ...patch } }
      : chat);
    const current = workspaceConversationMetadata[patch.conversation_id];
    const relevant = Boolean(
      current
      || conversations?.some((item) => item.conversation_id === patch.conversation_id)
      || workspaceManager.snapshot().some((window) => (
        (window.kind === 'conversation' && window.entityId === patch.conversation_id)
        || window.resolvedConversationId === patch.conversation_id
      ))
    );
    if (relevant) {
      const previous = pendingWorkspaceConversationPatches.get(patch.conversation_id);
      pendingWorkspaceConversationPatches.set(patch.conversation_id, {
        generation,
        patch: { ...previous?.patch, ...patch },
      });
      appliedWorkspaceConversationGenerations.set(patch.conversation_id, generation);
    }
    if (conversations) {
      conversations = conversations.map((conversation) => (
        conversation.conversation_id === patch.conversation_id
          ? { ...conversation, ...patch }
          : conversation
      ));
    }
    if (current) {
      workspaceConversationMetadata = {
        ...workspaceConversationMetadata,
        [patch.conversation_id]: { ...current, ...patch },
      };
    }
    const title = typeof patch.title === 'string' ? patch.title : null;
    const status = typeof patch.status === 'string' ? patch.status : undefined;
    if (title === null && status === undefined) return;
    for (const window of workspaceManager.snapshot()) {
      const conversationId = window.kind === 'conversation'
        ? window.entityId
        : window.resolvedConversationId;
      if (conversationId !== patch.conversation_id) continue;
      workspaceManager.updateMetadata(window.key, {
        title: title ?? window.title,
        ...(status !== undefined ? { status } : {}),
      });
    }
  }

  async function refreshWorkspaceConversation(conversationId: string): Promise<void> {
    const isOpen = workspaceManager.snapshot().some((window) => (
      (window.kind === 'conversation' && window.entityId === conversationId)
      || window.resolvedConversationId === conversationId
    ));
    if (!isOpen || requestedWorkspaceConversationIds.has(conversationId)) return;
    const metadataGeneration = ++workspaceConversationGeneration;
    requestedWorkspaceConversationIds.add(conversationId);
    try {
      // The same read as the list's reconciliation of a changed chat, so the live change that triggers both
      // sends one request.
      const conversation = cacheConversationMetadata(
        await api.conversations.detail(conversationId, { includeState: false, includeAttentionActions: true }),
        metadataGeneration,
      );
      // An open chat outside the dashboard's lists (agent work, a chat further down) is read from here only.
      void readTracker.observe([conversation]);
    } catch {
      // The canonical lane refresh remains the fallback for transient detail failures.
    } finally {
      requestedWorkspaceConversationIds.delete(conversationId);
    }
  }

  // A failed read keeps the last list and rejects, so a paced caller retries it.
  async function loadProjects(): Promise<void> {
    const generation = ++projectLoadGeneration;
    const items = await api.projects.list({ order_by_activity: true });
    if (generation === projectLoadGeneration) projects = items;
  }
  // A request of its own, so nothing about other instances holds up the projects here.
  $effect(() => {
    if (!$federationAvailable) { sharedProjects = []; return; }
    const refresh = () => void loadSharedProjects().then((items) => { sharedProjects = items; });
    refresh();
    // A share that was accepted, renamed or withdrawn also changes the inbox or the list of shares.
    return onSharesChanged(refresh);
  });

  async function loadApps(): Promise<void> {
    const generation = ++appLoadGeneration;
    try {
      const items = await api.packages.configurations();
      if (generation === appLoadGeneration) apps = items;
    } catch {
      // Preserve the last list on transient failure; later refreshes retry.
    }
  }

  async function refreshAll(): Promise<void> {
    refreshWork();
    await Promise.allSettled([
      loadIssues(),
      loadDiagnostics(),
      loadAgents(),
      loadProjects(),
      loadApps(),
      loadBoard(),
      loadSchedules(),
      loadConversations(),
      loadDirectChats(),
    ]);
  }

  // The project filter follows chat and task changes (new projects, renames, activity order), but running
  // agents send several changes a second: read it at most twice a minute, one read at a time, and once more
  // after the last change.
  const projectsRefresh = new SidebarRefreshController(
    () => loadProjects(),
    new RefreshCooldown(),
    30_000,
  );

  function flushRealtimeLoads(batch: DashboardRealtimeBatch): void {
    const owner = auth.getSnapshot().user?.email;
    if (owner && (batch.loads.has('conversations') || batch.loads.has('tasks'))) void projectsRefresh.request(owner);
    for (const patch of batch.conversationPatches) patchConversationMetadata(patch);
    if (batch.loads.has('conversations')) {
      const changedIds = new Set([
        ...batch.conversationPatches.map((patch) => patch.conversation_id),
        ...batch.modalDetails
          .filter((detail) => detail.kind === 'conversation')
          .map((detail) => detail.id),
      ]);
      void loadConversations({ reconcileIds: changedIds });
      void loadDirectChats();
    }
    if (batch.loads.has('tasks')) {
      const invalidatedTaskIds = new Set(
        batch.modalDetails
          .filter((detail) => detail.kind === 'task')
          .map((detail) => detail.id),
      );
      void loadBoard({ invalidatedTaskIds });
    }
    if (batch.loads.has('schedules')) void loadSchedules();
    if (batch.loads.has('issues')) void loadIssues();
    if (dashboardBatchRefreshesModal(batch, selectedEntity)) modalRefreshToken += 1;
    for (const detail of batch.modalDetails) {
      workspaceManager.invalidate(detail.kind, detail.id);
      if (detail.kind === 'conversation') void refreshWorkspaceConversation(detail.id);
      if (detail.kind === 'task') void refreshKeptTaskOffBoard(detail.id);
    }
  }

  // A kept task the project filter keeps off the board still needs its live status on the phone's switcher.
  // Only the newest lookup per task writes, so an older response never overwrites a newer status.
  const keptTaskLookups = new Map<string, number>();
  let keptTaskLookupSeq = 0;
  async function refreshKeptTaskOffBoard(taskId: string): Promise<void> {
    if (workspaceDevice !== 'phone' || dockTasks.some((task) => task.task_id === taskId)) return;
    if (!workspaceManager.snapshot().some((window) => window.kind === 'task' && window.entityId === taskId)) return;
    const generation = ++keptTaskLookupSeq;
    keptTaskLookups.set(taskId, generation);
    const task = await api.tasks.summary(taskId).catch(() => null);
    // The board owns the status of a task it shows, including one it started showing during the lookup.
    if (keptTaskLookups.get(taskId) !== generation || workspaceDevice !== 'phone'
      || dockTasks.some((item) => item.task_id === taskId)) return;
    const kept = workspaceManager.snapshot().find((window) => window.kind === 'task' && window.entityId === taskId);
    if (task && kept && task.status !== kept.status) workspaceManager.updateMetadata(kept.key, { status: task.status });
  }

  function useWorkspaceWindows(): boolean {
    return workspaceGateEnabled && effectiveWorkspaceDevice() !== 'phone';
  }

  function effectiveWorkspaceDevice(): 'desktop' | 'tablet' | 'phone' {
    if (typeof window !== 'undefined' && window.innerWidth < 768) return 'phone';
    return workspaceDevice;
  }

  function reportWorkspaceOpen(result: WorkspaceOpenResult): void {
    if (result.status !== 'failed') return;
    addToast(
      workspaceOpenFailureMessage(result),
      'error',
      4_000,
      'Could not open workspace window',
    );
  }

  // Without windows (a phone, or windows turned off) what is launched opens as a modal over the dashboard:
  // the entity modal for a chat, task or schedule, the resource modal for a document. Closing returns here.
  /** A phone has no windows: whatever the desktop opens as one opens as its page, in the dashboard's context (its return target, the dock bar). */
  function openPhonePage(href: string): void {
    keepDashboardContext();
    void goto(href);
  }

  function launchModal(input: DashboardLaunchInput): 'declined' | void {
    // A document, an app, a chat, a task or a schedule is a page on a phone, never a modal over the dashboard.
    if (effectiveWorkspaceDevice() === 'phone') {
      openPhonePage(isDocumentKind(input.kind) && input.href ? input.href : phoneItemHref(input.kind, input.id));
      return;
    }
    if (input.kind === 'shared') {
      void goto(input.href);
    } else if (input.kind === 'artifact' || input.kind === 'deliverable') {
      // A document being edited asks before another replaces it, like closing it does.
      if (selectedDocument && !documentModal?.confirmClose()) return 'declined';
      // A chat the document covers is not being read: its replies stay unread until the document closes.
      if (selectedEntity?.kind === 'conversation') readTracker.suspend(selectedEntity.id);
      selectedDocument = { kind: input.kind, id: input.id };
    } else if (input.kind === 'conversation') void openConversation(input.id);
    else if (input.kind === 'task') openTask(input.id);
    else showEntity({ kind: 'schedule', id: input.id });
  }

  // The modal shows one entity. Showing another replaces it, so the chat it showed stops being tracked as
  // open (its replies are unread again) exactly as when the modal is dismissed.
  function showEntity(next: NonNullable<typeof selectedEntity>): void {
    if (effectiveWorkspaceDevice() === 'phone') {
      openPhonePage(phoneItemHref(next.kind, next.id));
      return;
    }
    const previous = selectedEntity;
    if (previous?.kind === 'conversation' && !(next.kind === 'conversation' && next.id === previous.id)) {
      conversationProjectionGate.invalidate();
      pendingConversationInitialLoads.delete(previous.id);
      readTracker.close(previous.id);
    }
    selectedEntity = next;
  }

  function closeDocumentModal(): void {
    selectedDocument = null;
    if (selectedEntity?.kind === 'conversation') readTracker.open(selectedEntity.id);
  }

  async function launchWorkspace(input: DashboardLaunchInput): Promise<'declined' | void> {
    if (!mounted) throw new Error('Dashboard workspace is unavailable.');
    if (!useWorkspaceWindows()) return launchModal(input);
    if (input.kind === 'conversation') conversationProjectionGate.invalidate();
    // An app opens its entry document, a dashboard: on an empty desktop its window starts at the full width
    // such a document asks for instead of growing once it has loaded. The document still reports the width it
    // wants; beside other windows the hint is not used, so a narrower entry never moves them for nothing.
    const appEntry = input.kind === 'deliverable'
      && new URL(input.href, location.origin).searchParams.get(APP_LAUNCH_MARKER.name) === APP_LAUNCH_MARKER.value
      && !workspaceManager.snapshot().some((window) => !window.minimized);
    const result = await workspaceManager.requestOpen({
      kind: input.kind,
      entityId: input.id,
      title: input.title,
      status: isDocumentKind(input.kind) ? null : input.status,
      agentId: input.agent_id,
      canonicalHref: input.href,
      wideContent: appEntry || undefined,
    });
    if (input.kind === 'conversation') {
      if (result.status === 'opened' || result.status === 'focused') readTracker.open(input.id);
    }
    // A document in a window is opened without navigating, so the layout never sees it.
    if (isDocumentKind(input.kind) && (result.status === 'opened' || result.status === 'focused')) {
      recordRecentItem(phoneItemHref(input.kind, input.id));
    }
    reportWorkspaceOpen(result);
  }

  function taskSummary(taskId: string): { title: string; status: string | null; agentId: string | null } {
    for (const column of Object.values(board?.columns ?? {})) {
      const task = column?.items?.find((item) => item.task_id === taskId);
      if (task) return { title: task.title, status: task.status, agentId: task.agent_id };
    }
    return { title: 'Task', status: null, agentId: null };
  }

  function openTask(taskId: string): void {
    if (useWorkspaceWindows()) {
      const summary = taskSummary(taskId);
      const result = workspaceManager.open({
        kind: 'task',
        entityId: taskId,
        title: summary.title,
        status: summary.status,
        agentId: summary.agentId,
        canonicalHref: `/tasks/${taskId}`,
      });
      reportWorkspaceOpen(result);
      return;
    }
    showEntity({ kind: 'task', id: taskId });
  }

  // A phone has no windows: a chat opened from the dashboard is the chat page itself (header, actions,
  // Ongoing work, composer, keyboard), and Back returns to the dashboard.
  function openChatPage(conversationId: string): void {
    openPhonePage(phoneItemHref('conversation', conversationId));
  }

  async function openAgentChatPage(agent: Agent): Promise<void> {
    try {
      const conversation = await api.conversations.resolve({ agent_id: agent.agent_id, scope: 'agent_direct' });
      openChatPage(conversation.conversation_id);
    } catch (caught) {
      addToast(asApiError(caught).message || 'Could not open this agent.', 'error');
    }
  }

  async function openConversation(conversationId: string): Promise<void> {
    conversationProjectionGate.invalidate();
    if (effectiveWorkspaceDevice() === 'phone') {
      openChatPage(conversationId);
      return;
    }
    if (useWorkspaceWindows()) {
      const conversation = conversations?.find((item) => item.conversation_id === conversationId);
      const result = await workspaceManager.requestOpen({
        kind: 'conversation',
        entityId: conversationId,
        title: conversation?.title ?? 'Conversation',
        status: conversation?.status ?? null,
        agentId: conversation?.agent_id ?? null,
        canonicalHref: `/chat/${conversationId}`,
      });
      if (result.status === 'opened' || result.status === 'focused') {
        readTracker.open(conversationId);
      } else {
        reportWorkspaceOpen(result);
      }
      return;
    }
    showEntity({ kind: 'conversation', id: conversationId });
    readTracker.open(conversationId);
  }

  function scheduleWindowStatus(schedule: Schedule): string | null {
    return schedule.consecutive_errors > 0 || schedule.last_run_status === 'failed' ? 'failed' : schedule.last_run_status;
  }

  function openSchedule(schedule: Schedule): void {
    if (useWorkspaceWindows()) {
      const result = workspaceManager.open({
        kind: 'schedule',
        entityId: schedule.schedule_id,
        title: schedule.name,
        status: scheduleWindowStatus(schedule),
        agentId: schedule.agent_id,
        canonicalHref: `/schedules/${schedule.schedule_id}`,
      });
      reportWorkspaceOpen(result);
      return;
    }
    showEntity({ kind: 'schedule', id: schedule.schedule_id });
  }

  function openAttention(action: AttentionActionSummary, origin: HTMLElement): void {
    const fallback = origin.closest<HTMLElement>(
      '[data-testid^="dashboard-task-row-"], [data-testid^="dashboard-conversation-row-"]',
    );
    const sourceHref = action.source.task_id
      ? `/tasks/${action.source.task_id}`
      : `/chat/${action.source.conversation_id}`;
    // A request has no page of its own: on a phone it opens as the page of the task or chat it belongs to, where it is answered.
    if (effectiveWorkspaceDevice() === 'phone') {
      openPhonePage(sourceHref);
      return;
    }
    if (useWorkspaceWindows()) {
      const result = workspaceManager.open({
        kind: 'attention',
        entityId: action.action_id,
        title: action.title,
        status: action.status,
        canonicalHref: sourceHref,
        ephemeral: true,
      });
      if (result.status === 'opened' || result.status === 'focused') attentionOrigins.set(result.key, { origin, fallback });
      else reportWorkspaceOpen(result);
      return;
    }
    selectedAttentionOrigin = origin;
    selectedAttentionFallback = fallback;
    selectedAttentionTitle = action.title;
    selectedAttentionId = action.action_id;
  }

  // The phone has no windows: its dock bar opens a window's chat, task, schedule, request or document the
  // way the phone opens anything from the dashboard. The bar lives in the app layout and draws this model on
  // every page opened from here.
  $effect(() => {
    phoneDock.set({
      manager: workspaceManager, active: true, scope: null, agents, conversations: canonicalWorkspaceConversations, tasks: dockTasks,
      launcher: dockLauncher, openWindow: openWindowOnPhone,
    });
  });
  function openWindowOnPhone(window: WorkspaceWindowState): void {
    // The dashboard's modals exist only while it is on screen; from any other page the item opens as its page.
    if (!mounted && window.kind !== 'agent' && window.canonicalHref) {
      void goto(phoneWindowHref(window, dockLauncher));
      return;
    }
    if (window.kind === 'agent') {
      const agent = agents.find((item) => item.agent_id === window.entityId);
      if (window.resolvedConversationId) void openConversation(window.resolvedConversationId);
      else if (agent) void openAgentChatPage(agent);
    } else if (window.kind === 'attention') {
      openPhonePage(window.canonicalHref);
    } else {
      launchModal({ kind: window.kind, id: window.entityId, title: window.title, project_id: null, href: phoneWindowHref(window, dockLauncher) ?? '' });
    }
  }

  function closeAttentionDialog(): void {
    selectedAttentionId = null;
    selectedAttentionTitle = '';
    const origin = selectedAttentionOrigin;
    const fallback = selectedAttentionFallback;
    selectedAttentionOrigin = null;
    selectedAttentionFallback = null;
    queueMicrotask(() => restoreAttentionFocus({ origin, fallback }));
  }

  function restoreAttentionFocus(
    target: { origin: HTMLElement | null; fallback: HTMLElement | null } | undefined,
  ): void {
    const element = target?.origin?.isConnected ? target.origin : target?.fallback;
    if (element?.isConnected) element.focus({ preventScroll: true });
  }

  // A change this page just made reads the work again at once; the server's frame follows for everyone else.
  async function attentionSettled(action: AttentionActionDetail): Promise<void> {
    refreshWork();
    if (selectedAttentionId === action.action_id) closeAttentionDialog();
    // A request settled from the phone's dialog no longer waits in a window kept from a larger screen.
    const kept = workspaceManager.snapshot().find((window) => window.kind === 'attention' && window.entityId === action.action_id);
    if (kept) void workspaceManager.close(kept.key);
    await Promise.allSettled([
      action.source.task_id
        ? loadBoard({
            invalidatedTaskIds: new Set([action.source.task_id]),
          })
        : Promise.resolve(),
      loadConversations({ reconcileIds: new Set([action.source.conversation_id]) }),
    ]);
  }

  async function attentionUnavailable(): Promise<void> {
    refreshWork();
    await Promise.allSettled([loadBoard(), loadConversations()]);
  }

  async function taskMutationSettled(taskId: string, changed: boolean): Promise<void> {
    if (changed) refreshWork();
    await loadBoard({
      invalidatedTaskIds: changed ? new Set([taskId]) : new Set(),
    });
  }

  function closeEntityModal(): void {
    if (selectedEntity?.kind === 'conversation') {
      conversationProjectionGate.invalidate();
      pendingConversationInitialLoads.delete(selectedEntity.id);
      readTracker.close(selectedEntity.id);
    }
    selectedEntity = null;
  }

  function handleConversationInitialLoaded(conversationId: string): void {
    const conversation = conversations?.find((item) => item.conversation_id === conversationId)
      ?? workspaceConversationMetadata[conversationId];
    if (!conversation) {
      pendingConversationInitialLoads.add(conversationId);
      return;
    }
    void readTracker.initialLoaded(conversation);
  }

  function handleAgentConversationResolved(key: string, conversationId: string): void {
    const window = workspaceManager.snapshot().find((item) => item.key === key);
    if (window && !window.minimized) readTracker.open(conversationId);
    void refreshWorkspaceConversation(conversationId);
  }

  async function ensureCreateTaskDeps(): Promise<void> {
    if (createTaskDeps) return;
    try {
      const [workflows, projects, skills, activeConversations] = await Promise.all([
        api.workflows.listAll().catch(() => []),
        api.projects.list().catch(() => []),
        api.skills.list().catch(() => []),
        api.conversations.list(null, { status: 'active' }).then((page) => page.items).catch(() => [])
      ]);
      createTaskDeps = { workflows, projects, skills, conversations: activeConversations };
    } catch {
      createTaskDeps = { workflows: [], projects: [], skills: [], conversations: [] };
    }
  }

  async function openNewTask(): Promise<void> {
    showCreateTaskModal = true;
    await ensureCreateTaskDeps();
  }

  async function handleCreateTask(form: Parameters<typeof api.tasks.create>[0]): Promise<void> {
    creatingTask = true;
    try {
      await api.tasks.create(form);
      showCreateTaskModal = false;
      addToast('Draft task created.', 'success');
      refreshWork();
      await loadBoard();
    } catch (caught) {
      addToast(asApiError(caught).message || 'Could not create the task.', 'error');
    } finally {
      creatingTask = false;
    }
  }

  /** Opens the quick composer; a given `agentId` is used as chosen, else the router picks. */
  function openNewChat(agentId?: string): void {
    openQuickChat({ agentId, projectId: selectedProjectId || null });
  }

  let firstReadStarted = false;
  $effect(() => {
    // One read per mount: the loaders read state they also write (cursors, scope keys), which must not
    // start every section's read again. Project changes and realtime hints load their own sections.
    const read = untrack(refreshAll);
    if (firstReadStarted) return;
    firstReadStarted = true;
    if (revealed) return;
    // Cold: every section's first read is registered by now (children run before this effect).
    trackInitialLoad(read);
    dashboardSettling.set(true);
    void settleInitialLoads().then(() => {
      revealed = true;
      dashboardSettling.set(false);
    });
  });

  /** Keeps what is on screen as the next visit's first picture. */
  function captureSnapshot(flush = false): void {
    // Leaving before anything loaded must not replace a good picture with an empty one.
    if (!snapshotOwner || (!conversations && !board && !agents.length)) return;
    const value: HomeSnapshot = {
      issues, diagnostics, agents, board, boardScopeKey, schedules, conversations, waitingConversations,
      waitingScopeKey, conversationsScopeKey, conversationsCursor, conversationsHasMore, directChats, projects,
      apps, selectedProjectId, work: get(workView).items,
    };
    // Every field is raw state or a primitive: plain data already, shared as is.
    writeSnapshot(snapshotOwner, 'home', value);
    if (flush) flushSnapshots(snapshotOwner);
  }

  // The picture follows the page (a moment after it settles), so leaving never depends on a last-moment read.
  $effect(() => {
    void [issues, diagnostics, agents, board, schedules, conversations, waitingConversations, directChats, projects, apps, selectedProjectId, $workView.items];
    const timer = setTimeout(() => captureSnapshot(), 400);
    return () => clearTimeout(timer);
  });

  // Apps open as Rich documents: their viewer loads while the dashboard is idle, not on the click.
  onMount(() => {
    const supportsIdle = typeof window.requestIdleCallback === 'function';
    const idle = supportsIdle ? window.requestIdleCallback(preloadRichViewer, { timeout: 4000 }) : window.setTimeout(preloadRichViewer, 2000);
    return () => { if (supportsIdle) window.cancelIdleCallback(idle); else clearTimeout(idle); };
  });

  // Work cards on the dashboard open their task or chat here instead of navigating away.
  onMount(() => setWorkItemOpener((target) => {
    if (target.kind === 'task') openTask(target.id);
    else void openConversation(target.id);
    return true;
  }));

  onMount(() => {
    workspaceOwner = auth.getSnapshot().user?.email ?? null;
    mounted = true;
    void loadUserPreferences(auth.getSnapshot().user?.email);
    const syncDevice = () => {
      const previousDevice = workspaceDevice;
      const nextDevice = workspaceDeviceClass(
        window.innerWidth,
        window.matchMedia?.('(any-pointer: coarse)').matches ?? false,
      );
      workspaceDevice = nextDevice;
      workspaceManager.setDevice(workspaceDevice);
      if (previousDevice !== nextDevice && (previousDevice === 'phone' || nextDevice === 'phone')) {
        for (const workspaceWindow of workspaceManager.snapshot()) {
          const conversationId = workspaceWindow.kind === 'conversation'
            ? workspaceWindow.entityId
            : workspaceWindow.resolvedConversationId;
          if (!conversationId) continue;
          if (nextDevice === 'phone') {
            readTracker.close(conversationId);
            pendingConversationInitialLoads.delete(conversationId);
          } else if (!workspaceWindow.minimized) readTracker.open(conversationId);
        }
      }
    };
    syncDevice();
    window.addEventListener('resize', syncDevice, { passive: true });
    const unsubscribe = subscribeDashboardRealtime(wsClient, flushRealtimeLoads);
    const flushNow = () => captureSnapshot(true);
    const hidden = () => { if (document.visibilityState === 'hidden') flushNow(); };
    document.addEventListener('visibilitychange', hidden);
    window.addEventListener('pagehide', flushNow);
    return () => {
      flushNow();
      // The bar keeps this dock's tiles on the pages that follow and runs the workspace itself from here on.
      phoneDock.update((model) => model && { ...model, active: false });
      document.removeEventListener('visibilitychange', hidden);
      window.removeEventListener('pagehide', flushNow);
      dashboardSettling.set(false);
      mounted = false;
      projectLoadGeneration += 1;
      boardLoadController?.abort();
      recentTaskAppendGate.invalidate();
      conversationLoadController?.abort();
      conversationAppendController?.abort();
      attentionActionTombstones.clear();
      projectsRefresh.dispose();
      unsubscribe();
      window.removeEventListener('resize', syncDevice);
    };
  });

  const signedInEmail = $derived($auth.user?.email ?? null);
  $effect(() => {
    if (!mounted) return;
    const owner = signedInEmail;
    if (!owner || owner !== workspaceOwner) return;
    return registerDashboardLauncher({
      projectId: selectedProjectId || null,
      open: async (input) => {
        if (auth.getSnapshot().user?.email !== owner) throw new Error('Dashboard owner changed.');
        return launchWorkspace(input);
      },
    });
  });

  $effect(() => {
    if (workspaceGateCaptured || !$userPreferencesReady) return;
    workspaceGateEnabled = $userPreferences.display.dashboard_workspace_windows;
    workspaceGateCaptured = true;
  });

  $effect(() => {
    if (!$userPreferencesReady || !workspaceGateEnabled) return;
    if (!workspaceGateEnabled || workspacePersistenceStarted || typeof window === 'undefined') return;
    workspacePersistenceStarted = true;
    return startWorkspaceSession(workspaceManager, auth.getSnapshot().user?.email ?? null);
  });

  // A phone mounts no window, so nothing refreshes the status of a task or schedule window kept from a larger
  // screen; the phone's dock bar reads it, so it follows the dashboard's live task board and schedules.
  $effect(() => {
    if (workspaceDevice !== 'phone') return;
    const taskStatus = new Map(dockTasks.map((task) => [task.task_id, task.status]));
    const scheduleStatus = new Map((schedules ?? []).map((schedule) => [schedule.schedule_id, scheduleWindowStatus(schedule)]));
    for (const window of untrack(() => workspaceManager.snapshot())) {
      const live = window.kind === 'task' ? taskStatus.get(window.entityId)
        : window.kind === 'schedule' ? scheduleStatus.get(window.entityId) : undefined;
      if (live !== undefined && live !== window.status) workspaceManager.updateMetadata(window.key, { status: live });
    }
  });

  $effect(() => {
    for (const workspaceWindow of $workspaceManager) {
      const conversationId = workspaceWindow.kind === 'conversation'
        ? workspaceWindow.entityId
        : workspaceWindow.resolvedConversationId;
      if (conversationId && !workspaceConversationMetadata[conversationId]) {
        void refreshWorkspaceConversation(conversationId);
      }
    }
  });
</script>

<svelte:head>
  <title>Cognis</title>
</svelte:head>

<!--
  Home. One column on a phone in the order of the `order-*` classes: heading, launcher, Needs you (nothing
  when empty), agents and Apps, work summary, recent conversations, usage, recent documents (updated / opened), starred.
  Two columns from lg up, where the column wrappers dissolve into the grid on a phone.
-->
<div
  class="mx-auto grid w-full min-w-0 max-w-[100rem] grid-cols-1 content-start gap-x-6 gap-y-4 px-3 pt-4 pb-[calc(1rem+var(--workspace-dock-clearance,0px))] sm:px-5 lg:grid-cols-2 lg:gap-y-5 lg:px-6"
  data-testid="control-center"
>
  <HomeHeading {apps} class="order-1 lg:col-start-1 lg:row-start-1 lg:self-end" />

  <!-- Search is the command palette (⌘K); the project filter narrows the lists below. -->
  <div class="order-2 flex min-w-0 items-center gap-2 lg:col-start-2 lg:row-start-1 lg:self-end" data-testid="dashboard-launcher-row">
    <PaletteLauncher class="flex-1" />
    {#if projects.length}
      <select class="h-9 max-w-40 shrink-0 rounded-xl border border-control-border bg-canvas px-3 text-xs text-foreground" aria-label="Filter dashboard by project" value={selectedProjectId} onchange={changeProject}>
        <option value="">All projects</option>
        {#each projects as project (project.project_id)}
          <option value={project.project_id}>{project.name}</option>
        {/each}
      </select>
    {/if}
  </div>

  <!-- With the dock (desktop, tablet) agents and apps live in it; the phone keeps the strips. -->
  {#if !dockShown}
    <AgentsDock entries={agentEntries} openConversationIds={openWorkspaceConversationIds} onSelectAgent={(agent) => void selectAgent(agent)} class={`order-4 lg:order-none lg:col-start-1 lg:row-start-2 ${revealed ? '' : 'invisible'}`} />

    <AppsDock {apps} class={`order-5 lg:order-none lg:col-start-2 lg:row-start-2 ${revealed ? '' : 'invisible'}`} />
  {/if}

  <div class={`contents min-w-0 lg:col-start-1 lg:flex lg:flex-col lg:gap-5 ${revealed ? '' : 'invisible'} ${dockShown ? 'lg:row-start-2' : 'lg:row-start-3'}`}>
    <NeedsYouSection
      class="order-3 lg:order-none"
      issues={displayedIssues}
      work={waitingItems}
      tasks={dockTasks}
      conversations={waitingConversations}
      {agents}
      error={shown(issuesError)}
      onRetry={() => void refreshAll()}
      onDismiss={loadIssues}
      onOpenAttention={openAttention}
    />
    <WorkInFlightSection
      class="order-6 lg:order-none"
      work={$workView.items}
      {board}
      {schedules}
      loading={!$workView.loaded || waiting($workView.error)}
      error={shown($workView.error)}
      onNewTask={() => void openNewTask()}
      onRetry={refreshWork}
    />
    <StarredSection class="order-10 lg:order-none" projectId={selectedProjectId} {apps} />
  </div>

  <div class={`contents min-w-0 lg:col-start-2 lg:flex lg:flex-col lg:gap-5 ${revealed ? '' : 'invisible'} ${dockShown ? 'lg:row-start-2' : 'lg:row-start-3'}`}>
    <RecentConversationsSection
      class="order-7 lg:order-none"
      {conversations}
      {waitingConversations}
      waitingError={shown(waitingLoadError)}
      waitingScope={waitingScopeKey ?? ''}
      {agents}
      loading={conversationsLoading || waiting(conversationsError)}
      error={shown(conversationsError)}
      openConversationId={selectedEntity?.kind === 'conversation' ? selectedEntity.id : null}
      openConversationIds={openWorkspaceConversationIds}
      hasMore={conversationsHasMore}
      loadingMore={conversationsAppendLoading}
      loadMoreError={shown(conversationsAppendError)}
      loadMoreStalled={Boolean(conversationsAppendError)}
      onOpenConversation={openConversation}
      onNewChat={() => openNewChat()}
      onLoadMore={() => void loadConversations({ append: true })}
      onRetry={() => void loadConversations()}
    />
    <UsageCard class="order-8 lg:order-none" onMonitorChange={() => void loadIssues()} />
    <RecentDocumentsSection class="order-9 lg:order-none" projectId={selectedProjectId} {apps} />
  </div>
</div>

{#if selectedEntity && surfaces}
  <surfaces.DashboardEntityModal
    kind={selectedEntity.kind}
    taskId={selectedEntity.kind === 'task' ? selectedEntity.id : null}
    conversationId={selectedEntity.kind === 'conversation' ? selectedEntity.id : null}
    scheduleId={selectedEntity.kind === 'schedule' ? selectedEntity.id : null}
    {agents}
    {modalRefreshToken}
    onClose={closeEntityModal}
    onConversationInitialLoaded={handleConversationInitialLoaded}
    onTaskMutationSettled={taskMutationSettled}
  />
{/if}

{#if workspaceGateEnabled && surfaces}
  <surfaces.WorkspaceLayer
    manager={workspaceManager}
    {agents}
    conversations={canonicalWorkspaceConversations}
    onConversationInitialLoaded={handleConversationInitialLoaded}
    onAgentConversationResolved={handleAgentConversationResolved}
    onAttentionSettled={attentionSettled}
    onAttentionUnavailable={attentionUnavailable}
    onTaskMutationSettled={taskMutationSettled}
    deviceClass={effectiveWorkspaceDevice()}
    dockLauncher={dockShown ? dockLauncher : null}
    {dockTasks}
  />
{/if}

{#if selectedDocument && surfaces}
  {#key `${selectedDocument.kind}:${selectedDocument.id}`}
    <surfaces.ResourceModal bind:this={documentModal} kind={selectedDocument.kind} ref={selectedDocument.id} onClose={closeDocumentModal} />
  {/key}
{/if}

{#if selectedAttentionId}
  <AttentionActionDialog
    actionId={selectedAttentionId}
    title={selectedAttentionTitle}
    onClose={closeAttentionDialog}
    onSettled={attentionSettled}
    onUnavailable={attentionUnavailable}
  />
{/if}

{#if selectedAgent && surfaces}
  <surfaces.AgentQuickChatModal agent={selectedAgent} onClose={() => { selectedAgent = null; }} />
{/if}

{#if showCreateTaskModal && createTaskDeps}
  <CreateTaskModal
    {agents}
    workflows={createTaskDeps.workflows}
    projects={createTaskDeps.projects}
    skills={createTaskDeps.skills}
    conversations={createTaskDeps.conversations}
    creating={creatingTask}
    onclose={() => { showCreateTaskModal = false; }}
    oncreate={handleCreateTask}
  />
{/if}
