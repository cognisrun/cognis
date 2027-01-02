import { settingsTabVisible, type SettingsTab } from '$lib/settings-navigation';
import { availableNavigationItems } from '$lib/navigation';
import { appLaunchHref } from '$lib/packages';
import type { DeliverableIcon, IncomingItem, PackageAppInfo, PackageConfigurationSummary } from '$lib/types/api';

export const entityKinds = ['agent', 'project', 'conversation', 'task', 'schedule', 'deliverable', 'artifact'] as const;
export type EntityKind = typeof entityKinds[number];
export const resultTypes = [...entityKinds, 'shared', 'app', 'page', 'action', 'setting'] as const;
export function isEntityKind(kind: PaletteItem['kind']): kind is EntityKind {
  return (entityKinds as readonly string[]).includes(kind);
}
export function isWindowKind(kind: PaletteItem['kind']): kind is Exclude<EntityKind, 'agent' | 'project'> | 'shared' {
  return ['conversation', 'task', 'schedule', 'artifact', 'deliverable', 'shared'].includes(kind);
}
export const typeLabels: Record<typeof resultTypes[number], string> = {
  conversation: 'Conversations', task: 'Tasks', schedule: 'Schedules',
  deliverable: 'Documents', artifact: 'Files', shared: 'From other instances', action: 'Actions', setting: 'Settings',
  agent: 'Main agents', project: 'Projects', page: 'App pages', app: 'Apps',
};
export interface PaletteItem {
  /** `shared`: a document of another instance, by the item it was shared as. */
  kind: EntityKind | 'shared' | 'setting' | 'action' | 'page' | 'app';
  id: string;
  title: string;
  project_id: string | null;
  agent_id: string | null;
  agent_name?: string | null;
  agent_avatar_url?: string | null;
  project_avatar_url?: string | null;
  project_icon?: string | null;
  project_color?: string | null;
  /** A deliverable's identity icon, resolved by the server. */
  icon?: DeliverableIcon | null;
  /** An installed app's look, for `kind: 'app'`. */
  app?: PackageAppInfo | null;
  app_icon_url?: string | null;
  origin?: 'agent' | 'user' | 'other' | null;
  producer_name?: string | null;
  status: string | null;
  format: string | null;
  updated_at: string;
  href: string;
  size_bytes?: number;
  /** A page-contributed action runs this instead of navigating (see `contributePaletteItems`). */
  run?: () => unknown;
  /** Whether a contributed item can run now (its window is in front). */
  available?: () => boolean;
  /** Other words a contributed item is found by. */
  keywords?: string;
  /** Listed only for a search, not among the actions shown before typing. */
  search_only?: boolean;
}
export interface PalettePage { items: PaletteItem[]; next_cursor: string | null }
export const identity = (item: PaletteItem): string => `${item.kind}:${item.id}`;
export const normalize = (value: string): string => value.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLocaleLowerCase();
export const labels: Record<PaletteItem['kind'], string> = {
  conversation: 'Conversation', task: 'Task', schedule: 'Schedule',
  deliverable: 'Document', artifact: 'File', shared: 'Shared document', setting: 'Settings', action: 'Action',
  agent: 'Main conversation', project: 'Project', page: 'App page', app: 'App',
};
export function matches(title: string, query: string): boolean {
  const text = normalize(title);
  return normalize(query).trim().split(/\s+/).every((word) => text.includes(word));
}
export function destinationLabel(item: PaletteItem): string {
  return ({ conversation: 'Chat', task: 'Tasks', schedule: 'Schedules', artifact: 'Library',
    deliverable: 'Library', shared: 'Library', setting: 'Settings', action: 'Chat',
    agent: 'Chat', project: 'Projects', page: item.title, app: 'Apps' })[item.kind];
}
export function shouldOpenWindow(item: PaletteItem, scope: { projectId: string | null } | null, forceRoute: boolean): boolean {
  return !forceRoute && scope !== null
    && isWindowKind(item.kind)
    && (scope.projectId === null || scope.projectId === item.project_id);
}

const settingTabs: readonly (readonly [SettingsTab, string, string])[] = [
  ['providers', 'Providers', 'models llm api'],
  ['setup', 'Setup', 'doctor check onboarding main assistant getting started'],
  ['routing', 'Routes', 'routing inference models defaults'],
  ['display', 'Display', 'appearance theme dark light'],
  ['notifications', 'Notifications', 'alerts push sounds'],
  ['account', 'Account', 'profile password'],
  ['secrets', 'Credentials', 'secrets tokens'],
  ['tools', 'Tools', 'mcp servers'],
  ['executors', 'Executors', 'devices workers'],
  ['web', 'Web', 'search browser'],
  ['system', 'System', 'configuration'],
  ['users', 'Users', 'accounts permissions'],
  ['federation', 'Federation', 'instances sharing trusted blocked'],
] as const;
/** The installed apps as palette items; the dock's All panel lists the same apps. */
export function appItems(apps: readonly PackageConfigurationSummary[], query: string): PaletteItem[] {
  if (!query.trim()) return [];
  return apps
    .filter((app) => app.app && app.status !== 'removed' && matches(app.title, query))
    .map((app) => ({
      kind: 'app', id: app.id, title: app.title, project_id: null, agent_id: null, status: null, format: null,
      updated_at: '', href: appLaunchHref({ id: app.id, entry: app.entry }), app: app.app, app_icon_url: app.icon_url,
    }));
}

