/**
 * Pure composition rules for the dashboard home ("/"): the greeting, Work in
 * flight, Recent conversations, the agents strip, Needs you and the Usage card.
 * Kept free of components so the ordering and filtering rules can be unit
 * tested directly.
 */

import { isWebContextType } from '$lib/chat/remote-agents';
import {
  dashboardConversationWaitingReason,
  isDashboardConversationActive,
  isDashboardTopicConversation,
  upcomingSchedules,
} from '$lib/dashboard/dashboard';
import { isSidebarConversationWaiting } from '$lib/conversation-sidebar';
import { backgroundWorkItemIsRunning } from '$lib/ongoing-work';
import { formatActivityTime } from '$lib/dashboard/activity-time';
import { rowNoticeKey } from '$lib/dashboard/notices';
import { ACTION_LINK } from '$lib/share-links';
import { canDisplayResource, type LibraryItem } from '$lib/library';
import { usageWindowName } from '$lib/provider-usage-windows';
import type {
  Agent,
  AgentDirectChat,
  AttentionActionSummary,
  BackgroundWorkItem,
  Conversation,
  DashboardIssue,
  InboxItem,
  LinkPreviewDocument,
  LinkPreviewItem,
  PackageConfigurationSummary,
  ProviderMonitor,
  Schedule,
  TaskBoard,
  TaskBoardItem,
  WorkItem,
  WorkItemState,
} from '$lib/types/api';

export const NEEDS_YOU_LIMIT = 3;
/** Conversations shown before "Show more", and how many each press adds. */
export const RECENT_CONVERSATIONS_LIMIT = 6;
/** A phone shows fewer first, so the sections below stay within reach. */
export const RECENT_CONVERSATIONS_LIMIT_PHONE = 5;
/** Rows the recent documents card shows; the Library has the rest. */
export const RECENT_DOCUMENTS_LIMIT = 6;
export const RECENT_CONVERSATIONS_PAGE = 10;
export const WORK_IN_FLIGHT_LIMIT = 6;

export function greeting(now: Date): string {
  const hour = now.getHours();
  if (hour >= 5 && hour < 12) return 'Good morning';
  if (hour >= 12 && hour < 18) return 'Good afternoon';
  if (hour >= 18 && hour < 23) return 'Good evening';
  return 'Good night';
}

/** The package whose status line the greeting shows: My Day, the app of the day. */
export const DAY_APP_PACKAGE_ID = 'cognis.my-day';

/** The greeting's second line: what the day app says about today, or null when it says nothing. */
export function dayStatusLine(apps: readonly PackageConfigurationSummary[]): string | null {
  const day = apps.find((app) => app.package_id === DAY_APP_PACKAGE_ID && app.status !== 'removed' && app.status_line);
  return day?.status_line?.text ?? null;
}

export interface FinishedToday {
  doneToday: number;
  /** The loaded page ended inside today, so more may exist. */
  doneTodayMore: boolean;
}

