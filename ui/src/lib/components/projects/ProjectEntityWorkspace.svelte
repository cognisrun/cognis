<script lang="ts">
  import { onMount } from 'svelte';
  import { beforeNavigate } from '$app/navigation';
  import { get } from 'svelte/store';
  import DashboardEntityModal from '$lib/components/dashboard/DashboardEntityModal.svelte';
  import WorkspaceLayer from '$lib/components/dashboard/WorkspaceLayer.svelte';
  import { WorkspaceManager, serializeWorkspaceWindows, workspaceDeviceClass } from '$lib/dashboard/workspace';
  import { loadUserPreferences, moveDockPin, setDockPinned, userPreferences } from '$lib/stores/userPreferences';
  import { addToast } from '$lib/stores/toasts';
  import { workspaceOpenFailureMessage } from '$lib/dashboard/workspace-open-result';
  import type { Agent, Conversation } from '$lib/types/api';
  import type { ProjectDockInput } from '$lib/dashboard/dock-entries';
  import { wsClient } from '$lib/ws/client';
  import { dashboardConversationPatch, dashboardRealtimeLoads } from '$lib/dashboard/realtime';
  import { DashboardConversationReadTracker } from '$lib/dashboard/conversation-read';
  import { api, asApiError } from '$lib/api/client';
  import { blockingOverlayActive } from '$lib/stores/overlays';
  import { auth } from '$lib/stores/auth';
  import { openHrefInWorkspace, registerDashboardLauncher, type DashboardLaunchInput } from '$lib/dashboard/launcher';
  import { DOCK_CAPS, dockChatPinIds, type DockLauncher } from '$lib/dashboard/dock';
  import { dockAgentEntry, dockAppEntries, dockChangeSaved, dockChatEntries } from '$lib/dashboard/dock-entries';
  import { dockChatSummaries, followDockChats, loadDockChats } from '$lib/dashboard/dock-chats';
  import { recentItems } from '$lib/dashboard/recent-items';
  import { appLaunchHref } from '$lib/packages';
  import { backgroundWork } from '$lib/stores/backgroundWork';
  import ResourceModal from '$lib/components/library/ResourceModal.svelte';
  import { libraryHref } from '$lib/library';

  let { projectId, userEmail, kind, entityId, agents, onClose, onRefresh, onContinueConversation, onNavigate, canMutateSchedule = true, dock = null, docked = $bindable(false) } = $props<{
    projectId: string;
    canMutateSchedule?: boolean;
    userEmail: string;
    kind: DashboardLaunchInput['kind'] | null;
    entityId: string | null;
    agents: Agent[];
    onClose: () => void;
    onRefresh: () => Promise<void>;
    onContinueConversation?: (conversation: Conversation) => void;
    onNavigate: (kind: DashboardLaunchInput['kind'], id: string) => void | Promise<void>;
    dock?: ProjectDockInput | null;
    /** Whether the dock shows, so the page can leave out what the dock already offers. */
    docked?: boolean;
  }>();
  let ready = $state(false);
  let windowsEnabled = $state(false);
  let device = $state<'desktop' | 'tablet' | 'phone'>('phone');
  let urlWindowKey: string | null = null;
  let reconcilingHistory = false;
  let documentVisible = $state(true);
  let loadedChats = $state(new Set<string>());
  let observedChats = new Set<string>();
  let summaries = $state<Record<string, Conversation>>({});
  let alive = true;
  let requestVersion = 0;
  const requests = new Map<string, number>();
  async function refreshConversation(id: string): Promise<void> {
    const request = ++requestVersion;
    requests.set(id, request);
    try {
      const detail = await api.conversations.detail(id, { includeState: false });
      if (alive && requests.get(id) === request) summaries = { ...summaries, [id]: detail };
    } catch { /* Existing window renders its own load error. */ }
  }
  const readTracker = new DashboardConversationReadTracker({
    markRead: (id) => api.conversations.markRead(id),
    optimisticRead: (id, through) => {
      summaries = { ...summaries, [id]: { ...summaries[id], has_unread: false, ...(through ? { last_read_at: through } : {}) } };
    },
    reconcile: async () => { await onRefresh(); },
    isRetryable: (error) => {
      const status = asApiError(error).status ?? 0;
      return status === 0 || status === 408 || status === 429 || status >= 500;
    },
  });
  const manager = new WorkspaceManager('desktop', { x: 0, y: 0, width: 1440, height: 900 }, (closed) => {
    if (reconcilingHistory) return;
    if (closed.entityId === entityId && closed.kind === kind) onClose();
    else void onRefresh();
  });
  const useWindows = $derived(windowsEnabled && device !== 'phone');
  $effect(() => { docked = ready && useWindows && dock !== null; });
  const openConversationIds = $derived($manager.filter((item) => !item.minimized).flatMap((item) => item.kind === 'conversation'
    ? [item.entityId] : item.resolvedConversationId ? [item.resolvedConversationId] : []));
  const reportDockError = (caught: unknown) => addToast(asApiError(caught).message || 'Could not update the Dock.', 'error');
  // The project's dock: its agents, counting only this project's chats and work, and its apps.
  const dockLauncher = $derived.by((): DockLauncher | null => {
    if (!dock) return null;
    const now = Date.now();
    // Work items carry no project: the project's chats are its newest chats, those waiting, and its open windows.
    const chats = new Set([...dock.conversations, ...dock.waiting].map((conversation: Conversation) => conversation.conversation_id));
    for (const window of $manager) {
      const id = window.kind === 'conversation' ? window.entityId : window.resolvedConversationId;
      if (id) chats.add(id);
    }
    // Only this project's kept chats show here.
    const kept = dockChatEntries({
      pins: $userPreferences.display.dock_pins, summaries: $dockChatSummaries, agents: dock.agents,
      work: $backgroundWork.items, openConversationIds, projectId,
    });
    for (const entry of kept) chats.add(entry.conversation.conversation_id);
    const work = $backgroundWork.items.filter((item) => item.controller_conversation_id && chats.has(item.controller_conversation_id));
    return {
      agents: dock.agents.map((agent: Agent) => dockAgentEntry({
        agent,
        directActivity: 0,
        chats: dock.waiting.filter((conversation: Conversation) => conversation.agent_id === agent.agent_id),
        topics: dock.conversations.filter((conversation: Conversation) => conversation.agent_id === agent.agent_id),
        work,
        openConversationIds,
      }, now)),
      apps: dockAppEntries(dock.apps, $recentItems, now),
      projects: [],
      chats: kept,
      pins: $userPreferences.display.dock_pins,
      caps: device === 'tablet' ? DOCK_CAPS.tablet : DOCK_CAPS.desktop,
      openAgent: dock.openAgent,
      newTopicChat: dock.newTopicChat,
      showRunningWork: (entry) => { if (entry.runningWorkConversationId) void onNavigate('conversation', entry.runningWorkConversationId); },
      openApp: (app) => void openHrefInWorkspace(appLaunchHref({ id: app.id, entry: app.entry })),
      openProject: () => undefined,
      openChat: (conversation) => void onNavigate('conversation', conversation.conversation_id),
      setPinned: (key, pinned) => dockChangeSaved(setDockPinned(key, pinned), reportDockError),
      movePin: (key, position) => dockChangeSaved(moveDockPin(key, position), reportDockError),
      newChat: dock.newChat,
    };
  });
  $effect(() => { if (dock) loadDockChats($auth.user?.email ?? null, dockChatPinIds($userPreferences.display.dock_pins)); });
  onMount(followDockChats);
  const signedInEmail = $derived($auth.user?.email ?? null);
  $effect(() => {
    if (!signedInEmail || signedInEmail !== userEmail) return;
    const owner = userEmail;
    const scope = projectId;
    return registerDashboardLauncher({
      projectId: scope,
      async open(input) {
        if (!alive || auth.getSnapshot().user?.email !== owner ||
          projectId !== scope || input.project_id !== scope) {
          throw new Error('Project workspace is no longer active.');
        }
        await onNavigate(input.kind, input.id);
      },
    });
  });
  $effect(() => {
    const visible = useWindows && documentVisible && !$blockingOverlayActive
      ? $manager.filter((item) => !item.minimized).flatMap((item) => item.kind === 'conversation'
        ? [item.entityId] : item.resolvedConversationId ? [item.resolvedConversationId] : [])
      : [];
    const next = new Set(visible.filter((id) => loadedChats.has(id)));
    for (const id of observedChats) if (!next.has(id)) readTracker.close(id);
    for (const id of next) {
      if (!observedChats.has(id)) readTracker.open(id);
      const conversation = summaries[id];
      if (conversation) {
        void readTracker.initialLoaded(conversation);
        void readTracker.observe([conversation]);
      }
    }
    observedChats = next;
  });
  beforeNavigate(({ type }) => {
    if (type !== 'popstate' || !urlWindowKey) return;
    reconcilingHistory = true;
    manager.close(urlWindowKey);
    urlWindowKey = null;
    reconcilingHistory = false;
  });

  onMount(() => {
    alive = true;
    let unsubscribe = () => {};
    const stopEvents = wsClient.subscribe((event) => {
      const patch = dashboardConversationPatch(event);
      if (patch && summaries[patch.conversation_id]) summaries = {
        ...summaries, [patch.conversation_id]: { ...summaries[patch.conversation_id], ...patch },
      };
      if (dashboardRealtimeLoads(event.type, 'reason' in event ? event.reason : undefined).includes('conversations')) {
        // A targeted change refreshes only that open chat; others are not affected.
        const target = 'conversation_id' in event && typeof event.conversation_id === 'string' ? event.conversation_id : null;
        if (target) { if (loadedChats.has(target)) void refreshConversation(target); }
        else for (const id of loadedChats) void refreshConversation(id);
      }
    });
    const refresh = () => { for (const id of loadedChats) void refreshConversation(id); };
    window.addEventListener('focus', refresh);
    const measure = () => { device = workspaceDeviceClass(window.innerWidth, window.matchMedia('(pointer: coarse)').matches); };
    const visibility = () => { documentVisible = document.visibilityState === 'visible'; };
    visibility();
    document.addEventListener('visibilitychange', visibility);
    measure();
    window.addEventListener('resize', measure);
    void loadUserPreferences(userEmail).then(() => {
      if (!alive) return;
      windowsEnabled = get(userPreferences).display.dashboard_workspace_windows;
      const key = `cognis-project-workspace:${encodeURIComponent(userEmail)}:${encodeURIComponent(projectId)}`;
      if (windowsEnabled) {
        try { manager.hydrate(localStorage.getItem(key)); } catch { /* Storage may be disabled. */ }
        unsubscribe = manager.subscribe((windows) => {
          try { localStorage.setItem(key, serializeWorkspaceWindows(windows)); } catch { /* Optional layout persistence. */ }
        });
      }
      ready = true;
    }).catch(() => { if (alive) ready = true; });
    return () => {
      alive = false; unsubscribe(); stopEvents(); readTracker.close();
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', visibility);
      window.removeEventListener('resize', measure);
    };
  });

  export function activate(nextKind: DashboardLaunchInput['kind'], nextId: string): void {
    if (!ready || !useWindows) return;
    const result = manager.open({
      kind: nextKind, entityId: nextId,
      title: nextKind === 'conversation' ? 'Conversation' : nextKind === 'task' ? 'Task' : nextKind === 'schedule' ? 'Schedule' : 'Resource',
      canonicalHref: nextKind === 'artifact' || nextKind === 'deliverable'
        ? libraryHref({ kind: nextKind, id: nextId })
        : `/${nextKind === 'conversation' ? 'chat' : nextKind === 'task' ? 'tasks' : 'schedules'}/${encodeURIComponent(nextId)}`
    });
    if (result.status === 'opened' || result.status === 'focused') urlWindowKey = result.key;
    else if (result.status === 'failed' || result.status === 'capped') addToast(workspaceOpenFailureMessage(result), 'info');
  }
  $effect(() => {
    if (!kind || !entityId) return;
    activate(kind, entityId);
  });
</script>

{#if ready && useWindows}
  <WorkspaceLayer {manager} {agents} {canMutateSchedule} conversations={Object.values(summaries)} deviceClass={device} {onContinueConversation} onTaskMutationSettled={onRefresh} onOpenTask={(id) => onNavigate('task', id)}
    {dockLauncher} dockProject={dock?.project ?? null}
    onConversationInitialLoaded={(id) => { loadedChats = new Set([...loadedChats, id]); void refreshConversation(id); }} />
{:else if ready && kind && entityId}
  {#key `${kind}:${entityId}`}
    {#if kind === 'artifact' || kind === 'deliverable'}
      <ResourceModal {kind} ref={entityId} {onClose} />
    {:else}
      <DashboardEntityModal
      {kind} {agents} {onClose} {onContinueConversation}
      {canMutateSchedule}
      onOpenTask={(id) => onNavigate('task', id)}
      conversationId={kind === 'conversation' ? entityId : null}
      taskId={kind === 'task' ? entityId : null}
      scheduleId={kind === 'schedule' ? entityId : null}
      onTaskMutationSettled={onRefresh}
      />
    {/if}
  {/key}
{/if}
