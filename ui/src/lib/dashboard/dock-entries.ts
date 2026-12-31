/**
 * The dock's agent and app entries, built the same way for the main dashboard and a project dashboard;
 * each passes only the conversations and work of its own scope.
 */
import { conversationActivityState } from '$lib/conversation-activity';
import {
  agentLastActivity,
  appLastActivity,
  dockAgentKey,
  dockChatKey,
  dockChatPinIds,
  dockAppKey,
  dockProjectKey,
  isAgentMainChat,
  type DockAgentEntry,
  type DockAppEntry,
  type DockChatEntry,
  type DockProjectChip,
  type DockProjectEntry,
} from '$lib/dashboard/dock';
import { aggregatePinnedActivity, pinnedMessageActivityAt } from '$lib/dashboard/pinned-dock';
import type { RecentItem } from '$lib/dashboard/recent-items';
import { backgroundWorkItemIsRunning } from '$lib/ongoing-work';
import type { ListedProject } from '$lib/projects/shared';
import type { Agent, BackgroundWorkItem, Conversation, PackageConfigurationSummary } from '$lib/types/api';

/** What a project dashboard gives its dock: only this project's agents, apps and chats. */
export interface ProjectDockInput {
  project: DockProjectChip;
  agents: Agent[];
  conversations: Conversation[];
  waiting: Conversation[];
  apps: PackageConfigurationSummary[];
  openAgent: (agent: Agent) => void;
  newTopicChat: (agent: Agent) => void;
  /** The dock's quick new chat in this project; absent for a viewer, who cannot start chats. */
  newChat?: () => void;
}

/**
 * One agent's tile. The tile is the agent's main chat, so all it shows (running ring, approval, failure,
 * unread) follows `chats` (the chat the tile opens) only. The agent's `topics` count for its last activity,
 * which orders the tiles; their state shows on their own rows, tiles and windows. `directActivity` is the
 * main chat's last message (0 where the scope has none), `work` the background work of the scope.
 */
export function dockAgentEntry(
  input: {
    agent: Agent;
    directActivity: number;
    chats: readonly Conversation[];
    topics: readonly Conversation[];
    work: BackgroundWorkItem[];
    openConversationIds: readonly string[];
  },
  now: number,
): DockAgentEntry {
  const agentId = input.agent.agent_id;
  const running = input.work.filter((item) => item.agent_id === agentId && backgroundWorkItemIsRunning(item));
  const stateOf = (conversation: Conversation) => conversationActivityState(conversation, {
    open: input.openConversationIds.includes(conversation.conversation_id),
    backgroundWork: input.work,
  });
  const topicStates = input.topics.map(stateOf);
  const state = aggregatePinnedActivity(input.chats.map(stateOf));
  const topicsRunning = running.length > 0 || topicStates.some((topic) => topic.active || topic.background);
  return {
    key: dockAgentKey(agentId),
    agent: input.agent,
    state,
    lastActivity: agentLastActivity({
      directChat: input.directActivity,
      topicChats: input.topics.map(pinnedMessageActivityAt),
      busy: state.active || state.background || topicsRunning,
      waiting: [state, ...topicStates].some((chat) => chat.attention || chat.error),
    }, now),
    mainConversationId: input.chats[0]?.conversation_id ?? null,
    runningWorkConversationId: running[0]?.controller_conversation_id ?? null,
  };
}

/**
 * The kept chats of a dock, in pin order. A chat shows once its summary has loaded (one the person can no
 * longer read never loads); a project dashboard passes its project and shows only that project's chats.
 */
export function dockChatEntries(input: {
  pins: readonly string[];
  summaries: Readonly<Record<string, Conversation>>;
  agents: readonly Agent[];
  work: BackgroundWorkItem[];
  openConversationIds: readonly string[];
  projectId?: string;
}): DockChatEntry[] {
  return dockChatPinIds(input.pins).flatMap((id) => {
    const conversation = input.summaries[id];
    // A main chat pinned before it became its agent's tile stays out of the chats group.
    if (!conversation || isAgentMainChat(conversation)) return [];
    if (input.projectId !== undefined && conversation.project_id !== input.projectId) return [];
    return [{
      key: dockChatKey(id),
      conversation,
      agent: input.agents.find((agent) => agent.agent_id === conversation.agent_id) ?? null,
      state: conversationActivityState(conversation, {
        open: input.openConversationIds.includes(id),
        backgroundWork: input.work,
      }),
    }];
  });
}

/** Whether a dock pin change was saved; a failure goes to `report` and the dock learns it was not. */
export function dockChangeSaved(change: Promise<unknown>, report: (caught: unknown) => void): Promise<boolean> {
  return change.then(() => true, (caught) => {
    report(caught);
    return false;
  });
}

/**
 * The projects the main dock offers. The server lists them by last activity, newest first, and gives no
 * timestamp, so that order is the activity: the first project ranks highest.
 */
export function dockProjectEntries(projects: readonly ListedProject[]): DockProjectEntry[] {
  return projects
    .filter((project) => project.status === 'active')
    .map((project, index, active) => ({
      key: dockProjectKey(project.project_id),
      project,
      lastActivity: active.length - index,
    }));
}

/** The configured apps the dock offers, with their last activity on this device. */
export function dockAppEntries(
  apps: readonly PackageConfigurationSummary[],
  recent: readonly RecentItem[],
  now: number,
): DockAppEntry[] {
  const opened = new Map(recent.map((item) => [item.href, item.at]));
  return apps
    .filter((app) => app.app && app.status !== 'removed')
    .map((app) => ({
      key: dockAppKey(app.id),
      app,
      lastActivity: appLastActivity({
        lastOpened: Math.max(opened.get(`/apps/${app.id}`) ?? 0, app.entry ? opened.get(`/d/${app.entry.id}`) ?? 0 : 0),
        badge: app.badge,
        healthy: !app.health_status || app.health_status === 'ok',
      }, now),
    }));
}
