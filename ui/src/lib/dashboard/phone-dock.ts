import { writable } from 'svelte/store';

import type { Agent, Conversation, DeliverableIcon, PackageConfigurationSummary, TaskBoardItem } from '$lib/types/api';
import { DOCK_CAPS, type DockLauncher } from './dock';
import { dockAgentEntry, dockAppEntries } from './dock-entries';
import type { RecentItem } from './recent-items';
import { appLaunchHref } from '$lib/packages';
import { openQuickChat } from '$lib/chat/quick-chat';
import { workspaceLinkTarget, type DashboardLaunchInput } from './launcher';
import {
  isDocumentKind, workspaceKey, type WorkspaceAdmission, type WorkspaceEntityKind, type WorkspaceManager, type WorkspaceWindowState,
} from './workspace';

/**
 * What the phone's dock bar draws: the dashboard's own dock model, published while the dashboard is
 * mounted and kept for the pages opened from it, so every page shows the same bar. The bar renders it
 * with `WorkspaceDock`; the dashboard owns the data and the open hooks.
 */
export interface PhoneDockModel {
  manager: WorkspaceManager;
  /** The dashboard is on screen and runs `manager`; on any other page the bar runs a manager of its own. */
  active: boolean;
  /** The project whose dock this is, as on a desktop project dashboard; null for the main dashboard. Its open items are kept per scope. */
  scope: string | null;
  agents: Agent[];
  conversations: Conversation[];
  tasks: TaskBoardItem[];
  launcher: DockLauncher;
  /** A phone has no windows: an open item opens as its page. */
  openWindow(window: WorkspaceWindowState): void;
}

export const phoneDock = writable<PhoneDockModel | null>(null);
/** The project dashboard's dock model while one is on screen: the bar uses it in place of `phoneDock` inside that project. */
export const phoneProjectDock = writable<PhoneDockModel | null>(null);

/**
 * Whether the page on screen has the phone's dock bar under it (a page of the dashboard's context on a phone). The bar
 * owns it; a document page reads it to show its reader above the bar, never over it, with the bar's Close as its ×.
 */
export const phoneDockPage = writable(false);

/** What the document page on screen read about its document: the bar's open item for the page takes its title, icon and app. */
export interface PhonePageDocument {
  pathname: string;
  title: string;
  icon: DeliverableIcon | null;
  appConfigurationId: string | null;
}
export const phonePageDocument = writable<PhonePageDocument | null>(null);

const ITEM_ROUTE = /^\/(chat|tasks|schedules|d|library)\//;
/**
 * The project a page belongs to, as on a desktop: its dashboard, and the items opened from it, keep the project's dock
 * and its own set of open items. Any other page is the main dashboard's.
 */
export function phoneDockScope(pathname: string, current: string | null): string | null {
  const project = /^\/projects\/([^/]+)/.exec(pathname);
  if (project) return decodeURIComponent(project[1]);
  return ITEM_ROUTE.test(pathname) ? current : null;
}

/**
 * The dock of a page the dashboard never mounted (a cold load straight into a page): the person's apps, from the list the
 * Apps launcher reads, so an app's document shows as the app and the drawer offers the apps. Everything else needs the
 * dashboard's data and is absent here.
 */
export function appsLauncher(
  apps: readonly PackageConfigurationSummary[],
  recent: readonly RecentItem[],
  pins: string[],
  actions: Pick<DockLauncher, 'setPinned' | 'movePin'> & { navigate(href: string): void; openAgent(agent: Agent): void },
  /** The main assistant, which the bar shows without the dashboard's data. */
  main: Agent | null = null,
): DockLauncher {
  const lead = main && dockAgentEntry({ agent: main, directActivity: 0, chats: [], topics: [], work: [], openConversationIds: [] }, Date.now());
  return {
    agents: lead ? [lead] : [], lead: lead?.key, apps: dockAppEntries(apps, recent, Date.now()), projects: [], chats: [], pins, caps: DOCK_CAPS.desktop,
    openAgent: actions.openAgent, newTopicChat: () => undefined, showRunningWork: () => undefined, openProject: () => undefined,
    openApp: (app) => actions.navigate(appLaunchHref(app)),
    openChat: (conversation) => actions.navigate(`/chat/${encodeURIComponent(conversation.conversation_id)}`),
    setPinned: actions.setPinned, movePin: actions.movePin,
    newChat: () => openQuickChat(),
  };
}