/** The documents that people on other instances share with the person, by title: nothing else of them is here. */
export function sharedItems(shared: readonly IncomingItem[], query: string): PaletteItem[] {
  if (!query.trim()) return [];
  return shared.filter((item) => item.kind === 'document' && matches(item.title, query)).map((item) => ({
    kind: 'shared', id: item.item_id, title: item.title, project_id: null, agent_id: null, status: item.owner.handle, format: null,
    updated_at: '', href: `/library/shared/${encodeURIComponent(item.item_id)}`,
  }));
}

/** A sentence or a question, as opposed to the name of something. */
export function looksLikeSentence(query: string): boolean {
  const text = query.trim();
  return text.split(/\s+/).filter(Boolean).length >= 4 || (/[?!]$/.test(text) && text.length >= 12);
}

/** Typed text always offers a new conversation, unless it is exactly the name of something found. */
export function offersQuickChat(query: string, found: Pick<PaletteItem, 'title'>[]): boolean {
  const needle = normalize(query.trim());
  return needle !== '' && !found.some((item) => normalize(item.title) === needle);
}

/** The action that starts a new conversation with the typed text. */
export function quickChatItem(query: string): PaletteItem {
  const text = query.trim();
  return {
    kind: 'action', id: 'quick-chat', title: `New conversation: ${text}`, project_id: null, agent_id: null,
    status: null, format: null, updated_at: '', href: '/chat/new',
  };
}

export function localItems(query: string, admin: boolean, canCreate = true, usageEnabled = true): PaletteItem[] {
  const common = { project_id: null, agent_id: null, status: null, format: null, updated_at: '' };
  const actions: PaletteItem[] = canCreate ? [{
    ...common, kind: 'action', id: 'new-conversation', title: 'New conversation', href: '/chat/new',
  }] : [];
  const pages: PaletteItem[] = query.trim() ? availableNavigationItems(usageEnabled)
    .filter(item => matches(`${item.label} ${item.aliases}`, query))
    .map(item => ({ ...common, kind: 'page', id: item.href, title: item.label, href: item.href })) : [];
  const settings: PaletteItem[] = settingTabs
    .filter(([id, title, aliases]) => settingsTabVisible(id, admin) && matches(`${title} ${aliases}`, query))
    .map(([id, title]) => ({ ...common, kind: 'setting', id, title, href: `/settings?tab=${id}` }));
  return [...pages, ...actions.filter((item) => matches(`${item.title} new chat`, query)), ...query.trim() ? settings : []];
}

/** Literal segments, never HTML: result titles are untrusted. */
export function highlighted(title: string, query: string): { text: string; match: boolean }[] {
  const terms = normalize(query).match(/[\p{L}\p{N}]+/gu) ?? [];
  if (!terms.length) return [{ text: title, match: false }];
  const normalized: string[] = [];
  const offsets: number[] = [];
  let offset = 0;
  for (const char of title) {
    for (const unit of normalize(char)) { normalized.push(unit); offsets.push(offset); }
    offset += char.length;
  }
  const text = normalized.join('');
  const marked = new Set<number>();
  for (const term of terms) {
    let at = text.indexOf(term);
    while (at >= 0) {
      for (let i = at; i < at + term.length; i++) marked.add(offsets[i]);
      at = text.indexOf(term, at + term.length);
    }
  }
  const result: { text: string; match: boolean }[] = [];
  offset = 0;
  for (const char of title) {
    const match = marked.has(offset);
    const last = result.at(-1);
    if (last?.match === match) last.text += char;
    else result.push({ text: char, match });
    offset += char.length;
  }
  return result;
}

const SEARCH_ONLY_MAX = 8;

/** The contributed items a query finds; the rows of open lists only once it has text, and a few of them. */
export function contributedMatches(items: readonly PaletteItem[], query: string): PaletteItem[] {
  const found = items.filter((item) => (!item.search_only || query.trim()) && (item.available?.() ?? true) && matches(`${item.title} ${item.keywords ?? ''}`, query));
  const rows = found.filter((item) => item.search_only).slice(0, SEARCH_ONLY_MAX);
  return [...found.filter((item) => !item.search_only), ...rows];
}
