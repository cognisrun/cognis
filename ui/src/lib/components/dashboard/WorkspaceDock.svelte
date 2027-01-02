<script lang="ts">
  import MonitorDown from 'lucide-svelte/icons/monitor-down';
  import Pin from 'lucide-svelte/icons/pin';
  import Plus from 'lucide-svelte/icons/plus';
  import Search from 'lucide-svelte/icons/search';
  import ChevronsUp from 'lucide-svelte/icons/chevrons-up';
  import House from 'lucide-svelte/icons/house';
  import type { ComponentProps, Snippet } from 'svelte';
  import { goto } from '$app/navigation';
  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import AnchoredPanel from '$lib/components/ui/AnchoredPanel.svelte';
  import DockFan from './DockFan.svelte';
  import { matches as matchesQuery } from '$lib/palette/model';
  import Button from '$lib/components/ui/Button.svelte';
  import AppIcon from '$lib/components/packages/AppIcon.svelte';
  import { preloadRichViewer } from '$lib/components/rich/preload';
  import ProjectAvatar from '$lib/components/projects/ProjectAvatar.svelte';
  import { portal } from '$lib/actions/portal';
  import { chatWork } from '$lib/stores/chatWork';
  import type { ActivityAvatarState } from '$lib/conversation-activity';
  import type { Agent, Conversation, PackageConfigurationSummary, TaskBoardItem } from '$lib/types/api';
  import {
    workspaceConversationForWindow,
    workspaceWindowActivityState,
    workspaceWindowTitle,
  } from '$lib/dashboard/workspace-activity';
  import { onDestroy, onMount, tick, untrack } from 'svelte';
  import {
    activeWorkspaceWindowKey,
    type WorkspaceManager,
    type WorkspaceWindowState,
  } from '$lib/dashboard/workspace';
  import {
    workspaceDockInsertion,
    workspaceDockOrderLefts,
    type WorkspaceDockSlot,
  } from '$lib/dashboard/workspace-dock-drag';
  import {
    DockLabelTimer,
    DockOrderGate,
    DOCK_TILE_PITCH,
    agentTint,
    dockAgentKey,
    dockChatKey,
    dockFit,
    dockLeftGroup,
    dockOverflow,
    dockPinPosition,
    dockProjectKey,
    dockStack,
    isAgentMainChat,
    type DockAgentEntry,
    type DockAppEntry,
    type DockChatEntry,
    type DockLabelState,
    type DockLauncher,
    type DockLeftKind,
    type DockProjectChip,
    type DockProjectEntry,
  } from '$lib/dashboard/dock';
  import { hscroll } from '$lib/dashboard/hscroll';
  import HScrollFrame from '$lib/components/ui/HScrollFrame.svelte';
  import { bounceTile, dockTileOf } from '$lib/dashboard/window-motion';
  import { projectLabel } from '$lib/projects/shared';
  import WorkspaceDockItem, { type DockTileShape } from './WorkspaceDockItem.svelte';
  import type { SwitcherTile } from './WindowSwitcher.svelte';

  /**
   * The dashboard dock. Left group: agents, apps and projects (each: pinned, open and current items, which are never stacked,
   * then recently active ones as far as the row's width allows, and what is left out as one stack that opens upward with
   * search and pin buttons), the kinds divided by a separator. Divider. Then the pinned chats and the open windows as one
   * group, with a `+N` stack when the windows alone do not fit. Last: *Show dashboard* and the quick new chat. Without a launcher it shows the windows only.
   * A project dashboard's dock starts with the project chip, which goes back to the main dashboard.
   */
  let {
    windows,
    manager,
    agents = [],
    conversations = [],
    tasks = [],
    launcher = null,
    project = null,
    left = 12,
    variant = 'desktop',
    currentHref = null,
    onTopChange,
    onOpenWindow,
    onCloseWindow,
    onMore,
    drawerOpen = false,
    onDashboard,
    dashboardCurrent = false,
    loading = false,
  } = $props<{
    windows: WorkspaceWindowState[];
    manager: WorkspaceManager;
    agents?: Agent[];
    conversations?: Conversation[];
    /** Task board items, for the progress of task tiles. */
    tasks?: TaskBoardItem[];
    launcher?: DockLauncher | null;
    /** The project whose dashboard this dock belongs to. */
    project?: DockProjectChip | null;
    left?: number;
    /** `rows` and `bar` are the phone's: no windows, so a tile opens its page (`onOpenWindow`), in the drawer's rows or the bar's slots. */
    variant?: 'desktop' | 'rows' | 'bar';
    /** The page on screen, to mark the tile it belongs to. */
    currentHref?: string | null;
    onTopChange?: (top: number | null) => void;
    onOpenWindow?: (window: WorkspaceWindowState) => void;
    /** The bar's Close: the phone leaves the page of the item it closes. */
    onCloseWindow?: (window: WorkspaceWindowState) => void;
    /** The bar's chevrons: open the drawer, or close it while `drawerOpen`. */
    onMore?: () => void;
    drawerOpen?: boolean;
    /** The bar's fixed Dashboard tile on the left edge: the way back to the dashboard of the dock's scope. */
    onDashboard?: () => void;
    dashboardCurrent?: boolean;
    /** The bar has no identity data yet (agents, apps): its slots stay empty rather than show placeholder letters. */
    loading?: boolean;
  }>();

  type WindowTile = {
    shape: DockTileShape;
    title: string;
    kindLabel: string;
    agent: Agent | null;
    /** The app whose entry document this window shows: its icon and name stand for the window. */
    app: PackageConfigurationSummary | null;
    /** A topic chat's generated icon. */
    topicIcon: string | null;
    /** The project a topic chat belongs to, as its second badge. */
    project: { name: string; avatarUrl: string | null; icon: unknown; color: string | null } | null;
    state: ActivityAvatarState;
    progress: { done: number; total: number; step: string | null } | null;
  };
  /** `windowKey`: a stack row's window, whose own menu right-click or Shift+F10 opens in its place. */
  type MenuEntry = { id: string; label: string; disabled?: boolean; checked?: boolean; danger?: boolean; windowKey?: string; run: () => void };

  const KIND_LABELS: Record<WorkspaceWindowState['kind'], string> = {
    conversation: 'Topic chat',
    agent: 'Main chat',
    task: 'Task',
    schedule: 'Schedule',
    attention: 'Needs you',
    artifact: 'Document',
    deliverable: 'Document',
    shared: 'Shared document',
  };

  let publishedTop: number | null | undefined;
  let resizeObserver: ResizeObserver | null = null;
  let wrap = $state<HTMLElement | null>(null);
  let dock = $state<HTMLElement | null>(null);
  let dockStrip = $state<HTMLElement | null>(null);
  let dockScroller = $state<HTMLElement | null>(null);
  let dashboardSnapshotActive = $state(false);
  /** The row the dock may take, measured; the launcher and the windows are fitted to it. */
  let rowWidth = $state<number | null>(null);
  let hovered = $state(false);
  let focusWithin = $state(false);
  let pageHidden = $state(false);
  let rovingKey = $state<string | null>(null);
  let menu = $state<{ key: string; anchor: HTMLElement } | null>(null);
  /** The kind whose stack panel is open, and the panel's search and anchor. */
  let stackOpen = $state<DockLeftKind | null>(null);
  let stackQuery = $state('');
  let stackButton = $state<HTMLElement | null>(null);
  let label = $state<DockLabelState>({ key: null, mode: 'hidden' });
  let labelX = $state(0);
  let labelSlides = $state(false);
  const labels = new DockLabelTimer((next) => placeLabel(next));

  // Window drag in the right group (the switcher's behaviour, unchanged).
  let drag = $state<{
    key: string;
    startX: number;
    startY: number;
    pointerId: number;
    initialOrder: string[];
    slots: WorkspaceDockSlot[];
    gap: number;
    insertionIndex: number;
    grabOffsetX: number;
    grabOffsetY: number;
    ghostWidth: number;
    ghostHeight: number;
    title: string;
  } | null>(null);
  let draggedKey = $state<string | null>(null);
  let provisionalOrder = $state<string[] | null>(null);
  let keyboardMotionKey = $state<string | null>(null);
  let keyboardOffsets = $state<Record<string, number>>({});
  let keyboardFlipActive = $state(false);
  let keyboardMotionTimer: ReturnType<typeof setTimeout> | null = null;
  let suppressActivationKey: string | null = null;
  let announcement = $state('');
  let dragPointerX = $state<number | null>(null);
  let dragPointerY = $state<number | null>(null);
  let autoScrollFrame: number | null = null;
  let dragListenersInstalled = false;
  let dragCaptureTarget: HTMLElement | null = null;
  let suppressActivationTimer: ReturnType<typeof setTimeout> | null = null;
  const DRAG_THRESHOLD = 6;

  const backgroundWork = $derived($chatWork);
  const activeWindowKey = $derived(activeWorkspaceWindowKey(windows));
  const switcherWindows = $derived(
    [...windows].sort((a: WorkspaceWindowState, b: WorkspaceWindowState) => a.switcherOrder - b.switcherOrder),
  );
  const visibleWindowCount = $derived(windows.filter((window: WorkspaceWindowState) => !window.minimized).length);
  // The phone's bar is always there: with nothing open it still says where to find the rest.
  const dockVisible = $derived(variant === 'bar' || launcher !== null || windows.length > 0);

  const agentEntries = $derived(new Map<string, DockAgentEntry>((launcher?.agents ?? []).map((entry: DockAgentEntry) => [entry.key, entry])));
  const appEntries = $derived(new Map<string, DockAppEntry>((launcher?.apps ?? []).map((entry: DockAppEntry) => [entry.key, entry])));
  const projectEntries = $derived(new Map<string, DockProjectEntry>((launcher?.projects ?? []).map((entry: DockProjectEntry) => [entry.key, entry])));
  const chatEntries = $derived(new Map<string, DockChatEntry>((launcher?.chats ?? []).map((entry: DockChatEntry) => [entry.key, entry])));
  const pins = $derived<string[]>(launcher?.pins ?? []);
  /** What the left group always shows, in order: the main assistant, then the person's pins. */
  const kept = $derived<string[]>(launcher?.lead ? [launcher.lead, ...pins.filter((pin) => pin !== launcher?.lead)] : pins);

  /**
   * The left item a window belongs to: an agent's main chat, or an app's entry document. A window shows
   * a revision of the document, so the document reports the app it belongs to, whichever way it was
   * opened; the entry id alone only matches a document that was never revised. A kept chat's window
   * belongs to its dock tile.
   */
  function leftKeyOfWindow(window: WorkspaceWindowState): string | null {
    if (window.kind === 'agent' && agentEntries.has(dockAgentKey(window.entityId))) return dockAgentKey(window.entityId);
    if (window.kind === 'conversation' && chatEntries.has(dockChatKey(window.entityId))) return dockChatKey(window.entityId);
    // A main chat opened by its conversation (not through its agent tile) is still the agent's window.
    const conversationId = window.kind === 'conversation' ? window.entityId : window.kind === 'agent' ? window.resolvedConversationId : null;
    const main = conversationId ? (launcher?.agents ?? []).find((entry: DockAgentEntry) => entry.mainConversationId === conversationId) : undefined;
    if (main) return main.key;
    if (window.kind === 'artifact' || window.kind === 'deliverable') {
      const app = (launcher?.apps ?? []).find((entry: DockAppEntry) => (
        entry.app.id === window.appConfigurationId || entry.app.entry?.id === window.entityId
      ));
      if (app) return app.key;
    }
    return null;
  }
  const windowOfLeftKey = $derived(new Map<string, WorkspaceWindowState>(
    switcherWindows.flatMap((window: WorkspaceWindowState) => {
      const key = leftKeyOfWindow(window);
      return key ? [[key, window] as const] : [];
    }),
  ));
  /**
   * An agent's main chat is shown by its agent in the left group (round avatar), an app's document by its app
   * tile and a kept chat by its pinned tile, never as a window tile as well. A tile stands for one window: a
   * second one of the same item keeps its own.
   */
  const rightWindows = $derived(switcherWindows.filter((window: WorkspaceWindowState) => {
    const key = leftKeyOfWindow(window);
    return key === null || windowOfLeftKey.get(key) !== window;
  }));

  const here = (href: string | null | undefined): boolean => Boolean(href && currentHref && (currentHref === href || currentHref.startsWith(`${href}/`)));
  /**
   * The phone's open items, whatever their kind (an agent's main chat shows as its avatar), most recently
   * raised first. The window's z-order is the activity: every kind has it and it is shared across devices.
   */
  const recent = $derived<WorkspaceWindowState[]>([...windows].sort((a: WorkspaceWindowState, b: WorkspaceWindowState) => b.zOrder - a.zOrder));
  // The bar scrolls and has the desktop dock's two groups, none of them capped: the agents whose main chat is open (round avatars,
  // by recency), then the windows, the pinned chats first and the other open items by recency. A pinned chat that is open is its pinned tile.
  let barSlots = $state<HTMLElement | null>(null);
  /** The main assistant leads the bar whether or not its chat is open, so its open window is that one tile. */
  const barLead = $derived(launcher?.lead ? agentEntries.get(launcher.lead) ?? null : null);
  const barOpen = $derived(recent.filter((window: WorkspaceWindowState) => {
    const key = leftKeyOfWindow(window);
    if (key !== null && key === barLead?.key) return false;
    return !(key !== null && chatEntries.has(key) && shownChats.some((entry: DockChatEntry) => entry.key === key));
  }));
  const barAgents = $derived(barOpen.filter(isMainChatWindow));
  const barWindows = $derived(barOpen.filter((window: WorkspaceWindowState) => !isMainChatWindow(window)));
  // The page on screen is scrolled into view, wherever it sits in the row.
  $effect(() => {
    void currentHref;
    void barOpen.length;
    void shownChats.length;
    const node = barSlots;
    if (variant !== 'bar' || !node) return;
    void tick().then(() => {
      const current = node.querySelector<HTMLElement>('[data-current="true"]');
      if (!current) return;
      const offset = current.getBoundingClientRect().left - node.getBoundingClientRect().left + node.scrollLeft;
      node.scrollLeft = Math.max(0, offset - (node.clientWidth - current.offsetWidth) / 2);
    });
  });

  function agentFor(window: WorkspaceWindowState): Agent | null {
    const conversation = workspaceConversationForWindow(window, conversations);
    const agentId = window.kind === 'agent' ? window.entityId : window.agentId ?? conversation?.agent_id ?? null;
    return agentId ? agents.find((agent: Agent) => agent.agent_id === agentId) ?? null : null;
  }

  function windowState(window: WorkspaceWindowState): ActivityAvatarState {
    return workspaceWindowActivityState(window, workspaceConversationForWindow(window, conversations), backgroundWork);
  }

  /** A chat's project for its badge: from the main dock's projects, or this project dashboard's own chip. */
  function badgeProject(projectId: string): WindowTile['project'] {
    const entry = projectEntries.get(dockProjectKey(projectId))?.project;
    if (entry) return { name: entry.name, avatarUrl: entry.avatar_url, icon: entry.metadata?.icon, color: entry.color ?? null };
    return project?.projectId === projectId ? { name: project.name, avatarUrl: project.avatarUrl, icon: project.icon, color: project.color } : null;
  }

  /**
   * An agent's main chat, whichever way it was opened and whether or not its agent is pinned or listed here: the window
   * itself records it (`mainChat`, from the chat's own read or the shared list of open items).
   */
  function isMainChatWindow(window: WorkspaceWindowState): boolean {
    if (window.kind === 'agent' || window.mainChat) return true;
    const key = leftKeyOfWindow(window);
    const conversation = workspaceConversationForWindow(window, conversations);
    return (key !== null && agentEntries.has(key)) || (conversation !== null && isAgentMainChat(conversation));
  }

  /**
   * `appFace`: show an app's window as its app. The desktop dock has an app tile for that; its window tiles stay pages.
   * Until the app is listed there is no app tile, so the window stands for its app with what it saved itself.
   */
  function windowTile(window: WorkspaceWindowState, appFace = variant !== 'desktop'): WindowTile {
    const conversation = workspaceConversationForWindow(window, conversations);
    const task = window.kind === 'task' ? tasks.find((item: TaskBoardItem) => item.task_id === window.entityId) : undefined;
    const summary = task?.progress_summary;
    const key = leftKeyOfWindow(window);
    // An agent's main chat is its agent, whichever way it was opened; an app's document is the app.
    const main = isMainChatWindow(window);
    const ownApp = key !== null ? appEntries.get(key)?.app ?? null : null;
    const app = appFace ? ownApp : null;
    const unlistedApp = !ownApp && Boolean(window.appConfigurationId);
    return {
      shape: main ? 'agent'
        : app || unlistedApp ? 'app'
          : window.kind === 'conversation' ? 'bubble'
            : window.kind === 'task' ? 'task'
              : window.kind === 'schedule' ? 'schedule'
                : window.kind === 'attention' ? 'attention' : 'page',
      title: app?.title ?? workspaceWindowTitle(window, conversation),
      kindLabel: app || unlistedApp ? 'App' : KIND_LABELS[window.kind],
      app,
      agent: agentFor(window),
      topicIcon: conversation?.icon ?? null,
      project: window.kind === 'conversation' && conversation?.project_id ? badgeProject(conversation.project_id) : null,
      state: windowState(window),
      progress: summary && summary.todo_total > 0
        ? { done: summary.todo_completed, total: summary.todo_total, step: summary.current_step_name }
        : null,
    };
  }

  function tileFace(window: WorkspaceWindowState, tile: WindowTile): ComponentProps<typeof WorkspaceDockItem> {
    return {
      shape: tile.shape,
      name: tile.agent ? agentName(tile.agent) : tile.title,
      app: tile.app,
      avatarUrl: tile.agent?.avatar_url ?? null,
      state: tile.state,
      tint: tile.agent ? agentTint(tile.agent.agent_id) : null,
      topic: tile.shape === 'bubble' ? { title: tile.title, icon: tile.topicIcon } : null,
      owner: tile.agent && (tile.shape === 'bubble' || tile.shape === 'task')
        ? { name: agentName(tile.agent), avatarUrl: tile.agent.avatar_url ?? null } : null,
      project: tile.project,
      progress: tile.progress ? (tile.progress.done / tile.progress.total) * 100 : null,
      documentIcon: window.icon ?? null,
    };
  }

  function tileMeta(window: WorkspaceWindowState, tile: WindowTile): string {
    return [
      tile.kindLabel,
      tile.agent ? agentName(tile.agent) : null,
      window.minimized ? 'minimized' : null,
      tile.state.label !== 'No new activity' ? tile.state.label : null,
    ].filter(Boolean).join(' · ');
  }

  /** How the window switcher shows a window: as its tile here, and an app's window as the app. */
  export function switcherTile(window: WorkspaceWindowState): SwitcherTile {
    const tile = windowTile(window, true);
    return { title: tile.title, meta: tileMeta(window, tile), face: tileFace(window, tile) };
  }

  // Left group: the proposed order, held still by the gate while the person uses the dock.
  // An item that is open (has a window) or current is never stacked, as a pinned one is not.
  const openLeftKeys = $derived(new Set<string>([
    ...windowOfLeftKey.keys(),
    ...(launcher?.agents ?? [])
      .filter((entry: DockAgentEntry) => here(entry.mainConversationId ? `/chat/${entry.mainConversationId}` : null))
      .map((entry: DockAgentEntry) => entry.key),
  ]));
  /** What the row's width leaves each launcher kind, after the items that must show and the windows. */
  const fit = $derived.by(() => {
    const count = (entries: ReadonlyArray<{ key: string }>) => ({
      total: entries.length,
      forced: entries.filter((entry) => kept.includes(entry.key) || openLeftKeys.has(entry.key)).length,
    });
    return dockFit({
      width: rowWidth,
      caps: launcher?.caps ?? { agents: 0, apps: 0, projects: 0 },
      counts: { agents: count(launcher?.agents ?? []), apps: count(launcher?.apps ?? []), projects: count(launcher?.projects ?? []) },
      pinnedChats: (launcher?.chats ?? []).filter((entry: DockChatEntry) => pins.includes(entry.key)).length,
      windows: rightWindows.length,
      chip: project !== null,
      plus: Boolean(launcher?.newChat),
    });
  });
  const overflow = $derived(
    rowWidth === null
      ? { visible: rightWindows, hidden: [] as WorkspaceWindowState[], urgent: null }
      : dockOverflow(rightWindows, fit.windowSlots * DOCK_TILE_PITCH, windowState),
  );
  // Each kind ranks by its own activity, so one map holds all three.
  const leftActivity = $derived(new Map<string, number>([
    ...(launcher?.agents ?? []).map((entry: DockAgentEntry) => [entry.key, entry.lastActivity] as const),
    ...(launcher?.apps ?? []).map((entry: DockAppEntry) => [entry.key, entry.lastActivity] as const),
    ...(launcher?.projects ?? []).map((entry: DockProjectEntry) => [entry.key, entry.lastActivity] as const),
  ]));
  const proposedLeft = $derived.by(() => {
    if (!launcher) return [] as string[];
    const group = dockLeftGroup(launcher.agents, launcher.apps, launcher.projects, launcher.chats, openLeftKeys, kept, leftActivity, fit.caps);
    return [...group.agents, ...group.apps, ...group.projects, ...group.chats].map((item) => item.key);
  });
  const interacting = $derived(hovered || focusWithin || menu !== null || stackOpen !== null);
  const gate = new DockOrderGate();
  let shownLeft = $state<string[]>([]);
  let resortTick = $state(0);
  // Only the person's own pin change here reorders at once; pins from an agent or another page wait for the gate.
  let ownPinChange: string | undefined;
  let placedLead: string | undefined;
  let fittedCaps = '';
  $effect(() => {
    const proposed = proposedLeft;
    // A new room (resize, a window opening) takes effect at once, keeping the order the items are in.
    const capacity = JSON.stringify(fit.caps);
    const refit = fittedCaps !== '' && capacity !== fittedCaps;
    fittedCaps = capacity;
    const busy = interacting;
    void resortTick;
    // A main assistant read or changed after the dock showed moves to the front at once, like a pin.
    const lead = launcher?.lead;
    const pinChange = ownPinChange ?? (lead !== placedLead ? lead : undefined);
    placedLead = lead;
    ownPinChange = undefined;
    const now = Date.now();
    const currentPins = kept;
    const open = openLeftKeys;
    const exists = (key: string) => agentEntries.has(key) || appEntries.has(key) || projectEntries.has(key) || chatEntries.has(key);
    const mustShow = (key: string) => currentPins.includes(key) || open.has(key);
    const next = gate.order(proposed, { now, interacting: busy, exists, mustShow, pins: currentPins, pinChange, refit });
    if (!sameKeys(next, untrack(() => shownLeft))) flipLeft(() => { shownLeft = next; });
    const at = gate.nextAt(proposed);
    if (at === null || busy) return;
    const timer = setTimeout(() => { resortTick += 1; }, Math.max(0, at - now));
    return () => clearTimeout(timer);
  });
  const shownAgents = $derived(shownLeft.flatMap((key) => agentEntries.get(key) ?? []));
  const shownApps = $derived(shownLeft.flatMap((key) => appEntries.get(key) ?? []));
  const shownProjects = $derived(shownLeft.flatMap((key) => projectEntries.get(key) ?? []));
  const shownChats = $derived(shownLeft.flatMap((key) => chatEntries.get(key) ?? []));

  // What each kind leaves out collapses into one stack, which exists only while something is left out.
  const shownLeftKeys = $derived(new Set<string>(shownLeft));
  const hiddenAgents = $derived(dockStack<DockAgentEntry>(launcher?.agents ?? [], shownLeftKeys, leftActivity));
  const hiddenApps = $derived(dockStack<DockAppEntry>(launcher?.apps ?? [], shownLeftKeys, leftActivity));
  const hiddenProjects = $derived(dockStack<DockProjectEntry>(launcher?.projects ?? [], shownLeftKeys, leftActivity));
  // A stack that has nothing left (everything got kept, and nothing was kept from its open list) takes the list with it.
  $effect(() => {
    if (stackOpen && stackSource.length === 0) stackOpen = null;
  });
  // The phone drawer's rows scroll sideways, so they list every item of a kind in place of its stack.
  const stacked = $derived(variant !== 'rows');
  const listedAgents = $derived(stacked ? shownAgents : [...shownAgents, ...hiddenAgents]);
  const listedApps = $derived(stacked ? shownApps : [...shownApps, ...hiddenApps]);
  const listedProjects = $derived(stacked ? shownProjects : [...shownProjects, ...hiddenProjects]);
  const hasAgents = $derived(shownAgents.length > 0 || hiddenAgents.length > 0);
  const hasApps = $derived(shownApps.length > 0 || hiddenApps.length > 0);
  const hasProjects = $derived(shownProjects.length > 0 || hiddenProjects.length > 0);
  const hasLeading = $derived(hasAgents || hasApps || hasProjects);
  /** The scrolling row: agents, apps, projects, pinned chats and open windows. */
  const hasScroll = $derived(hasLeading || shownChats.length > 0 || rightWindows.length > 0);
  // Kept chats are never stacked away.
  const hiddenCount = (kind: DockLeftKind): number => (kind === 'agent' ? hiddenAgents : kind === 'app' ? hiddenApps : kind === 'project' ? hiddenProjects : []).length;

  type StackRow = { key: string; name: string; agent: DockAgentEntry | null; app: DockAppEntry | null; project: DockProjectEntry | null };
  const KIND_NOUN: Record<DockLeftKind, string> = { agent: 'agents', app: 'apps', project: 'projects', chat: 'chats' };
  /** A stack panel lists its search only when there is much to scan. */
  const STACK_SEARCH_FROM = 7;
  /** What was kept from the open list stays in it, now with its Remove button, until the list closes. */
  let stackTouched = $state<string[]>([]);
  const stackSource = $derived.by((): StackRow[] => {
    if (!stackOpen) return [];
    const left = (keys: Set<string>) => (entry: { key: string }) => keys.has(entry.key) || stackTouched.includes(entry.key);
    const of = (entry: DockAgentEntry | DockAppEntry | DockProjectEntry): StackRow => ('agent' in entry
      ? { key: entry.key, name: agentName(entry.agent), agent: entry, app: null, project: null }
      : 'app' in entry
        ? { key: entry.key, name: entry.app.title, agent: null, app: entry, project: null }
        : { key: entry.key, name: projectLabel(entry.project), agent: null, app: null, project: entry });
    const hidden = new Set((stackOpen === 'agent' ? hiddenAgents : stackOpen === 'app' ? hiddenApps : hiddenProjects).map((entry) => entry.key));
    const all = stackOpen === 'agent' ? launcher?.agents : stackOpen === 'app' ? launcher?.apps : launcher?.projects;
    return ((all ?? []) as Array<DockAgentEntry | DockAppEntry | DockProjectEntry>).filter(left(hidden)).map(of);
  });
  const stackRows = $derived.by((): StackRow[] => {
    const query = stackQuery.trim();
    // Cmd+K's matcher: case and diacritics are ignored, and every word must match.
    return stackSource.filter((row) => !query || matchesQuery(row.name, query));
  });

  function sameKeys(a: readonly string[], b: readonly string[]): boolean {
    return a.length === b.length && a.every((key, index) => key === b[index]);
  }

  function agentName(agent: Agent): string {
    return agent.display_name ?? agent.name;
  }

  function prefersReducedMotion(): boolean {
    return typeof window !== 'undefined'
      && (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false);
  }

  /** FLIP moves still running; a page that hides ends them at once. */
  const flips = new Set<Animation>();

  /** Moves the left items to their new places with a 200 ms FLIP; only a transform animates. */
  function flipLeft(update: () => void): void {
    const before = new Map(
      [...(dock?.querySelectorAll<HTMLElement>('[data-dock-left-key]') ?? [])]
        .map((element) => [element.dataset.dockLeftKey, element.getBoundingClientRect().left] as const),
    );
    update();
    if (prefersReducedMotion() || before.size === 0 || document.visibilityState === 'hidden') return;
    void tick().then(() => {
      for (const element of dock?.querySelectorAll<HTMLElement>('[data-dock-left-key]') ?? []) {
        const from = before.get(element.dataset.dockLeftKey);
        const dx = from === undefined ? 0 : from - element.getBoundingClientRect().left;
        if (!dx) continue;
        const flip = element.animate([{ transform: `translateX(${dx}px)` }, { transform: 'translateX(0)' }], { duration: 200, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)' });
        flips.add(flip);
        flip.onfinish = flip.oncancel = () => flips.delete(flip);
      }
    });
  }

  // Labels -----------------------------------------------------------------

  function itemElement(key: string): HTMLElement | null {
    return dock?.querySelector<HTMLElement>(`[data-dock-key="${CSS.escape(key)}"]`) ?? null;
  }

  function placeLabel(next: DockLabelState): void {
    const wasShown = label.mode !== 'hidden';
    const element = next.key ? itemElement(next.key) : null;
    if (element && dock) {
      const rect = element.getBoundingClientRect();
      labelX = rect.left + rect.width / 2 - dock.getBoundingClientRect().left;
    }
    labelSlides = wasShown && next.mode !== 'hidden' && !prefersReducedMotion();
    label = next;
  }

  function windowForKey(key: string | null): WorkspaceWindowState | null {
    if (!key?.startsWith('win:')) return null;
    return windows.find((window: WorkspaceWindowState) => window.key === key.slice(4)) ?? null;
  }

  function labelText(key: string | null): string {
    if (!key) return '';
    if (key === 'new') return 'New chat';
    if (key.startsWith('more:')) {
      const kind = key.slice(5) as DockLeftKind;
      return `${hiddenCount(kind)} more ${KIND_NOUN[kind]}`;
    }
    if (key === 'project') return project ? `${project.name} · back to main dashboard` : '';
    if (key === 'dashboard') return dashboardSnapshotActive ? 'Restore windows' : 'Show dashboard';
    if (key === 'stack') return `${overflow.hidden.length} more ${overflow.hidden.length === 1 ? 'window' : 'windows'}`;
    const agent = agentEntries.get(key);
    if (agent) return agentName(agent.agent);
    const app = appEntries.get(key);
    if (app) return app.app.title;
    const projectEntry = projectEntries.get(key);
    if (projectEntry) return `${projectLabel(projectEntry.project)} · project`;
    const chat = chatEntries.get(key);
    if (chat) return chatTitle(chat);
    const window = windowForKey(key);
    return window ? windowTile(window).title : '';
  }

  /** An app's own status line, the tooltip's second line. */
  function labelStatus(key: string | null): string {
    return (key && appEntries.get(key)?.app.status_line?.text) || '';
  }

  const labelWindow = $derived(label.mode === 'preview' ? windowForKey(label.key) : null);
  const labelPreview = $derived(labelWindow ? windowTile(labelWindow) : null);

  // On the phone a tap opens the item under its own label, so a touch shows no label; the pointer type of the touch is
  // known (pointerover, captured by the dock) before its enter events.
  let touchPointer = false;
  function hoverItem(key: string, previewable = false): void {
    if (draggedKey || (touchPointer && variant !== 'desktop')) return;
    labels.hover(key, previewable);
  }

  // Activation ---------------------------------------------------------------

  function activate(key: string): void {
    if (suppressActivationKey === key) {
      suppressActivationKey = null;
      return;
    }
    labels.dismiss();
    if (onOpenWindow) {
      const window = windows.find((item: WorkspaceWindowState) => item.key === key);
      if (window) onOpenWindow(window);
      return;
    }
    if (activeWindowKey === key) {
      manager.minimize(key);
      return;
    }
    manager.restore(key);
  }

  function activateAgent(entry: DockAgentEntry): void {
    const window = windowOfLeftKey.get(entry.key);
    if (window) activate(window.key);
    else {
      labels.dismiss();
      launcher?.openAgent(entry.agent);
    }
  }

  function activateApp(entry: DockAppEntry): void {
    const window = windowOfLeftKey.get(entry.key);
    if (window) activate(window.key);
    else {
      labels.dismiss();
      launcher?.openApp(entry.app);
    }
  }

  function chatTitle(entry: DockChatEntry): string {
    return entry.conversation.title?.trim() || (entry.agent ? agentName(entry.agent) : 'Conversation');
  }

  function activateChat(entry: DockChatEntry): void {
    const window = windowOfLeftKey.get(entry.key);
    if (window) activate(window.key);
    else {
      labels.dismiss();
      launcher?.openChat(entry.conversation);
    }
  }

  function toggleDashboard(): void {
    labels.dismiss();
    if (dashboardSnapshotActive) {
      manager.restoreDashboard();
      dashboardSnapshotActive = manager.hasDashboardSnapshot();
      return;
    }
    const result = manager.showDashboard();
    dashboardSnapshotActive = result.status === 'minimized';
  }

  function toggleStack(kind: DockLeftKind, event: MouseEvent): void {
    stackButton = event.currentTarget as HTMLElement;
    labels.dismiss();
    stackQuery = '';
    stackTouched = [];
    stackOpen = stackOpen === kind ? null : kind;
  }

  function activateProject(entry: DockProjectEntry): void {
    labels.dismiss();
    launcher?.openProject(entry.project);
  }

  // Menus --------------------------------------------------------------------

  /** What *Keep in Dock* keeps for a window: its chat, its app, else its agent; null when the dock cannot hold it. */
  function pinKeyOfWindow(window: WorkspaceWindowState): string | null {
    const leftKey = leftKeyOfWindow(window);
    // A main chat's window belongs to its agent tile; any other chat is kept as itself.
    if (window.kind === 'conversation') return leftKey ?? dockChatKey(window.entityId);
    if (leftKey) return leftKey;
    const agent = agentFor(window);
    const key = agent ? dockAgentKey(agent.agent_id) : null;
    return key && agentEntries.has(key) ? key : null;
  }

  function openMenu(key: string, anchor: HTMLElement, invoker = key): void {
    labels.dismiss();
    menuInvoker = invoker;
    menu = { key, anchor };
  }

  /** The dock item that opened a menu or panel stays its focus target even when the menu closes after a click elsewhere. */
  let menuInvoker: string | null = null;

  /**
   * Where focus returns when a dock menu or the All panel closes: the item that opened it, or the
   * dock's tab stop when that item has gone. An action that opened a window has already moved focus
   * into it, and that focus is kept.
   */
  function dockFocusTarget(key: string | null): HTMLElement | null {
    const active = document.activeElement;
    if (active && active !== document.body && !active.closest('[data-anchored-panel]')) return active as HTMLElement;
    return (key ? itemElement(key) : null) ?? (tabKey ? itemElement(tabKey) : null);
  }

  function closeMenu(): void {
    menu = null;
  }

  function setPinned(key: string, pinned: boolean): void {
    ownPinChange = key;
    if (launcher) void settle(key, launcher.setPinned(key, pinned));
  }

  /**
   * A change the server refused is rolled back by the store, which the order gate would treat as someone
   * else's change and hold back while the dock is in use; a failed own change is re-applied at once instead.
   */
  async function settle(key: string, change: Promise<boolean>): Promise<void> {
    if (await change) return;
    ownPinChange = key;
    resortTick += 1;
  }

  function restoreWindow(key: string): void {
    manager.restore(key);
  }

  const menuEntries = $derived.by((): MenuEntry[] => {
    if (!menu) return [];
    const key = menu.key;
    if (key === 'stack') {
      return overflow.hidden.map((window: WorkspaceWindowState) => ({
        id: `show-${window.key}`, label: windowTile(window).title, windowKey: window.key, run: () => restoreWindow(window.key),
      }));
    }
    // The phone's bar has two kinds of item and one action each: an open item is closed, a pinned chat is unpinned.
    if (variant === 'bar') {
      const pinnedChat = chatEntries.get(key);
      if (pinnedChat) {
        return [
          { id: 'open', label: 'Open', run: () => activateChat(pinnedChat) },
          { id: 'pin', label: 'Unpin', run: () => setPinned(key, false) },
        ];
      }
      const open = windowForKey(key);
      return open ? [
        { id: 'open', label: 'Open', run: () => activate(open.key) },
        { id: 'close', label: 'Close', danger: true, run: () => (onCloseWindow ?? ((item: WorkspaceWindowState) => void manager.close(item.key)))(open) },
      ] : [];
    }
    // An agent's main chat, an app's document and a kept chat have no window tile, so their menus act on the window.
    const leftWindow = windowOfLeftKey.get(key);
    const closeLeft: MenuEntry[] = leftWindow
      ? [{ id: 'close', label: 'Close', danger: true, run: () => void manager.close(leftWindow.key) }]
      : [];
    const agent = agentEntries.get(key);
    if (agent) {
      const pinned = pins.includes(key);
      return [
        { id: 'open', label: 'Open main chat', run: () => (leftWindow ? restoreWindow(leftWindow.key) : activateAgent(agent)) },
        { id: 'topic', label: 'New topic chat', run: () => launcher?.newTopicChat(agent.agent) },
        { id: 'work', label: 'Show running work', disabled: !agent.runningWorkConversationId, run: () => launcher?.showRunningWork(agent) },
        pinned
          ? { id: 'pin', label: 'Remove from Dock', run: () => setPinned(key, false) }
          : { id: 'pin', label: 'Keep in Dock', run: () => setPinned(key, true) },
        ...closeLeft,
      ];
    }
    const app = appEntries.get(key);
    if (app) {
      const pinned = pins.includes(key);
      return [
        { id: 'open', label: 'Open', run: () => (leftWindow ? restoreWindow(leftWindow.key) : activateApp(app)) },
        ...(leftWindow ? [{ id: 'full', label: 'Open full page', run: () => void goto(leftWindow.canonicalHref) }] : []),
        pinned
          ? { id: 'pin', label: 'Remove from Dock', run: () => setPinned(key, false) }
          : { id: 'pin', label: 'Keep in Dock', run: () => setPinned(key, true) },
        ...closeLeft,
      ];
    }
    const project = projectEntries.get(key);
    if (project) {
      const pinned = pins.includes(key);
      return [
        { id: 'open', label: 'Open project dashboard', run: () => activateProject(project) },
        pinned
          ? { id: 'pin', label: 'Remove from Dock', run: () => setPinned(key, false) }
          : { id: 'pin', label: 'Keep in Dock', run: () => setPinned(key, true) },
      ];
    }
    const chat = chatEntries.get(key);
    if (chat) {
      return [
        { id: 'open', label: 'Open', run: () => (leftWindow ? restoreWindow(leftWindow.key) : activateChat(chat)) },
        { id: 'full', label: 'Open full page', run: () => void goto(`/chat/${encodeURIComponent(chat.conversation.conversation_id)}`) },
        { id: 'pin', label: 'Remove from Dock', run: () => setPinned(key, false) },
        ...closeLeft,
      ];
    }
    const window = windowForKey(key);
    if (!window) return [];
    const pinKey = pinKeyOfWindow(window);
    const kept = pinKey !== null && pins.includes(pinKey);
    return [
      { id: 'show', label: 'Show', run: () => restoreWindow(window.key) },
      { id: 'full', label: 'Open full page', run: () => void goto(window.canonicalHref) },
      { id: 'pin', label: 'Keep in Dock', checked: kept, disabled: pinKey === null, run: () => { if (pinKey) setPinned(pinKey, !kept); } },
      { id: 'close', label: 'Close', danger: true, run: () => void manager.close(window.key) },
    ];
  });

  function stackRowMenu(event: Event, entry: MenuEntry): void {
    if (!entry.windowKey || !menu) return;
    event.preventDefault();
    // A hidden window has no dock button; focus returns to +N.
    openMenu(`win:${entry.windowKey}`, menu.anchor, menuInvoker ?? 'stack');
  }

  function runMenuEntry(entry: MenuEntry): void {
    if (entry.disabled) return;
    menu = null;
    entry.run();
  }

  function menuKeys(event: KeyboardEvent): void {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    const entries = [...(event.currentTarget as HTMLElement).querySelectorAll<HTMLElement>('[role^="menuitem"]:not(:disabled)')];
    const index = entries.indexOf(document.activeElement as HTMLElement);
    entries[(index + (event.key === 'ArrowDown' ? 1 : entries.length - 1)) % entries.length]?.focus();
    event.preventDefault();
  }

  // Keyboard -----------------------------------------------------------------

  function itemKeys(): string[] {
    return [...(dock?.querySelectorAll<HTMLElement>('[data-dock-key]:not(:disabled)') ?? [])].map((element) => element.dataset.dockKey ?? '');
  }

  function focusItem(key: string): void {
    rovingKey = key;
    itemElement(key)?.focus();
  }

  /** Moves the keyboard into the dock, to the item it last was on. */
  export function focusDock(): void {
    const keys = itemKeys();
    const key = rovingKey && keys.includes(rovingKey) ? rovingKey : keys[0];
    if (key) focusItem(key);
  }

  /** The dock buttons that have no item menu: the project chip, the stacks and the two end controls. */
  function hasItemMenu(key: string): boolean {
    return key !== 'dashboard' && key !== 'project' && key !== 'new' && !key.startsWith('more:');
  }

  function itemKeydown(event: KeyboardEvent, key: string): void {
    if (event.altKey) {
      if (key.startsWith('win:')) reorderWithKeyboard(event, key.slice(4));
      else if (leftKindOf(key)) moveLeftWithKeyboard(event, key);
      return;
    }
    if ((event.shiftKey && event.key === 'F10') || event.key === 'ContextMenu') {
      event.preventDefault();
      if (hasItemMenu(key)) openMenu(key, event.currentTarget as HTMLElement);
      return;
    }
    const keys = itemKeys();
    const index = keys.indexOf(key);
    const target = event.key === 'ArrowRight' ? keys[index + 1]
      : event.key === 'ArrowLeft' ? keys[index - 1]
        : event.key === 'Home' ? keys[0]
          : event.key === 'End' ? keys[keys.length - 1] : undefined;
    if (target === undefined) return;
    event.preventDefault();
    focusItem(target);
  }

  // Touch and pen long-press opens an item's menu, as a right click does; not every touch browser
  // sends contextmenu for a held button.
  const LONG_PRESS_MS = 500;
  const LONG_PRESS_SLOP = 8;
  let press: { key: string; element: HTMLElement; pointerId: number; x: number; y: number; timer: ReturnType<typeof setTimeout> } | null = null;
  let pressOpenedMenu = false;

  function pressStart(event: PointerEvent): void {
    pressEnd();
    pressOpenedMenu = false;
    if (event.pointerType !== 'touch' && event.pointerType !== 'pen') return;
    const element = (event.target as HTMLElement | null)?.closest<HTMLElement>('[data-dock-key]');
    const key = element?.dataset.dockKey;
    if (!element || !key || !hasItemMenu(key) || key === 'stack') return;
    const pointerId = event.pointerId;
    press = {
      key, element, pointerId, x: event.clientX, y: event.clientY,
      timer: setTimeout(() => {
        press = null;
        pressOpenedMenu = true;
        openMenu(key, element);
      }, LONG_PRESS_MS),
    };
  }

  function pressMove(event: PointerEvent): void {
    if (press?.pointerId === event.pointerId
      && Math.hypot(event.clientX - press.x, event.clientY - press.y) > LONG_PRESS_SLOP) pressEnd();
  }

  function pressEnd(): void {
    if (press) clearTimeout(press.timer);
    press = null;
  }

  /** The tap that ends a long-press must not also activate the item. */
  function pressClick(event: MouseEvent): void {
    if (!pressOpenedMenu) return;
    pressOpenedMenu = false;
    event.preventDefault();
    event.stopPropagation();
  }

  function contextMenu(event: MouseEvent, key: string): void {
    event.preventDefault();
    openMenu(key, event.currentTarget as HTMLElement);
  }

  function handleWindowKeydown(event: KeyboardEvent): void {
    if (event.key !== 'Escape' || !drag) return;
    event.preventDefault();
    cancelDrag();
  }

  /** Every enabled dock button in visual order; the tab stop is always one of them. The drawer's rows hold the launcher only. */
  const enabledKeys = $derived(variant === 'rows' ? [...listedAgents, ...listedApps, ...listedProjects].map((entry) => entry.key) : [
    ...(project ? ['project'] : []),
    ...listedAgents.map((entry: DockAgentEntry) => entry.key),
    ...(stacked && hiddenAgents.length ? ['more:agent'] : []),
    ...listedApps.map((entry: DockAppEntry) => entry.key),
    ...(stacked && hiddenApps.length ? ['more:app'] : []),
    ...listedProjects.map((entry: DockProjectEntry) => entry.key),
    ...(stacked && hiddenProjects.length ? ['more:project'] : []),
    ...shownChats.map((entry: DockChatEntry) => entry.key),
    ...overflow.visible.map((window: WorkspaceWindowState) => `win:${window.key}`),
    ...(overflow.hidden.length ? ['stack'] : []),
    ...(dashboardSnapshotActive || visibleWindowCount > 0 ? ['dashboard'] : []),
    ...(launcher?.newChat ? ['new'] : []),
  ]);
  const tabKey = $derived(rovingKey && enabledKeys.includes(rovingKey) ? rovingKey : enabledKeys[0] ?? null);
  function tabIndexOf(key: string): number {
    return tabKey === key ? 0 : -1;
  }
  // When the item holding the roving key goes away or is disabled, the key moves to its nearest
  // surviving neighbour, and keyboard focus follows if it was on the item, so focus never drops to the page.
  let previousKeys: string[] = [];
  let lastFocusedKey: string | null = null;
  $effect(() => {
    const keys = enabledKeys;
    const key = untrack(() => rovingKey);
    const before = previousKeys;
    previousKeys = keys;
    if (!key || keys.includes(key)) return;
    const index = before.indexOf(key);
    const neighbour = index < 0 ? keys[0]
      : [...before.slice(index + 1), ...before.slice(0, index).reverse()].find((candidate) => keys.includes(candidate)) ?? keys[0];
    // A removed button takes focus to <body>; only then is focus handed on.
    const active = document.activeElement;
    const hadFocus = lastFocusedKey === key && (!active || active === document.body);
    rovingKey = neighbour ?? null;
    if (hadFocus && neighbour) void tick().then(() => itemElement(neighbour)?.focus());
  });

  function dockFocusIn(event: FocusEvent): void {
    focusWithin = true;
    const target = event.target as HTMLElement | null;
    const key = target?.closest<HTMLElement>('[data-dock-key]')?.dataset.dockKey;
    if (!key) return;
    rovingKey = key;
    lastFocusedKey = key;
    if (target?.matches(':focus-visible')) labels.focus(key);
  }

  function dockFocusOut(event: FocusEvent): void {
    const next = event.relatedTarget as Node | null;
    if (next && dock?.contains(next)) return;
    // Focus moved elsewhere on purpose; a button that is removed leaves no related target.
    if (next) lastFocusedKey = null;
    focusWithin = false;
    labels.focus(null);
  }

  // Reordering the left group ------------------------------------------------------
  // Kept items show first, in the person's pin order, so a drop is a pin move: the item lands among the
  // kept items of its kind (an unkept one is kept by it). The order is persisted through the dock-pins
  // preference, which agents manage through the dashboard_dock tool as well.

  function leftKindOf(key: string): DockLeftKind | null {
    return agentEntries.has(key) ? 'agent' : appEntries.has(key) ? 'app' : projectEntries.has(key) ? 'project'
      : chatEntries.has(key) ? 'chat' : null;
  }

  function shownKeysOf(kind: DockLeftKind): string[] {
    return (kind === 'agent' ? listedAgents : kind === 'app' ? listedApps : kind === 'project' ? listedProjects : shownChats)
      .map((entry: { key: string }) => entry.key);
  }

  /** Moves `key` to `index` among its kind's shown items without it. */
  function moveLeft(key: string, index: number): void {
    const kind = leftKindOf(key);
    if (!kind || !launcher) return;
    ownPinChange = key;
    void settle(key, launcher.movePin(key, dockPinPosition(pins, key, shownKeysOf(kind), index)));
  }

  function moveLeftWithKeyboard(event: KeyboardEvent, key: string): void {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    const kind = leftKindOf(key);
    if (!kind || !pins.includes(key)) return;
    const shown = shownKeysOf(kind);
    const index = shown.indexOf(key) + (event.key === 'ArrowLeft' ? -1 : 1);
    if (index < 0 || index >= shown.length) return;
    moveLeft(key, index);
    announcement = `${labelText(key)} moved to position ${index + 1} of ${shown.length}.`;
  }

  let leftDrag = $state<{ key: string; kind: DockLeftKind } | null>(null);
  let leftDrop = $state<{ key: string; after: boolean } | null>(null);

  /** Which side of an item a drag would drop on, for its indicator. */
  function dropSide(key: string): 'before' | 'after' | undefined {
    return leftDrop?.key === key ? (leftDrop.after ? 'after' : 'before') : undefined;
  }

  /** The drag attributes of one left item; an item takes drops only from its own kind. */
  function leftDnd(key: string) {
    const kind = leftKindOf(key);
    const accepts = () => leftDrag !== null && leftDrag.kind === kind && leftDrag.key !== key;
    return {
      draggable: true,
      ondragstart: (event: DragEvent) => {
        if (!kind) return;
        leftDrag = { key, kind };
        labels.dismiss();
        if (event.dataTransfer) {
          event.dataTransfer.effectAllowed = 'move';
          event.dataTransfer.setData('text/plain', key);
        }
      },
      ondragover: (event: DragEvent) => {
        if (!accepts()) return;
        event.preventDefault();
        const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
        const after = event.clientX > rect.left + rect.width / 2;
        if (leftDrop?.key !== key || leftDrop.after !== after) leftDrop = { key, after };
      },
      ondrop: (event: DragEvent) => {
        if (!accepts() || !leftDrag) return;
        event.preventDefault();
        const others = shownKeysOf(leftDrag.kind).filter((shown) => shown !== leftDrag?.key);
        const after = leftDrop?.key === key && leftDrop.after;
        moveLeft(leftDrag.key, others.indexOf(key) + (after ? 1 : 0));
        leftDrag = null;
        leftDrop = null;
      },
      ondragend: () => {
        leftDrag = null;
        leftDrop = null;
      },
    };
  }

  // Window drag in the right group --------------------------------------------

  function announcePosition(key: string, title: string): void {
    const ordered: WorkspaceWindowState[] = manager.snapshot()
      .sort((a: WorkspaceWindowState, b: WorkspaceWindowState) => a.switcherOrder - b.switcherOrder);
    const position = ordered.findIndex((window: WorkspaceWindowState) => window.key === key) + 1;
    announcement = `${title} moved to position ${position} of ${ordered.length}.`;
  }

  function reorderWithKeyboard(event: KeyboardEvent, key: string): void {
    suppressActivationKey = null;
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    event.preventDefault();
    const visible = overflow.visible;
    const index = visible.findIndex((window: WorkspaceWindowState) => window.key === key);
    const target = visible[index + (event.key === 'ArrowLeft' ? -1 : 1)];
    if (!target) return;
    const title = windowTile(visible[index]).title;
    const previousLefts = new Map(
      [...(dockStrip?.querySelectorAll<HTMLElement>('[data-workspace-switcher-key]') ?? [])]
        .map((element) => [element.dataset.workspaceSwitcherKey, element.getBoundingClientRect().left] as const),
    );
    if (!manager.reorderSwitcher(key, target.key, event.key === 'ArrowLeft' ? 'before' : 'after')) return;
    announcePosition(key, title);
    if (keyboardMotionTimer !== null) clearTimeout(keyboardMotionTimer);
    keyboardMotionKey = null;
    requestAnimationFrame(() => {
      if (!prefersReducedMotion()) {
        keyboardOffsets = Object.fromEntries(
          [...(dockStrip?.querySelectorAll<HTMLElement>('[data-workspace-switcher-key]') ?? [])]
            .map((element) => {
              const itemKey = element.dataset.workspaceSwitcherKey;
              const previousLeft = itemKey ? previousLefts.get(itemKey) : undefined;
              return [itemKey, previousLeft === undefined ? 0 : previousLeft - element.getBoundingClientRect().left];
            })
            .filter(([itemKey]) => itemKey !== undefined),
        ) as Record<string, number>;
        keyboardFlipActive = true;
      }
      keyboardMotionKey = key;
      requestAnimationFrame(() => {
        keyboardFlipActive = false;
        requestAnimationFrame(() => { keyboardOffsets = {}; });
      });
      keyboardMotionTimer = setTimeout(() => {
        keyboardOffsets = {};
        if (keyboardMotionKey === key) keyboardMotionKey = null;
        keyboardMotionTimer = null;
      }, 220);
    });
  }

  function stableSlots(): WorkspaceDockSlot[] {
    if (!dockStrip) return [];
    const stripRect = dockStrip.getBoundingClientRect();
    return [...dockStrip.querySelectorAll<HTMLElement>('[data-workspace-switcher-key]')]
      .map((element) => {
        const rect = element.getBoundingClientRect();
        const hasLayoutMetrics = element.offsetWidth > 0;
        return {
          key: element.dataset.workspaceSwitcherKey ?? '',
          left: hasLayoutMetrics ? stripRect.left + element.offsetLeft - dockStrip!.scrollLeft : rect.left,
          width: hasLayoutMetrics ? element.offsetWidth : rect.width,
        };
      })
      .filter((slot) => slot.key);
  }

  function updateInsertion(clientX: number): void {
    if (!drag) return;
    const slots = stableSlots();
    if (slots.length !== drag.initialOrder.length) return;
    const insertion = workspaceDockInsertion(slots, drag.key, clientX, drag.insertionIndex);
    drag = { ...drag, slots, insertionIndex: insertion.index };
    provisionalOrder = insertion.order;
  }

  function stopAutoScroll(): void {
    if (autoScrollFrame !== null) cancelAnimationFrame(autoScrollFrame);
    autoScrollFrame = null;
    dragPointerX = null;
    dragPointerY = null;
  }

  function autoScroll(): void {
    autoScrollFrame = null;
    if (!dockScroller || !draggedKey || dragPointerX === null || dragPointerY === null) return;
    const rect = dockScroller.getBoundingClientRect();
    const delta = dragPointerX < rect.left + 32 ? -12 : dragPointerX > rect.right - 32 ? 12 : 0;
    if (!delta) return;
    dockScroller.scrollLeft += delta;
    updateInsertion(dragPointerX);
    autoScrollFrame = requestAnimationFrame(autoScroll);
  }

  function startAutoScroll(clientX: number, clientY: number): void {
    dragPointerX = clientX;
    dragPointerY = clientY;
    if (autoScrollFrame === null) autoScrollFrame = requestAnimationFrame(autoScroll);
  }

  function startDrag(event: PointerEvent, key: string): void {
    if (event.button !== 0 || variant !== 'desktop') return;
    suppressActivationKey = null;
    const initialOrder = overflow.visible.map((window: WorkspaceWindowState) => window.key);
    const slots = stableSlots();
    const sourceElement = dockStrip?.querySelector<HTMLElement>(`[data-workspace-switcher-key="${CSS.escape(key)}"]`);
    const sourceRect = sourceElement?.getBoundingClientRect();
    const gap = initialOrder.length < 2 ? 0 : Math.max(0, slots[1].left - slots[0].left - slots[0].width);
    const window = overflow.visible.find((item: WorkspaceWindowState) => item.key === key);
    drag = {
      key,
      startX: event.clientX,
      startY: event.clientY,
      pointerId: event.pointerId,
      initialOrder,
      slots,
      gap,
      insertionIndex: initialOrder.indexOf(key),
      grabOffsetX: event.clientX - (sourceRect?.left ?? event.clientX),
      grabOffsetY: event.clientY - (sourceRect?.top ?? event.clientY),
      ghostWidth: sourceRect?.width ?? 0,
      ghostHeight: sourceRect?.height ?? 0,
      title: window ? windowTile(window).title : '',
    };
    dragCaptureTarget = event.currentTarget as HTMLElement;
    installDragListeners();
    dragCaptureTarget.setPointerCapture?.(event.pointerId);
  }

  function moveDrag(event: PointerEvent): void {
    if (!drag || event.pointerId !== drag.pointerId) return;
    if (!draggedKey && Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY) >= DRAG_THRESHOLD) {
      // A long-press that already opened the menu owns this pointer; one that has not yet fired gives way to the drag.
      if (pressOpenedMenu) return;
      pressEnd();
      draggedKey = drag.key;
      provisionalOrder = drag.initialOrder;
      labels.dismiss();
      dragCaptureTarget?.blur();
    }
    if (!draggedKey) return;
    event.preventDefault();
    dragPointerX = event.clientX;
    dragPointerY = event.clientY;
    updateInsertion(event.clientX);
    startAutoScroll(event.clientX, event.clientY);
  }

  function endDrag(event: PointerEvent): void {
    if (!drag || event.pointerId !== drag.pointerId) return;
    const sourceKey = drag.key;
    if (draggedKey) {
      event.preventDefault();
      suppressNextActivation(sourceKey);
      const order = provisionalOrder ?? drag.initialOrder;
      if (order.some((key, index) => key !== drag!.initialOrder[index])) {
        const sourceIndex = order.indexOf(sourceKey);
        const targetKey = sourceIndex === 0 ? order[1] : order[sourceIndex - 1];
        const placement = sourceIndex === 0 ? 'before' : 'after';
        if (targetKey && manager.reorderSwitcher(sourceKey, targetKey, placement)) announcePosition(sourceKey, drag.title);
      }
    }
    clearDrag(event.pointerId);
  }

  function cancelDrag(event?: PointerEvent): void {
    if (event && drag && event.pointerId !== drag.pointerId) return;
    if (draggedKey && drag) suppressNextActivation(drag.key);
    clearDrag(event?.pointerId ?? drag?.pointerId);
  }

  function suppressNextActivation(key: string): void {
    suppressActivationKey = key;
    if (suppressActivationTimer !== null) clearTimeout(suppressActivationTimer);
    suppressActivationTimer = setTimeout(() => {
      if (suppressActivationKey === key) suppressActivationKey = null;
      suppressActivationTimer = null;
    }, 0);
  }

  function clearDrag(pointerId?: number): void {
    if (pointerId !== undefined && dragCaptureTarget?.hasPointerCapture?.(pointerId)) dragCaptureTarget.releasePointerCapture(pointerId);
    dragCaptureTarget = null;
    removeDragListeners();
    drag = null;
    draggedKey = null;
    provisionalOrder = null;
    stopAutoScroll();
  }

  function installDragListeners(): void {
    if (dragListenersInstalled) return;
    window.addEventListener('pointermove', moveDrag, { passive: false });
    window.addEventListener('pointerup', endDrag);
    window.addEventListener('pointercancel', cancelDrag);
    window.addEventListener('lostpointercapture', cancelDrag);
    dragListenersInstalled = true;
  }

  function removeDragListeners(): void {
    if (!dragListenersInstalled) return;
    window.removeEventListener('pointermove', moveDrag);
    window.removeEventListener('pointerup', endDrag);
    window.removeEventListener('pointercancel', cancelDrag);
    window.removeEventListener('lostpointercapture', cancelDrag);
    dragListenersInstalled = false;
  }

  function itemStyle(key: string): string {
    if (!draggedKey || !drag || !provisionalOrder) {
      const keyboardOffset = keyboardOffsets[key] ?? 0;
      return keyboardOffset ? `transform:translate3d(${keyboardOffset}px, 0, 0);` : '';
    }
    if (key === draggedKey) return '';
    const initialRect = drag.slots.find((slot) => slot.key === key);
    const previewLeft = provisionalLefts()[key];
    if (!initialRect || previewLeft === undefined) return '';
    return `transform:translate3d(${previewLeft - initialRect.left}px, 0, 0);`;
  }

  function provisionalLefts(): Record<string, number> {
    const activeDrag = drag;
    const order = provisionalOrder;
    if (!activeDrag || !order?.length) return {};
    return workspaceDockOrderLefts(activeDrag.slots, order, activeDrag.gap);
  }

  function dropIndicatorStyle(): string {
    if (!draggedKey || !drag || !provisionalOrder || !dockStrip) return '';
    const slotLeft = provisionalLefts()[draggedKey];
    if (slotLeft === undefined) return '';
    const stripRect = dockStrip.getBoundingClientRect();
    return `left:${slotLeft - stripRect.left + dockStrip.scrollLeft - 2}px;`;
  }

  function ghostStyle(): string {
    if (!drag || dragPointerX === null || dragPointerY === null) return '';
    return [
      `left:${dragPointerX - drag.grabOffsetX}px`,
      `top:${dragPointerY - drag.grabOffsetY - (prefersReducedMotion() ? 0 : 3)}px`,
      `width:${drag.ghostWidth}px`,
      `height:${drag.ghostHeight}px`,
    ].join(';');
  }

  // Geometry -----------------------------------------------------------------

  function publishTop(top: number | null): void {
    const next = top === null ? null : Math.max(0, top);
    if (next === publishedTop) return;
    publishedTop = next;
    onTopChange?.(next);
  }

  /** The row the dock may take. */
  function measureRoom(): void {
    rowWidth = variant === 'desktop' && wrap && wrap.clientWidth ? wrap.clientWidth : null;
  }

  function measureDock(node: HTMLElement): { destroy(): void } {
    resizeObserver?.disconnect();
    publishTop(node.getBoundingClientRect().top);
    resizeObserver = new ResizeObserver(() => {
      publishTop(node.getBoundingClientRect().top);
      measureRoom();
    });
    resizeObserver.observe(node);
    if (wrap) resizeObserver.observe(wrap);
    return {
      destroy(): void {
        resizeObserver?.disconnect();
        resizeObserver = null;
        publishTop(null);
      },
    };
  }

  $effect(() => {
    if (!dockVisible) publishTop(null);
  });

  // A tile bounces once when a window opens from it. The first render only learns what is open.
  let knownWindowKeys: Set<string> | null = null;
  $effect(() => {
    const keys = new Set<string>(windows.map((item: WorkspaceWindowState) => item.key));
    const known = knownWindowKeys;
    knownWindowKeys = keys;
    if (!known) return;
    for (const key of keys) {
      if (known.has(key)) continue;
      void tick().then(() => { const tile = dockTileOf(key); if (tile) bounceTile(tile); });
    }
  });

  onMount(() => {
    const visibility = () => {
      pageHidden = document.visibilityState === 'hidden';
      if (pageHidden) for (const flip of [...flips]) flip.finish();
    };
    visibility();
    document.addEventListener('visibilitychange', visibility);
    const unsubscribe = manager.subscribe(() => { dashboardSnapshotActive = manager.hasDashboardSnapshot(); });
    return () => {
      document.removeEventListener('visibilitychange', visibility);
      unsubscribe();
    };
  });

  onDestroy(() => {
    labels.destroy();
    resizeObserver?.disconnect();
    if (keyboardMotionTimer !== null) clearTimeout(keyboardMotionTimer);
    if (suppressActivationTimer !== null) clearTimeout(suppressActivationTimer);
    stopAutoScroll();
    removeDragListeners();
    publishTop(null);
  });