/** Where an open item's page is: an app's document opens as the app (its launch address), anything else at its own address. */
export function phoneWindowHref(window: WorkspaceWindowState, launcher: DockLauncher | null): string {
  const app = launcher?.apps.find((entry) => entry.app.id === window.appConfigurationId || entry.app.entry?.id === window.entityId);
  return app && (window.kind === 'artifact' || window.kind === 'deliverable') ? appLaunchHref(app.app) : window.canonicalHref;
}

/** The page a phone opens for what the desktop opens as a window: one address per kind, the dock bar's open items follow it. */
export function phoneItemHref(kind: DashboardLaunchInput['kind'], id: string): string {
  const route = kind === 'conversation' ? 'chat' : kind === 'task' ? 'tasks' : kind === 'schedule' ? 'schedules' : kind === 'shared' ? 'library/shared' : 'd';
  return `/${route}/${encodeURIComponent(id)}`;
}

const KIND_TITLES: Record<string, string> = { conversation: 'Conversation', task: 'Task', schedule: 'Schedule', artifact: 'Document', deliverable: 'Document', shared: 'Shared document' };

/**
 * On a phone the page on screen is the open item: opening a chat, task, schedule or document page joins the open
 * set and becomes its most recent item, as opening a window does on a larger screen. `current` says whether the
 * navigation that showed the page still stands: a superseded one adds nothing, and a full set makes room only in the
 * step that adds the page.
 */
export async function openPageItem(
  manager: WorkspaceManager, url: URL, model: PhoneDockModel | null, current: () => boolean = () => true,
): Promise<void> {
  const target = workspaceLinkTarget(url);
  if (!target) return;
  const kind: WorkspaceEntityKind = target.kind;
  const conversation = kind === 'conversation' ? model?.conversations.find((item) => item.conversation_id === target.id) : undefined;
  const task = kind === 'task' ? model?.tasks.find((item) => item.task_id === target.id) : undefined;
  const input = {
    kind,
    entityId: target.id,
    title: conversation?.title || task?.title || KIND_TITLES[kind],
    status: isDocumentKind(kind) ? null : conversation?.status ?? task?.status ?? null,
    agentId: conversation?.agent_id ?? task?.agent_id ?? null,
    canonicalHref: url.pathname,
  };
  // A phone shows one window: the others rest minimized. The item itself
  // (a chat can be its agent's window) is never closed and reopened, which would lose the layout a larger screen saved.
  const key = workspaceKey(kind, target.id);
  const isItem = (window: WorkspaceWindowState) => window.key === key || (kind === 'conversation' && window.resolvedConversationId === target.id);
  const stepBack = () => { for (const window of manager.snapshot()) if (!window.minimized && !isItem(window)) manager.minimize(window.key); };
  // A full set makes room with the least recent other item this bar shows, chosen by the set's owner when it adds
  // the page (a kept chat for the kept chats).
  const admission: WorkspaceAdmission = {
    current,
    makeRoom: (windows) => {
      const shown = new Map(manager.snapshot().map((window) => [window.key, window]));
      return windows.map((window) => shown.get(window.key)).filter((window): window is WorkspaceWindowState => !!window && !isItem(window))
        .sort((a, b) => a.zOrder - b.zOrder)[0]?.key ?? null;
    },
  };
  if (!current()) return;
  stepBack();
  const result = await manager.requestOpen(input, admission);
  if ((result.status === 'opened' || result.status === 'focused') && current()) manager.focus(result.key);
}