function sameLocalDay(left: number, right: number): boolean {
  const a = new Date(left);
  const b = new Date(right);
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

/** How many tasks finished today, from the board's finished column. */
export function finishedToday(board: TaskBoard | null | undefined, now = Date.now()): FinishedToday {
  const doneItems = board?.columns?.done?.items ?? [];
  const finished = doneItems.filter((item) => (
    item.status === 'completed' && item.completed_at
    && sameLocalDay(Date.parse(item.completed_at), now)
  ));
  const oldestLoaded = doneItems.length ? Math.min(...doneItems.map((item) => (
    item.completed_at ? Date.parse(item.completed_at) : Infinity
  ))) : Infinity;
  const hasMore = board?.columns?.done?.has_more ?? false;
  return {
    doneToday: finished.length,
    doneTodayMore: hasMore && Number.isFinite(oldestLoaded) && sameLocalDay(oldestLoaded, now),
  };
}

/**
 * The attention action a waiting task offers as a form (a credential, an approval): the board carries it.
 * Work items have inline actions for answers and approvals only; this keeps the rest actionable from the row.
 */
export function taskAttentionAction(task: TaskBoardItem | undefined): AttentionActionSummary | null {
  return (task?.attention_actions ?? []).find((action) => (
    action.status === 'pending' && action.availability === 'actionable'
    && action.can_resolve === true && action.has_action_form === true
  )) ?? null;
}

/**
 * The states the dashboard's two lists read from the work store: what waits for the person, and
 * what is queued, running, paused (blocked) or recently failed. One read serves both.
 */
export const DASHBOARD_WORK_STATES: readonly WorkItemState[] = ['waiting_for_you', 'queued', 'running', 'paused', 'failed'];

function workTime(item: WorkItem): number {
  const parsed = Date.parse(item.updated_at ?? item.started_at ?? '');
  return Number.isFinite(parsed) ? parsed : 0;
}

/** Work that waits for the person (a question, a gate, an approval, a credential), newest first. */
export function waitingWork<T extends WorkItem>(items: readonly T[]): T[] {
  return items.filter((item) => item.state === 'waiting_for_you').sort((left, right) => workTime(right) - workTime(left));
}

/** Work a document's action button started: its origin anchor is `action:<name>` (docs/specs/work-items.md). */
export function isActionRunWork(item: WorkItem): boolean {
  return item.kind === 'task' && item.origin?.anchor?.startsWith('action:') === true;
}

/**
 * Where a document action run's person-facing surfaces open: the document (or app) it came from,
 * scrolled to its button. Never the run's task. `null` when the origin does not name an action.
 */
export function actionRunOpenUrl(item: Pick<WorkItem, 'origin' | 'action_run'>): string | null {
  if (item.action_run) {
    const { document_id, action, run_id } = item.action_run;
    return `/d/${encodeURIComponent(document_id)}?${new URLSearchParams({ action, run: run_id })}`;
  }
  const origin = item.origin;
  const name = origin?.anchor?.split(':')[1];
  if (!origin?.id || !name || !origin.anchor?.startsWith('action:')) return null;
  const base = origin.type === 'app' ? `/apps/${encodeURIComponent(origin.id)}` : `/d/${encodeURIComponent(origin.id)}`;
  return `${base}?action=${encodeURIComponent(name)}`;
}

/**
 * What Needs you lists as work: what waits for the person, and each failed document action run, once.
 * The server lists a failure only while it is recent and no later run of the same action replaced it,
 * so a retry that succeeds drops it from this list by itself. A failure its agent is on stays in Work.
 */
export function needsYouWork<T extends WorkItem>(items: readonly T[]): T[] {
  return items.filter((item) => item.state === 'waiting_for_you'
    || (item.state === 'failed' && isActionRunWork(item) && !item.agent_on_it))
    .sort((left, right) => workTime(right) - workTime(left));
}

export interface WorkInFlightItems<T extends WorkItem = WorkItem> {
  rows: T[];
  counts: Record<'paused' | 'failed' | 'running' | 'queued', number>;
}

const IN_FLIGHT_RANK: Record<string, number> = { paused: 0, failed: 1, running: 2, queued: 3 };

/**
 * What is queued, running, blocked or has just failed: paused and failed first, then running and
 * queued, newest first within each. Schedule fires are maintenance machinery and appear only when
 * they pause or fail. Which failures are recent enough is the server's rule (work-items spec).
 */
export function workInFlightItems<T extends WorkItem>(items: readonly T[]): WorkInFlightItems<T> {
  const rows = items.filter((item) => {
    // A failed action run is one entry in Needs you, not a second one here, unless its agent is on it.
    if (item.state === 'failed') return !isActionRunWork(item) || item.agent_on_it === true;
    if (item.state === 'paused') return true;
    if (item.state === 'running' || item.state === 'queued') return item.origin?.type !== 'schedule';
    return false;
  }).sort((left, right) => (IN_FLIGHT_RANK[left.state] - IN_FLIGHT_RANK[right.state]) || workTime(right) - workTime(left));
  const counts = { paused: 0, failed: 0, running: 0, queued: 0 };
  for (const row of rows) counts[row.state as keyof typeof counts] += 1;
  return { rows, counts };
}

/** The soonest enabled schedule, for the "next run in X min" line. */
export function nextScheduledRun(
  schedules: Schedule[] | null | undefined,
): { at: string; name: string } | null {
  const next = upcomingSchedules(schedules, 1)[0];
  return next?.next_fire_at ? { at: next.next_fire_at, name: next.name } : null;
}

export function formatNextRun(at: string, now = Date.now()): string {
  const minutes = Math.max(0, Math.round((Date.parse(at) - now) / 60_000));
  if (minutes < 1) return 'next run now';
  if (minutes < 60) return `next run in ${minutes} min`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `next run in ${hours} h`;
  return `next run in ${Math.round(hours / 24)} d`;
}

/** "3 done today · next run in 22 min"; null when there is nothing to say. */
export function workSummaryLine(finished: FinishedToday, next: { at: string } | null, now = Date.now()): string | null {
  const parts: string[] = [];
  if (finished.doneToday > 0) parts.push(`${finished.doneToday}${finished.doneTodayMore ? '+' : ''} done today`);
  if (next) parts.push(formatNextRun(next.at, now));
  return parts.length ? parts.join(' · ') : null;
}

/** Conversation kinds that never reach the dashboard's chat lists. */
const NON_HOME_KINDS = new Set([
  'channel', 'external', 'task_control', 'agent_work', 'managed_agent_conversation',
]);

/**
 * Web chats the home page loads: topics, project chats and the agents' direct
 * chats. Direct chats feed the agents strip and Needs you, never the recent list.
 */
export function isHomeConversation(conversation: Conversation): boolean {
  const context = conversation.context;
  if (!isWebContextType(context?.type)) return false;
  if (conversation.managed_agent) return false;
  if (conversation.root_controller_conversation_id) return false;
  if (conversation.conversation_state?.task) return false;
  const kind = String(context.platform_data?.kind ?? '').trim().toLowerCase();
  return !NON_HOME_KINDS.has(kind);
}

function messageTime(conversation: Conversation): number {
  const parsed = conversation.last_message_at ? Date.parse(conversation.last_message_at) : NaN;
  return Number.isFinite(parsed) ? parsed : 0;
}

/** A recently opened document, resolved to what a chip shows. */
export interface RecentDocument {
  /** One per document lineage: reopening a revision does not add another. */
  key: string;
  /** Epoch milliseconds of the latest open. */
  at: number;
  title: string;
  /** Where it goes; the dashboard turns it into a workspace window on desktop. */
  openHref: string;
  document: LinkPreviewDocument;
}

/**
 * The documents the recent links resolve to. Apps are left out, since the Apps strip always shows them,
 * and so is an app's own entry document. A link the reader may no longer open is dropped, and so is a file
 * the reader cannot display in a window.
 */
export function resolveRecentDocuments(
  recents: readonly { href: string; at: number }[],
  previews: ReadonlyMap<string, LinkPreviewItem>,
  apps: readonly PackageConfigurationSummary[],
): RecentDocument[] {
  const byKey = new Map<string, RecentDocument>();
  for (const recent of recents) {
    const preview = previews.get(recent.href);
    if (!preview?.available || !preview.open_href || preview.kind !== 'document' || !preview.document) continue;
    const { document } = preview;
    if (isDockAppDocument(document, apps) || !canDisplayResource(document)) continue;
    const entry: RecentDocument = {
      key: `document:${document.lineage_id}`, at: recent.at, title: document.title,
      openHref: preview.open_href, document,
    };
    const known = byKey.get(entry.key);
    if (!known || known.at < entry.at) byKey.set(entry.key, entry);
  }
  return [...byKey.values()].sort((left, right) => right.at - left.at);
}

/**
 * The documents and files most recently created or updated, newest first, as the Library lists them: one row per
 * document, none the Apps strip already shows, none the reader cannot display.
 */
export function recentlyUpdatedDocuments(items: readonly LibraryItem[], apps: readonly PackageConfigurationSummary[]): LibraryItem[] {
  const seen = new Set<string>();
  return items.filter((item) => {
    const key = item.lineage_id ?? `${item.kind}:${item.id}`;
    if (seen.has(key) || isDockAppDocument(item, apps) || !canDisplayResource(item)) return false;
    seen.add(key);
    return true;
  });
}

/** "Updated 10 min. ago · by Agent name": what happened to the document and who did it. */
export function documentByline(item: LibraryItem, userEmail: string | null | undefined, now = Date.now()): string {
  const when = formatActivityTime(item.updated_at, { now });
  const parts = [`${item.revision > 1 ? 'Updated' : 'Created'} ${when}`.trim()];
  if (item.origin === 'agent') parts.push(`by ${item.agent_name ?? 'an agent'}`);
  else if (item.origin === 'user' && userEmail && item.owner_email === userEmail) parts.push('by you');
  return parts.join(' · ');
}

export interface RecentConversationsInput {
  /** Every loaded conversation, any order. */
  conversations: readonly Conversation[];
  /** Chats the server reports as waiting for the person. */
  waiting: readonly Conversation[];
}

/**
 * Topic and project conversations by last activity, newest first, each once. The agents' direct chats
 * belong to the agents strip and are never listed. Waiting chats keep their place in time; their rows say so.
 */
export function recentConversations(input: RecentConversationsInput): Conversation[] {
  const seen = new Set<string>();
  const out: Conversation[] = [];
  for (const conversation of [...input.waiting, ...input.conversations]) {
    if (seen.has(conversation.conversation_id)) continue;
    if (!isDashboardTopicConversation(conversation) || conversation.status !== 'active') continue;
    seen.add(conversation.conversation_id);
    out.push(conversation);
  }
  return out.sort((left, right) => messageTime(right) - messageTime(left));
}

export interface ConversationRowState {
  /** Empty when there is nothing worth saying. */
  label: string;
  tone: 'attention' | 'running' | 'quiet';
}

/** The state shown on a recent-conversation row; only what matters to the person. */
export function conversationRowState(
  conversation: Conversation,
  backgroundWork: readonly BackgroundWorkItem[] = [],
): ConversationRowState {
  if (dashboardConversationWaitingReason(conversation) || backgroundWork.some((item) => (
    item.controller_conversation_id === conversation.conversation_id && item.status === 'waiting_for_you'
  ))) return { label: 'Waiting for you', tone: 'attention' };
  const workers = backgroundWork.filter((item) => (
    item.controller_conversation_id === conversation.conversation_id && backgroundWorkItemIsRunning(item)
  )).length;
  if (workers) return { label: `${workers} ${workers === 1 ? 'worker' : 'workers'} running`, tone: 'running' };
  if (isDashboardConversationActive(conversation)) return { label: 'Working', tone: 'running' };
  if (conversation.has_unread) return { label: 'Result ready', tone: 'attention' };
  return { label: '', tone: 'quiet' };
}

export interface AgentStripEntry {
  agent: Agent;
  /** The direct chat the avatar reports on: the one that wants the person most, else the newest. */
  conversation: Conversation | null;
  /** Epoch milliseconds of the newest message in the agent's direct chats; 0 when there is none. */
  lastActivity: number;
}

function wantsPerson(conversation: Conversation): number {
  if (dashboardConversationWaitingReason(conversation)) return 3;
  if (conversation.has_unread) return 2;
  return isDashboardConversationActive(conversation) ? 1 : 0;
}

/**
 * The person's primary agents by last activity, newest first (ties by name), each with the direct chat
 * its avatar reports on. The order follows the data only: nothing time-dependent enters it, so it holds
 * still until a message or a read changes something. Hidden, disabled, system and contact-only agents
 * are not offered.
 */
export function agentStripEntries(
  agents: readonly Agent[],
  directChats: readonly AgentDirectChat[],
  waiting: readonly Conversation[] = [],
): AgentStripEntry[] {
  const byAgent = new Map<string, Map<string, Conversation>>();
  const add = (agentId: string, conversation: Conversation) => {
    const chats = byAgent.get(agentId) ?? new Map<string, Conversation>();
    chats.set(conversation.conversation_id, conversation);
    byAgent.set(agentId, chats);
  };
  for (const chat of directChats) add(chat.agent.agent_id, chat.conversation);
  for (const conversation of waiting) {
    if (String(conversation.context?.platform_data?.kind ?? '') === 'agent_direct') add(conversation.agent_id, conversation);
  }
  const nameOf = (agent: Agent) => agent.display_name ?? agent.name;
  return agents
    .filter((agent) => agent.agent_type === 'primary' && !agent.hidden && !agent.disabled
      && !agent.is_system && !agent.is_contact_only)
    .map((agent): AgentStripEntry => {
      const chats = [...(byAgent.get(agent.agent_id)?.values() ?? [])];
      const conversation = chats.reduce<Conversation | null>((best, chat) => (
        !best || wantsPerson(chat) > wantsPerson(best)
          || (wantsPerson(chat) === wantsPerson(best) && messageTime(chat) > messageTime(best)) ? chat : best
      ), null);
      return { agent, conversation, lastActivity: Math.max(0, ...chats.map(messageTime)) };
    })
    .sort((left, right) => right.lastActivity - left.lastActivity || nameOf(left.agent).localeCompare(nameOf(right.agent)));
}

/**
 * The apps the Apps dock lists: configured apps that are not removed. Anything else the home page
 * shows about apps (Starred, Recently opened) leaves these out, so one app is never shown twice.
 */
export function dockApps(apps: readonly PackageConfigurationSummary[]): PackageConfigurationSummary[] {
  return apps.filter((app) => app.app && app.status !== 'removed');
}

/** Whether a document is the entry document of an app the Apps dock lists. */
export function isDockAppDocument(
  document: { id: string; lineage_id?: string | null; app_configuration_id?: string | null },
  apps: readonly PackageConfigurationSummary[],
): boolean {
  return dockApps(apps).some((app) => (
    (app.entry && (app.entry.id === document.id || app.entry.id === document.lineage_id))
    || (document.app_configuration_id != null && document.app_configuration_id === app.id)
  ));
}

export type NeedsYouRow =
  | { kind: 'work'; key: string; title: string; item: WorkItem }
  | { kind: 'conversation'; key: string; title: string; meta: Conversation; action: AttentionActionSummary }
  | { kind: 'issue'; key: string; title: string; issue: DashboardIssue }
  | { kind: 'notification'; key: string; title: string; item: InboxItem };

const SEVERITY_RANK: Record<string, number> = { critical: 0, warning: 1, info: 2 };

function quickConversationAction(conversation: Conversation): AttentionActionSummary | null {
  return (conversation.attention_actions ?? []).find((action) => (
    action.status === 'pending' && action.availability === 'actionable'
    && action.can_resolve === true && action.has_action_form === true
  )) ?? null;
}

/** The task or conversation a link opens (`/tasks/<id>`, `/chat/<id>`), as `task:<id>` or `chat:<id>`. */
function underlyingOfHref(href: string): string | null {
  const match = /^\/(tasks|chat)\/([^/?#]+)/.exec(href);
  return match ? `${match[1] === 'tasks' ? 'task' : 'chat'}:${decodeURIComponent(match[2])}` : null;
}

/**
 * Everything waiting for the person, in one list: waiting work first (the work store), then chats
 * with a pending answer, system issues by severity, then unread notifications. A chat row or a
 * notification that points at a task or conversation already listed as work is dropped, whatever
 * its row key: the work item is the one place that item waits.
 */
export function needsYouRows(input: {
  work: readonly WorkItem[];
  conversations: readonly Conversation[];
  issues: readonly DashboardIssue[];
  notifications: readonly InboxItem[];
  /**
   * Whether the person dismissed or snoozed the row under this notice key. Applied after the rows are
   * deduplicated, so a dismissed row never lets the notification or chat that points at the same item
   * take its place.
   */
  hidden?: (noticeKey: string) => boolean;
}): NeedsYouRow[] {
  const answers: Array<{ at: number; row: NeedsYouRow }> = [];
  const waiting = needsYouWork(input.work);
  // Dedupe by what the item is, not by row key: the task or conversation a waiting work item opens.
  const listed = new Set(waiting.flatMap((item) => [underlyingOfHref(item.open_url), item.id].filter((id): id is string => id != null)));
  for (const item of waiting) {
    answers.push({ at: workTime(item), row: { kind: 'work', key: `work:${item.id}`, title: item.title, item } });
  }
  for (const conversation of input.conversations) {
    const action = quickConversationAction(conversation);
    const covered = action != null && [
      `chat:${conversation.conversation_id}`, `chat:${action.source.conversation_id}`,
      action.source.task_id ? `task:${action.source.task_id}` : '',
    ].some((id) => listed.has(id));
    if (action && !covered) {
      answers.push({
        at: messageTime(conversation),
        row: { kind: 'conversation', key: `conversation:${conversation.conversation_id}`, title: conversation.title ?? 'Untitled conversation', meta: conversation, action },
      });
    }
  }
  answers.sort((left, right) => right.at - left.at);
  const issues = [...input.issues]
    .sort((left, right) => (SEVERITY_RANK[left.severity] ?? 3) - (SEVERITY_RANK[right.severity] ?? 3))
    .map((issue): NeedsYouRow => ({ kind: 'issue', key: `issue:${issue.id}`, title: issue.title, issue }));
  const notifications = input.notifications
    // A failed action's notification opens the document at its button; the work row is its place here
    // (when the failure still counts), so the notification stays in the bell only.
    // A resolved notice (a Doctor failure that passed since) no longer needs the person.
    .filter((item) => !item.read_at && !item.resolved_at && !listed.has(underlyingOfHref(item.href) ?? '') && !ACTION_LINK.test(item.href))
    .map((item): NeedsYouRow => ({ kind: 'notification', key: `notification:${item.notification_id}`, title: item.title, item }));
  const rows = [...answers.map((entry) => entry.row), ...issues, ...notifications];
  const seen = new Set<string>();
  return rows.filter((row) => {
    if (seen.has(row.key)) return false;
    seen.add(row.key);
    const key = needsYouNoticeKey(row);
    return !(key && input.hidden?.(key));
  });
}

/**
 * The key a row's dismissal or snooze is stored under; issues carry their own (server-listed) keys.
 * A row that waits names what it waits for (when it began waiting, or the pending request), so a new
 * question from the same task or chat is a new item and shows again; a failure is one run, one key.
 */
export function needsYouNoticeKey(row: NeedsYouRow): string | null {
  switch (row.kind) {
    case 'work': {
      const since = row.item.state === 'waiting_for_you' ? Date.parse(row.item.waiting?.since ?? '') : NaN;
      return rowNoticeKey('work', Number.isFinite(since) ? `${row.item.id}:${since}` : row.item.id);
    }
    case 'conversation': return rowNoticeKey('attention', `${row.meta.conversation_id}:${row.action.action_id}`);
    case 'notification': return rowNoticeKey('notification', row.item.notification_id);
    default: return null;
  }
}

export interface UsageLimit {
  key: string;
  provider: string;
  window: string;
  usedPercent: number;
  resetsAt: string | null;
}

export interface UsageProvider {
  id: string;
  name: string;
  /** Every reported window in the provider's own order (short window first). */
  windows: UsageLimit[];
  /** The most used window, the one that decides whether the provider is about to stop. */
  top: UsageLimit;
}

/**
 * Every provider with quota data, each with all its limit windows. Providers come most constrained
 * first. Per-minute header snapshots of a pay-as-you-go API are not a quota and are left out.
 */
export function usageProviders(monitors: readonly ProviderMonitor[]): UsageProvider[] {
  const providers: UsageProvider[] = [];
  for (const monitor of monitors) {
    const usage = monitor.usage;
    if (!usage?.ok || usage.source === 'anthropic_rate_limit_headers') continue;
    const name = monitor.display_name || monitor.provider_id;
    const windows: UsageLimit[] = [];
    const add = (id: string, label: string, window: { used_percent: number; resets_at?: string | null }) => {
      if (!Number.isFinite(window.used_percent)) return;
      windows.push({
        key: `${monitor.provider_id}:${id}`,
        provider: name,
        window: label,
        usedPercent: Math.min(100, Math.max(0, window.used_percent)),
        resetsAt: window.resets_at && Number.isFinite(Date.parse(window.resets_at)) ? window.resets_at : null,
      });
    };
    if (usage.primary) add('primary', usageWindowName(usage.primary, 'primary'), usage.primary);
    if (usage.secondary) add('secondary', usageWindowName(usage.secondary, 'secondary'), usage.secondary);
    usage.additional_rate_limits.forEach((limit, index) => {
      const label = limit.limit_name ?? limit.limit_id ?? 'Additional limit';
      const both = Boolean(limit.primary && limit.secondary);
      if (limit.primary) add(`additional-${index}-primary`, both ? `${label} · ${usageWindowName(limit.primary, 'primary')}` : label, limit.primary);
      if (limit.secondary) add(`additional-${index}-secondary`, `${label} · ${usageWindowName(limit.secondary, 'secondary')}`, limit.secondary);
    });
    if (!windows.length) continue;
    const top = windows.reduce((most, window) => (window.usedPercent > most.usedPercent ? window : most));
    providers.push({ id: monitor.provider_id, name, windows, top });
  }
  return providers.sort((left, right) => right.top.usedPercent - left.top.usedPercent || left.name.localeCompare(right.name));
}

/** "23:10" when it resets today, the weekday ("Fri") within the week, otherwise the date. */
export function formatResets(at: string, now = new Date(), locale?: string): string {
  const date = new Date(at);
  if (sameLocalDay(date.getTime(), now.getTime())) {
    return date.toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  }
  if (date.getTime() - now.getTime() < 6 * 86_400_000) return date.toLocaleDateString(locale, { weekday: 'short' });
  return date.toLocaleDateString(locale, { day: 'numeric', month: 'short' });
}