</script>

<svelte:window onkeydown={handleWindowKeydown} />

<!-- One kind's stack: what its cap leaves out, as overlapping faces; a click opens the list upward. -->
{#snippet stack(kind: DockLeftKind)}
  {@const count = hiddenCount(kind)}
  {#if count}
    <Button
      variant={null}
      size={null}
      class="dock-it"
      data-dock-key={`more:${kind}`}
      data-dock-kind="more"
      data-testid={`workspace-dock-more-${kind}`}
      aria-label={`${count} more ${KIND_NOUN[kind]}`}
      aria-haspopup="dialog"
      aria-expanded={stackOpen === kind}
      tabindex={tabIndexOf(`more:${kind}`)}
      onclick={(event) => toggleStack(kind, event)}
      onpointerenter={() => hoverItem(`more:${kind}`)}
      onkeydown={(event) => itemKeydown(event, `more:${kind}`)}
    >
      <span class="dock-face dock-pile" aria-hidden="true">
        {#if kind === 'agent'}
          {#each hiddenAgents.slice(0, 3) as entry, index (entry.key)}
            <span class="dock-pile-face" style={`--i:${index}`}><AgentAvatar name={agentName(entry.agent)} avatarUrl={entry.agent.avatar_url ?? null} draggable={false} class="h-full w-full rounded-full" /></span>
          {/each}
        {:else if kind === 'app'}
          {#each hiddenApps.slice(0, 3) as entry, index (entry.key)}
            <span class="dock-pile-face" style={`--i:${index}`}><AppIcon app={entry.app.app} src={entry.app.icon_url} class="h-full w-full" /></span>
          {/each}
        {:else}
          {#each hiddenProjects.slice(0, 3) as entry, index (entry.key)}
            <span class="dock-pile-face" style={`--i:${index}`}><ProjectAvatar name={entry.project.name} avatarUrl={entry.project.avatar_url} icon={entry.project.metadata?.icon} color={entry.project.color ?? null} class="h-full w-full" /></span>
          {/each}
        {/if}
        <span class="dock-pile-count tabular-nums">{count}</span>
      </span>
    </Button>
  {/if}
{/snippet}

{#snippet indicator(open: boolean, focused: boolean)}
  {#if open}<span class={`dock-ind ${focused ? 'dock-ind--focus' : ''}`} data-testid={focused ? 'dock-focus-indicator' : 'dock-open-indicator'} aria-hidden="true"></span>{/if}
{/snippet}

{#if dockVisible}
  <div
    bind:this={wrap}
    class={variant === 'desktop'
      ? 'workspace-dock-wrap pointer-events-none fixed bottom-[calc(var(--app-shell-bottom-offset,0px)+0.75rem)] right-3 z-[78] flex justify-center motion-safe:transition-[left] motion-safe:duration-220'
      : 'workspace-dock-wrap'}
    style={variant === 'desktop' ? `left:${left}px` : undefined}
  >
    <nav
      use:measureDock
      bind:this={dock}
      aria-label="Workspace windows"
      class="workspace-dock pointer-events-auto relative flex min-w-0 max-w-full items-center"
      data-testid={variant === 'desktop' ? 'workspace-dock' : `workspace-dock-${variant}`}
      data-variant={variant}
      data-paused={pageHidden ? 'true' : 'false'}
      data-dragging={draggedKey !== null ? 'true' : 'false'}
      data-keyboard-flip={keyboardFlipActive ? 'true' : 'false'}
      data-provisional-order={provisionalOrder?.join(',') ?? undefined}
      onpointerovercapture={(event) => { touchPointer = event.pointerType === 'touch'; }}
      onpointerenter={() => { hovered = true; }}
      onpointerleave={() => { hovered = false; labels.leave(); }}
      onfocusin={dockFocusIn}
      onfocusout={dockFocusOut}
      onpointerdowncapture={pressStart}
      onpointermovecapture={pressMove}
      onpointerupcapture={pressEnd}
      onpointercancelcapture={pressEnd}
      onclickcapture={pressClick}
    >
      {#snippet agentTile(entry: DockAgentEntry)}
            {@const window = windowOfLeftKey.get(entry.key)}
            <Button
              variant={null}
              size={null}
              class="dock-it"
              data-dock-key={entry.key}
              data-dock-left-key={entry.key}
              data-dock-kind="agent"
              data-current={here(entry.mainConversationId ? `/chat/${entry.mainConversationId}` : null) ? 'true' : undefined}
              data-pinned={pins.includes(entry.key) ? 'true' : 'false'}
              data-drop={dropSide(entry.key)}
              data-dock-window-key={window?.key}
              {...leftDnd(entry.key)}
              data-testid={`workspace-dock-agent-${entry.agent.agent_id}`}
              aria-label={entry.state.label === 'No new activity' ? agentName(entry.agent) : `${agentName(entry.agent)}, ${entry.state.label}`}
              tabindex={tabIndexOf(entry.key)}
              onclick={() => activateAgent(entry)}
              onpointerenter={() => hoverItem(entry.key)}
              onkeydown={(event) => itemKeydown(event, entry.key)}
              oncontextmenu={(event) => contextMenu(event, entry.key)}
            >
              <span class="dock-face"><WorkspaceDockItem shape="agent" name={agentName(entry.agent)} avatarUrl={entry.agent.avatar_url ?? null} state={entry.state} /></span>
              {#if variant !== 'desktop'}<span class="dock-cap">{agentName(entry.agent)}</span>{/if}
              {@render indicator(Boolean(window), Boolean(window && window.key === activeWindowKey))}
            </Button>
      {/snippet}
      {#snippet appTile(entry: DockAppEntry)}
            {@const window = windowOfLeftKey.get(entry.key)}
            <Button
              variant={null}
              size={null}
              class="dock-it"
              data-dock-key={entry.key}
              data-dock-left-key={entry.key}
              data-dock-kind="app"
              data-current={here(window?.canonicalHref) ? 'true' : undefined}
              data-pinned={pins.includes(entry.key) ? 'true' : 'false'}
              data-drop={dropSide(entry.key)}
              data-dock-window-key={window?.key}
              {...leftDnd(entry.key)}
              data-testid={`workspace-dock-app-${entry.app.id}`}
              aria-label={entry.app.title}
              tabindex={tabIndexOf(entry.key)}
              onclick={() => activateApp(entry)}
              onpointerenter={() => { hoverItem(entry.key); if (entry.app.entry) preloadRichViewer(); }}
              onfocus={() => { if (entry.app.entry) preloadRichViewer(); }}
              onkeydown={(event) => itemKeydown(event, entry.key)}
              oncontextmenu={(event) => contextMenu(event, entry.key)}
            >
              <span class="dock-face"><WorkspaceDockItem shape="app" name={entry.app.title} app={entry.app} /></span>
              {#if variant !== 'desktop'}<span class="dock-cap">{entry.app.title}</span>{/if}
              {@render indicator(Boolean(window), Boolean(window && window.key === activeWindowKey))}
            </Button>
      {/snippet}
      {#snippet projectTile(entry: DockProjectEntry)}
            <Button
              variant={null}
              size={null}
              class="dock-it"
              data-dock-key={entry.key}
              data-dock-left-key={entry.key}
              data-dock-kind="project"
              data-pinned={pins.includes(entry.key) ? 'true' : 'false'}
              data-drop={dropSide(entry.key)}
              {...leftDnd(entry.key)}
              data-testid={`workspace-dock-project-${entry.project.project_id}`}
              aria-label={projectLabel(entry.project)}
              tabindex={tabIndexOf(entry.key)}
              onclick={() => activateProject(entry)}
              onpointerenter={() => hoverItem(entry.key)}
              onkeydown={(event) => itemKeydown(event, entry.key)}
              oncontextmenu={(event) => contextMenu(event, entry.key)}
            >
              <span class="dock-face"><ProjectAvatar name={entry.project.name} avatarUrl={entry.project.avatar_url} icon={entry.project.metadata?.icon} color={entry.project.color ?? null} class="h-10 w-10" /></span>
              {#if variant !== 'desktop'}<span class="dock-cap">{projectLabel(entry.project)}</span>{/if}
            </Button>
      {/snippet}
      {#snippet chatTile(entry: DockChatEntry)}
              {@const window = windowOfLeftKey.get(entry.key)}
              {@const title = chatTitle(entry)}
              <Button
                variant={null}
                size={null}
                class="dock-it"
                data-dock-key={entry.key}
                data-dock-left-key={entry.key}
                data-dock-kind="chat"
                data-current={here(`/chat/${entry.conversation.conversation_id}`) ? 'true' : undefined}
                data-pinned="true"
                data-drop={dropSide(entry.key)}
                data-dock-window-key={window?.key}
                {...leftDnd(entry.key)}
                data-testid={`workspace-dock-chat-${entry.conversation.conversation_id}`}
                aria-label={entry.state.label === 'No new activity' ? title : `${title}, ${entry.state.label}`}
                tabindex={tabIndexOf(entry.key)}
                onclick={() => activateChat(entry)}
                onpointerenter={() => hoverItem(entry.key)}
                onkeydown={(event) => itemKeydown(event, entry.key)}
                oncontextmenu={(event) => contextMenu(event, entry.key)}
              >
                <span class="dock-face">
                  <WorkspaceDockItem
                    shape="bubble"
                    name={entry.agent ? agentName(entry.agent) : title}
                    avatarUrl={entry.agent?.avatar_url ?? null}
                    state={entry.state}
                    tint={entry.agent ? agentTint(entry.agent.agent_id) : null}
                    topic={{ title, icon: entry.conversation.icon ?? null }}
                    owner={entry.agent ? { name: agentName(entry.agent), avatarUrl: entry.agent.avatar_url ?? null } : null}
                    project={entry.conversation.project_id && !project ? badgeProject(entry.conversation.project_id) : null}
                  />
                </span>
                {#if variant === 'bar'}<span class="dock-pinned" data-testid="dock-pinned-glyph" aria-hidden="true"><Pin class="h-2.5 w-2.5" /></span>{/if}
                {#if variant !== 'desktop'}<span class="dock-cap">{title}</span>{/if}
                {@render indicator(Boolean(window), Boolean(window && window.key === activeWindowKey))}
              </Button>
      {/snippet}
      {#snippet openItem(window: WorkspaceWindowState)}
          {@const tile = windowTile(window)}
          {@const focused = window.key === activeWindowKey}
          <div
            class={`workspace-dock-item ${draggedKey === window.key ? 'workspace-dock-item--placeholder' : ''} ${keyboardMotionKey === window.key ? 'workspace-dock-item--keyboard-move' : ''}`}
            data-minimized={window.minimized}
            data-active={focused ? 'true' : 'false'}
            data-dragged={draggedKey === window.key ? 'true' : 'false'}
            data-workspace-switcher-key={window.key}
            data-testid={`workspace-dock-item-${window.key}`}
            style={itemStyle(window.key)}
          >
            <Button
              variant={null}
              size={null}
              class="dock-it"
              data-dock-key={`win:${window.key}`}
              data-dock-kind={tile.shape}
              data-current={here(window.canonicalHref) ? 'true' : undefined}
              data-dock-window-key={window.key}
              aria-current={focused ? 'true' : undefined}
              aria-label={`${window.minimized ? 'Restore' : focused ? 'Minimize' : 'Focus'} ${tile.title}. Alt plus left or right arrow moves this item.`}
              aria-grabbed={draggedKey === window.key ? 'true' : undefined}
              data-testid={`workspace-dock-restore-${window.key}`}
              tabindex={tabIndexOf(`win:${window.key}`)}
              onclick={() => activate(window.key)}
              onkeydown={(event) => itemKeydown(event, `win:${window.key}`)}
              onpointerdown={(event) => startDrag(event, window.key)}
              onpointerenter={() => hoverItem(`win:${window.key}`, true)}
              oncontextmenu={(event) => contextMenu(event, `win:${window.key}`)}
            >
              <span class="dock-face">
                <WorkspaceDockItem {...tileFace(window, tile)} />
              </span>
              {#if variant !== 'desktop'}<span class="dock-cap">{tile.shape === 'agent' && tile.agent ? agentName(tile.agent) : tile.title}</span>{/if}
              {#if variant !== 'bar'}{@render indicator(true, focused)}{/if}
            </Button>
          </div>
      {/snippet}
      {#snippet section(title: string, id: string, tiles: Snippet)}
        <section class="dock-section" data-section={id} data-testid={`phone-dock-section-${id}`}>
          <h3 class="dock-section-title">{title}</h3>
          <HScrollFrame><div class="dock-group dock-left" use:hscroll>{@render tiles()}</div></HScrollFrame>
        </section>
      {/snippet}
      {#snippet agentRow()}{#each listedAgents as entry (entry.key)}{@render agentTile(entry)}{/each}{/snippet}
      {#snippet appRow()}{#each listedApps as entry (entry.key)}{@render appTile(entry)}{/each}{/snippet}
      {#snippet projectRow()}{#each listedProjects as entry (entry.key)}{@render projectTile(entry)}{/each}{/snippet}
      {#if variant === 'rows'}
        <!-- The drawer is the launcher: a new chat, then the agents, apps and projects. The pinned chats and the open items are the bar's. -->
        {#if launcher?.newChat}
          <Button variant={null} size={null} class="dock-new" data-testid="phone-dock-new-chat" onclick={() => launcher?.newChat?.()}>
            <Plus class="h-4 w-4" aria-hidden="true" />New chat
          </Button>
        {/if}
        {#if launcher}
          {#if hasAgents}{@render section('Agents', 'agents', agentRow)}{/if}
          {#if hasApps}{@render section('Apps', 'apps', appRow)}{/if}
          {#if hasProjects}{@render section('Projects', 'projects', projectRow)}{/if}
        {/if}
      {:else if variant === 'bar'}
        <!-- The agents whose main chat is open, a separator, then the windows (pinned chats first, then the other open items by recency), scrolling sideways over the whole width. The controls on the right edge sit outside the scroller: home (away from the dashboard) and the chevrons, which open the drawer (or close it, turned down) as a swipe up does. -->
        <div class="dock-bar" data-testid="phone-dock-slots">
          <HScrollFrame class="dock-bar-frame">
            <div class="dock-bar-slots" bind:this={barSlots} use:hscroll>
              {#if !loading}
                {#if barLead}{@render agentTile(barLead)}{/if}
                {#each barAgents as window (window.key)}{@render openItem(window)}{/each}
                {#if (barLead || barAgents.length) && (shownChats.length || barWindows.length)}<span class="dock-sep" aria-hidden="true"></span>{/if}
                {#each shownChats as entry (entry.key)}{@render chatTile(entry)}{/each}
                {#each barWindows as window (window.key)}{@render openItem(window)}{/each}
                {#if !barLead && shownChats.length === 0 && barOpen.length === 0}<span class="dock-bar-empty">Nothing open. Swipe up for agents and apps.</span>{/if}
              {/if}
            </div>
          </HScrollFrame>
          {#if !dashboardCurrent}
            <Button variant={null} size={null} class="dock-end dock-home" data-dock-key="dashboard" data-dock-kind="home" data-testid="phone-dock-dashboard"
              aria-label="Dashboard" onclick={() => onDashboard?.()}>
              <House class="h-[22px] w-[22px]" aria-hidden="true" />
            </Button>
          {/if}
          <Button variant={null} size={null} class="dock-end dock-all" data-dock-key="all" data-dock-kind="all" data-testid="phone-dock-all"
            aria-label={drawerOpen ? 'Hide all' : 'Show all'} aria-expanded={drawerOpen} data-open={drawerOpen ? 'true' : 'false'} onclick={() => onMore?.()}>
            <ChevronsUp class="dock-all-chevrons h-[18px] w-[18px]" aria-hidden="true" />
          </Button>
        </div>
      {:else}
      {#if project}
        <Button
          variant={null}
          size={null}
          class="dock-it"
          data-dock-key="project"
          data-dock-kind="project"
          data-testid="workspace-dock-project"
          aria-label={labelText('project')}
          tabindex={tabIndexOf('project')}
          onclick={() => void goto('/')}
          onpointerenter={() => hoverItem('project')}
          onkeydown={(event) => itemKeydown(event, 'project')}
        >
          <span class="dock-face"><ProjectAvatar name={project.name} avatarUrl={project.avatarUrl} icon={project.icon} color={project.color} class="h-10 w-10" /></span>
        </Button>
      {/if}
      {#if hasScroll}
        {#if project}<span class="dock-sep" aria-hidden="true"></span>{/if}
        <!-- One scroller for the whole row (agents, apps, projects, pinned chats, open windows): when the open, pinned and current items alone exceed the width, everything scrolls together. The system controls after it stay in place. -->
        <div class="dock-group" role="group" aria-label="Agents, apps, projects, pinned chats and open windows" data-testid="workspace-dock-launcher">
          <HScrollFrame><div class="dock-group dock-left" data-testid="workspace-dock-left" bind:this={dockScroller} use:hscroll>
          {#each shownAgents as entry (entry.key)}{@render agentTile(entry)}{/each}
          {@render stack('agent')}
          {#if hasAgents && hasApps}<span class="dock-sep" aria-hidden="true"></span>{/if}
          {#each shownApps as entry (entry.key)}{@render appTile(entry)}{/each}
          {@render stack('app')}
          {#if (hasAgents || hasApps) && hasProjects}<span class="dock-sep" aria-hidden="true"></span>{/if}
          {#each shownProjects as entry (entry.key)}{@render projectTile(entry)}{/each}
          {@render stack('project')}
          {#if hasLeading && shownChats.length}<span class="dock-sep" aria-hidden="true"></span>{/if}
          {#if shownChats.length}
            <div class="dock-group" role="group" aria-label="Pinned chats" data-testid="workspace-dock-chats">
            {#each shownChats as entry (entry.key)}{@render chatTile(entry)}{/each}
            </div>
          {/if}
          {#if (hasLeading || shownChats.length) && rightWindows.length}<span class="dock-sep" aria-hidden="true"></span>{/if}
      <div
        bind:this={dockStrip}
        class="dock-group workspace-dock-strip"
        role="group"
        aria-label="Open windows"
        data-testid="workspace-dock-strip"
      >
        {#each overflow.visible as window (window.key)}{@render openItem(window)}{/each}
        {#if overflow.hidden.length}
          <Button
            variant={null}
            size={null}
            class="dock-it"
            data-dock-key="stack"
            data-dock-kind="stack"
            data-testid="workspace-dock-stack"
            data-urgent={overflow.urgent ? (overflow.urgent.error ? 'error' : overflow.urgent.attention ? 'attention' : overflow.urgent.active ? 'active' : overflow.urgent.background ? 'background' : 'unread') : undefined}
            aria-label={`${overflow.hidden.length} more windows`}
            aria-haspopup="menu"
            tabindex={tabIndexOf('stack')}
            onclick={(event) => (menu?.key === 'stack' ? closeMenu() : openMenu('stack', event.currentTarget as HTMLElement))}
            onpointerenter={() => hoverItem('stack')}
            onkeydown={(event) => itemKeydown(event, 'stack')}
          >
            <span class="dock-face dock-stack">
              <WorkspaceDockItem shape="task" name="" state={overflow.urgent} />
              <span class="dock-stack-count">+{overflow.hidden.length}</span>
            </span>
          </Button>
        {/if}
        {#if draggedKey && provisionalOrder}
          <span aria-hidden="true" class="workspace-dock-drop-indicator" data-insertion-index={drag?.insertionIndex} data-testid="workspace-dock-drop-indicator" style={dropIndicatorStyle()}></span>
        {/if}
      </div>
          </div>
          </HScrollFrame>
        </div>
      {/if}
      {#if project || hasScroll}<span class="dock-sep" aria-hidden="true"></span>{/if}
      <Button
        variant={null}
        size={null}
        class="dock-it"
        data-dock-key="dashboard"
        data-dock-kind="dashboard"
        aria-label={dashboardSnapshotActive ? 'Restore windows' : 'Show dashboard'}
        aria-pressed={dashboardSnapshotActive ? 'true' : 'false'}
        data-testid="workspace-dock-dashboard"
        disabled={!dashboardSnapshotActive && visibleWindowCount === 0}
        tabindex={tabIndexOf('dashboard')}
        onclick={toggleDashboard}
        onpointerenter={() => hoverItem('dashboard')}
        onkeydown={(event) => itemKeydown(event, 'dashboard')}
      >
        <span class="dock-face dock-ghost"><MonitorDown class="h-5 w-5" aria-hidden="true" /></span>
      </Button>
      {#if launcher?.newChat}
        <Button
          variant={null}
          size={null}
          class="dock-it dock-plus"
          data-dock-key="new"
          data-dock-kind="new"
          aria-label="New chat"
          data-testid="workspace-dock-new-chat"
          tabindex={tabIndexOf('new')}
          onclick={() => { labels.dismiss(); launcher?.newChat?.(); }}
          onpointerenter={() => hoverItem('new')}
          onkeydown={(event) => itemKeydown(event, 'new')}
        >
          <span class="dock-face dock-plus-face"><Plus class="h-4 w-4" aria-hidden="true" /></span>
        </Button>
      {/if}
      {/if}

      {#if label.mode === 'label' && label.key}
        <span
          class="dock-label"
          class:dock-label--slide={labelSlides}
          role="tooltip"
          data-testid="workspace-dock-label"
          data-dock-label-key={label.key}
          style={`transform:translate3d(${labelX}px,0,0) translateX(-50%)`}
        >{labelText(label.key)}{#if labelStatus(label.key)}<span class="dock-label-status" data-testid="workspace-dock-label-status">{labelStatus(label.key)}</span>{/if}</span>
      {:else if label.mode === 'preview' && labelWindow && labelPreview}
        <div
          class="dock-preview"
          class:dock-label--slide={labelSlides}
          role="tooltip"
          data-testid="workspace-dock-preview"
          data-dock-label-key={label.key}
          style={`transform:translate3d(${labelX}px,0,0) translateX(-50%)`}
        >
          <b class="dock-preview-title">{labelPreview.title}</b>
          <span class="dock-preview-meta">
            {#if labelPreview.agent}<AgentAvatar name={agentName(labelPreview.agent)} avatarUrl={labelPreview.agent.avatar_url ?? null} draggable={false} class="h-4 w-4 rounded-full" />{/if}
            {tileMeta(labelWindow, labelPreview)}
          </span>
          {#if labelPreview.progress}
            <span class="dock-preview-progress" aria-hidden="true"><i style={`transform:scaleX(${labelPreview.progress.done / labelPreview.progress.total})`}></i></span>
            <span class="dock-preview-meta tabular-nums">{labelPreview.progress.done} of {labelPreview.progress.total} steps{labelPreview.progress.step ? ` · now: ${labelPreview.progress.step}` : ''}</span>
          {/if}
        </div>
      {/if}

      {#if draggedKey && drag}
        <div use:portal aria-hidden="true" class="workspace-dock-drag-ghost" data-testid="workspace-dock-drag-ghost" style={ghostStyle()}>
          <span class="truncate px-2 text-xs leading-4 text-foreground">{drag.title}</span>
        </div>
      {/if}
    </nav>
  </div>
  <span aria-live="polite" class="sr-only" data-testid="workspace-dock-announcement">{announcement}</span>

  <!-- The menu and the All panel live on the body: the workspace layer above passes no pointer events. -->
  {#if menu}
  <div use:portal class="contents" data-blocking-overlay>
  <AnchoredPanel open={menu !== null} label={menu ? labelText(menu.key) : ''} width={220} onClose={closeMenu}
    anchor={() => menu ? [menu.anchor.getBoundingClientRect()] : []}
    trigger={() => (menu?.key === 'stack' ? menu.anchor : null)} returnFocus={() => dockFocusTarget(menuInvoker)}>
    {#snippet header()}<p class="dock-menu-title">{menu ? labelText(menu.key) : ''}</p>{/snippet}
    <div role="menu" tabindex="-1" aria-label={menu ? labelText(menu.key) : ''} class="dock-menu" data-testid="workspace-dock-menu" onkeydown={menuKeys}>
      {#each menuEntries as entry (entry.id)}
        <Button
          variant={null}
          size={null}
          role={entry.checked === undefined ? 'menuitem' : 'menuitemcheckbox'}
          aria-checked={entry.checked === undefined ? undefined : entry.checked}
          class={`dock-menu-entry ${entry.danger ? 'dock-menu-entry--danger' : ''}`}
          data-dock-menu={entry.id}
           disabled={entry.disabled}
           onclick={() => runMenuEntry(entry)}
           oncontextmenu={(event) => stackRowMenu(event, entry)}
           onkeydown={(event) => { if ((event.shiftKey && event.key === 'F10') || event.key === 'ContextMenu') stackRowMenu(event, entry); }}
         >
          <span class="min-w-0 flex-1 truncate text-left">{entry.label}</span>
          {#if entry.checked}<Pin class="h-3.5 w-3.5 text-accent" aria-hidden="true" />{/if}
        </Button>
      {/each}
    </div>
  </AnchoredPanel>
  </div>
  {/if}

  {#if launcher && stackOpen}
    {@const kind = stackOpen}
    {@const noun = KIND_NOUN[kind]}
    {@const withSearch = stackSource.length >= STACK_SEARCH_FROM || stackQuery.trim() !== ''}
    {#if stackButton}
    <DockFan anchor={stackButton} label={`More ${noun}`} testId="workspace-dock-more-fan" onClose={() => { stackOpen = null; dockFocusTarget(`more:${kind}`)?.focus({ preventScroll: true }); }}>
      <div class="dock-more-panel" data-testid="workspace-dock-more-panel" data-kind={stackOpen}>
        {#if withSearch}
          <label class="dock-more-search">
            <Search class="h-4 w-4 shrink-0" aria-hidden="true" />
            <input bind:value={stackQuery} type="search" placeholder={`Search ${noun}`} aria-label={`Search ${noun}`} data-testid="workspace-dock-more-search" />
          </label>
        {/if}
        <ul class="dock-more-list">
          {#each stackRows as row, index (row.key)}
            {@const pinned = pins.includes(row.key)}
            <li class="dock-more-row" data-fan-item style={`--k:${Math.min(8, stackRows.length - 1 - index)}`} data-testid={`workspace-dock-more-row-${row.key}`} data-pinned={pinned ? 'true' : 'false'}>
              <Button variant={null} size={null} class="dock-more-open" onclick={() => { stackOpen = null; if (row.agent) activateAgent(row.agent); else if (row.app) activateApp(row.app); else if (row.project) activateProject(row.project); }}>
                {#if row.agent}
                  <AgentAvatar name={row.name} avatarUrl={row.agent.agent.avatar_url ?? null} draggable={false} class="h-7 w-7 rounded-full" />
                {:else if row.app}
                  <AppIcon app={row.app.app.app} src={row.app.app.icon_url} class="h-7 w-7" />
                {:else if row.project}
                  <ProjectAvatar name={row.name} avatarUrl={row.project.project.avatar_url} icon={row.project.project.metadata?.icon} color={row.project.project.color ?? null} class="h-7 w-7" />
                {/if}
                <span class="min-w-0 flex-1 truncate text-left">{row.name}</span>
              </Button>
              <Button
                variant={null}
                size={null}
                class={`dock-more-pin ${pinned ? 'dock-more-pin--on' : ''}`}
                aria-pressed={pinned}
                aria-label={pinned ? `Remove ${row.name} from Dock` : `Keep ${row.name} in Dock`}
                data-testid={`workspace-dock-more-pin-${row.key}`}
                onclick={() => { if (!pinned && !stackTouched.includes(row.key)) stackTouched = [...stackTouched, row.key]; setPinned(row.key, !pinned); }}
              ><Pin class="h-4 w-4" aria-hidden="true" /></Button>
            </li>
          {:else}
            <li class="px-2 py-3 text-sm text-muted">Nothing matches.</li>
          {/each}
        </ul>
      </div>
    </DockFan>
    {/if}
  {/if}
{/if}

<style>
  /* An opaque surface, no backdrop blur: the dock stays cheap to composite over moving windows. */
  .workspace-dock {
    gap: 8px; padding: 8px 12px 11px; border-radius: 20px; user-select: none;
    background: rgb(var(--color-chrome));
    border: 1px solid rgb(var(--color-control-border) / 0.55);
    box-shadow: var(--shadow-overlay);
  }
  .dock-group { display: flex; min-width: 0; align-items: center; gap: 8px; }
  /* Desktop: tiles sit a macOS-Dock-like distance apart. The gap is wider than two badges' overhang (6 px each), so a count or avatar badge never touches its neighbour; a separator takes 2 px of margin on top of it. Keep in step with DOCK_GAP and DOCK_SEPARATOR in dashboard/dock.ts. */
  .workspace-dock[data-variant='desktop'], .workspace-dock[data-variant='desktop'] .dock-group { gap: 14px; }
  .workspace-dock[data-variant='desktop'] .dock-sep { margin: 0 2px; }
  /* The phone's two renderings of the same tiles: the drawer's rows and the bar's slots. Tiles carry a label. */
  .workspace-dock:not([data-variant='desktop']) { width: 100%; padding: 0; border: 0; border-radius: 0; background: none; box-shadow: none; }
  .workspace-dock[data-variant='rows'] { flex-direction: column; align-items: stretch; gap: 16px; }
  .workspace-dock[data-variant='rows'] .dock-left { max-width: none; }
  .dock-section-title { padding: 0 2px 2px; font-size: 12px; font-weight: 600; color: rgb(var(--color-secondary)); }
  .dock-bar { display: flex; width: 100%; min-height: 52px; align-items: stretch; }
  .dock-bar :global(.dock-bar-frame) { flex: 1; min-width: 0; }
  .workspace-dock :global(.dock-new) { display: flex; align-items: center; justify-content: center; gap: 6px; min-height: 44px; border-radius: 12px; font-size: 15px; font-weight: 600; background: rgb(var(--color-accent) / 0.14); color: rgb(var(--color-accent)); }
  .workspace-dock :global(.dock-new:active) { background: rgb(var(--color-accent) / 0.24); }
  /* The slots keep one width and the row scrolls; the bar's own touch-action leaves the sideways pan to it. */
  .dock-bar-slots { display: flex; align-items: center; }
  .dock-bar-slots > :global(*) { flex: none; }
  .dock-bar-slots > :global(.workspace-dock-item), .dock-bar-slots > :global(.dock-it) { width: 64px; display: flex; justify-content: center; }
  .dock-bar :global(.dock-end) { flex: none; width: 44px; min-height: 44px; display: grid; place-items: center; border-radius: 12px; color: rgb(var(--color-secondary)); }
  .dock-bar :global(.dock-end:active) { color: rgb(var(--color-foreground)); }
  /* Open, the chevrons point down: the same control closes what it opened. */
  .dock-bar :global(.dock-all-chevrons) { transition: transform 280ms cubic-bezier(0.32, 0.72, 0, 1); }
  .dock-bar :global(.dock-all[data-open='true'] .dock-all-chevrons) { transform: rotate(180deg); }
  @media (prefers-reduced-motion: reduce) { .dock-bar :global(.dock-all-chevrons) { transition: none; } }
  /* Every icon sits in the same height, so the labels under a round avatar and a square tile line up. */
  .workspace-dock:not([data-variant='desktop']) .dock-face { min-height: 52px; }
  /* The count badge hangs below its stack's faces: keep it clear of the label. */
  .workspace-dock:not([data-variant='desktop']) .dock-pile { margin-bottom: 6px; }
  .workspace-dock:not([data-variant='desktop']) :global(.dock-it) { width: auto; min-width: 64px; height: auto; display: flex; flex-direction: column; align-items: center; gap: 3px; padding: 4px 2px; }
  .dock-bar-slots > .dock-bar-empty { width: auto; padding: 0 8px; font-size: 12px; color: rgb(var(--color-muted)); }
  .workspace-dock[data-variant='bar'] :global(.dock-it) { min-width: 0; width: 64px; max-width: 100%; }
  .workspace-dock[data-variant='rows'] :global(.dock-it) { width: 84px; min-width: 0; }
  .workspace-dock:not([data-variant='desktop']) .workspace-dock-item :global(.dock-it) { touch-action: manipulation; }
  .dock-cap { width: 100%; min-width: 0; max-width: 100%; text-align: center; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 10.5px; line-height: 1.1; color: rgb(var(--color-muted)); }
  .workspace-dock :global(.dock-it[data-current='true'] .dock-cap) { color: rgb(var(--color-accent)); font-weight: 600; }
  /* The padding keeps the hover lift and the open-window dots inside the scroller. */
  .dock-left { padding: 6px 0 8px; margin: -6px 0 -8px; }
  /* On the desktop the row is one scroller, so the badges and counts that hang past its tiles sit inside it and do not make it scroll. */
  .workspace-dock[data-variant='desktop'] .dock-left { padding-inline: 6px; margin-inline: -6px; }
  /* Nothing in the scrolling row shrinks: what does not fit scrolls, as one. */
  .dock-left > :global(*) { flex: none; }
  .workspace-dock-strip { position: relative; }
  .workspace-dock-strip:empty { display: none; }
  .dock-sep { width: 1px; height: 36px; flex: none; margin: 0 4px; background: rgb(var(--color-foreground) / 0.16); }
  /* The tiles are Button roots, which this component's scoped styles do not reach. */
  .workspace-dock :global(.dock-it) {
    position: relative; display: grid; place-items: center; width: 44px; height: 44px; flex: none;
    border-radius: 12px; outline: none; touch-action: manipulation; transition: none;
  }
  .workspace-dock-item :global(.dock-it) { touch-action: none; }
  .workspace-dock :global(.dock-it:focus-visible) { box-shadow: 0 0 0 2px rgb(var(--color-canvas)), 0 0 0 4px rgb(var(--color-accent)); }
  .workspace-dock :global(.dock-it:disabled) { cursor: not-allowed; opacity: 0.45; }
  .dock-face { display: grid; place-items: center; transition: transform 120ms ease; }
  .workspace-dock :global(.dock-it:not(:disabled):hover .dock-face) { transform: translateY(-3px); }
  .workspace-dock-item[data-minimized='true'] .dock-face { opacity: 0.7; }
  /* The bar's pinned chats carry a small pin at the top corner of the tile. */
  .dock-pinned {
    position: absolute; top: 2px; right: 8px; z-index: 1; display: grid; place-items: center; width: 16px; height: 16px;
    border-radius: 50%; color: rgb(var(--color-secondary)); background: rgb(var(--color-chrome)); box-shadow: 0 0 0 1px rgb(var(--color-separator));
  }
  .dock-ind {
    position: absolute; bottom: -8px; left: calc(50% - 2px); width: 4px; height: 4px; border-radius: 50%;
    background: rgb(var(--color-foreground) / 0.55);
  }
  .dock-ind--focus { left: calc(50% - 7px); width: 14px; border-radius: 2px; background: rgb(var(--color-accent)); }
  /* A kind's stack: its hidden items as overlapping faces, the most recent in front. */
  .dock-pile { position: relative; width: 44px; height: 44px; }
  .dock-pile-face {
    position: absolute; width: 30px; height: 30px; overflow: hidden; border-radius: 10px;
    left: calc(14px - var(--i) * 7px); top: calc(14px - var(--i) * 7px); z-index: calc(3 - var(--i));
    box-shadow: 0 0 0 2px rgb(var(--color-chrome)); background: rgb(var(--color-surface));
  }
  .dock-pile-count {
    position: absolute; right: -4px; bottom: -4px; z-index: 4; min-width: 17px; height: 17px; padding: 0 4px;
    border-radius: 9px; font-size: 11px; font-weight: 600; line-height: 17px; text-align: center;
    background: rgb(var(--color-elevated)); color: rgb(var(--color-foreground));
    box-shadow: 0 0 0 2px rgb(var(--color-chrome));
  }
  /* The drop line of a left-group drag. */
  .workspace-dock :global([data-drop='before']) { box-shadow: -3px 0 0 0 rgb(var(--color-accent)); }
  .workspace-dock :global([data-drop='after']) { box-shadow: 3px 0 0 0 rgb(var(--color-accent)); }
  .workspace-dock :global(.dock-plus) { width: 28px; height: 28px; margin-left: -2px; }
  .dock-plus-face { width: 26px; height: 26px; border-radius: 50%; color: rgb(var(--color-muted)); }
  .workspace-dock :global(.dock-plus:hover .dock-plus-face) { color: rgb(var(--color-foreground)); background: rgb(var(--color-surface-hover)); }
  .dock-ghost { width: 40px; height: 40px; border-radius: 11px; color: rgb(var(--color-secondary)); }
  .dock-stack { position: relative; isolation: isolate; }
  .dock-stack::before, .dock-stack::after {
    content: ''; position: absolute; inset: 0; border-radius: 12px; z-index: -1;
    border: 1px solid rgb(var(--color-control-border) / 0.5); background: rgb(var(--color-surface));
    transform: translate(3px, -3px);
  }
  .dock-stack::after { transform: translate(6px, -6px); z-index: -2; }
  .dock-stack :global([data-dock-shape] > svg) { visibility: hidden; }
  .dock-stack-count {
    position: absolute; inset: 0; display: grid; place-items: center; font-size: 0.9rem; font-weight: 600;
    color: rgb(var(--color-secondary));
  }
  .dock-label, .dock-preview {
    position: absolute; left: 0; bottom: calc(100% + 10px); z-index: 2; pointer-events: none;
    background: rgb(var(--color-elevated)); border: 1px solid rgb(var(--color-control-border) / 0.6);
  }
  .dock-label {
    max-width: 280px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; border-radius: 7px; padding: 4px 9px;
    font-size: 12px; line-height: 16px; color: rgb(var(--color-foreground)); box-shadow: var(--shadow-overlay);
  }
  .dock-label-status { display: block; overflow: hidden; text-overflow: ellipsis; color: rgb(var(--color-secondary)); }
  .dock-label--slide { transition: transform 120ms ease; }
  .dock-preview {
    display: flex; width: 320px; flex-direction: column; gap: 6px; padding: 11px 14px 13px; border-radius: 14px;
    box-shadow: var(--shadow-overlay); font-size: 12px; color: rgb(var(--color-secondary));
  }
  .dock-preview-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 13px; font-weight: 600; color: rgb(var(--color-foreground)); }
  .dock-preview-meta { display: flex; align-items: center; gap: 6px; }
  .dock-preview-progress { height: 6px; overflow: hidden; border-radius: 3px; background: rgb(var(--color-success) / 0.18); }
  .dock-preview-progress i { display: block; height: 100%; background: rgb(var(--color-success)); transform-origin: left; }
  .dock-menu-title { margin: 0; font-weight: 600; overflow-wrap: anywhere; }
  .dock-menu { display: flex; flex-direction: column; margin: -0.25rem; outline: none; }
  .dock-menu :global(.dock-menu-entry) {
    display: flex; min-height: 36px; justify-content: flex-start; align-items: center; gap: 10px; padding: 0 10px; border-radius: 8px;
    font-size: 0.875rem; font-weight: 400;
  }
  .dock-menu :global(.dock-menu-entry:hover:not(:disabled)), .dock-menu :global(.dock-menu-entry:focus-visible) { background: rgb(var(--color-surface-hover)); outline: none; box-shadow: none; }
  .dock-menu :global(.dock-menu-entry:disabled) { opacity: 0.45; cursor: not-allowed; }
  .dock-menu :global(.dock-menu-entry--danger) { color: rgb(var(--color-danger)); }
  /* A stack's fan: each item is its own pill rising out of the stack (DockFan animates them). */
  .dock-more-panel { display: flex; flex-direction: column; gap: 4px; }
  .dock-more-search {
    display: flex; height: 36px; align-items: center; gap: 8px; padding: 0 12px; border-radius: 12px;
    background: rgb(var(--color-elevated)); border: 1px solid rgb(var(--color-separator)); color: rgb(var(--color-muted));
  }
  .dock-more-search input { min-width: 0; flex: 1; background: transparent; color: rgb(var(--color-foreground)); font-size: 0.875rem; outline: none; }
  .dock-more-list { display: flex; flex-direction: column; gap: 4px; }
  .dock-more-row { display: flex; min-height: 44px; align-items: center; gap: 4px; padding: 0 4px; border-radius: 10px; }
  .dock-more-row :global(.dock-more-open) {
    display: flex; min-height: 44px; min-width: 0; flex: 1; justify-content: flex-start; align-items: center; gap: 10px; padding: 0 8px;
    border-radius: 8px; font-size: 0.875rem; font-weight: 400;
  }
  .dock-more-row :global(.dock-more-pin) { display: grid; width: 32px; height: 32px; place-items: center; border-radius: 8px; color: rgb(var(--color-muted)); }
  .dock-more-row :global(.dock-more-open:hover), .dock-more-row :global(.dock-more-open:focus-visible),
  .dock-more-row :global(.dock-more-pin:hover), .dock-more-row :global(.dock-more-pin:focus-visible) { background: rgb(var(--color-surface-hover)); outline: none; box-shadow: none; }
  .dock-more-row :global(.dock-more-pin--on) { color: rgb(var(--color-accent)); }
  /* Nothing animates while the page is hidden. */
  .workspace-dock[data-paused='true'] :global(*) { animation-play-state: paused !important; }

  .workspace-dock-item {
    transform: translate3d(0, 0, 0);
    transition: transform 180ms cubic-bezier(0.2, 0.8, 0.2, 1), opacity 120ms ease;
  }
  .workspace-dock[data-keyboard-flip='true'] .workspace-dock-item { transition: none; }
  .workspace-dock-item--placeholder { opacity: 0.35; }
  .workspace-dock-drop-indicator {
    position: absolute; top: 4px; bottom: 4px; width: 3px; border-radius: 9999px;
    background: rgb(var(--color-accent)); pointer-events: none;
  }
  .workspace-dock-drag-ghost {
    position: fixed; z-index: 80; display: flex; align-items: center; overflow: hidden; pointer-events: none;
    border: 1px solid rgb(var(--color-accent) / 0.9); border-radius: 12px; background: rgb(var(--color-elevated) / 0.98);
    box-shadow: var(--shadow-overlay), 0 0 0 2px rgb(var(--color-accent) / 0.35); cursor: grabbing; opacity: 0.94;
  }
  @media (prefers-reduced-motion: reduce) {
    .dock-face, .workspace-dock-item, .dock-label--slide { transition: none; }
    .workspace-dock :global(.dock-it:not(:disabled):hover .dock-face) { transform: none; }
  }
</style>
