import { derived, get } from 'svelte/store';

import { apiUrl } from '$lib/config';
import { workspaceHealth } from '$lib/system';
import type { IncomingItem, IncomingItemKind, LinkPreviewItem, RemotePerson, StepProfileDefinition } from '$lib/types/api';

/**
 * Whether federation is active on this instance (docs/specs/08-federation.md, section 5.1).
 * A state that cannot be read counts as not active.
 */
export const federationAvailable = derived(
  workspaceHealth,
  (current) => !current.error && current.health?.federation?.active === true
);

/** Read the health state where nothing polls it, as in the native app hosts. */
export function ensureFederationState(): void {
  const current = get(workspaceHealth);
  if (!current.health && !current.loading) void workspaceHealth.refresh();
}

// A finished handle: a username, and a host with a top-level domain.
const HANDLE = /^@([a-z0-9](?:[a-z0-9._-]*[a-z0-9])?)@((?:[^\s@/:.]+\.)+[^\s@/:.]{2,}(?::\d{1,5})?)$/i;

/** The username and host of a finished handle such as `@alice@cognis.example.org`, or null. */
export function parseHandle(text: string): { username: string; host: string } | null {
  const match = HANDLE.exec(text.trim());
  return match ? { username: match[1].toLowerCase(), host: match[2].toLowerCase() } : null;
}

/**
 * Whether a host is this very instance, whose handles name people here. A native app is not
 * served from its instance, so the address is the one of the API.
 */
export function isOwnHost(host: string): boolean {
  return host === new URL(apiUrl('/'), window.location.href).host;
}

/** Whether the text is the finished handle of a person on another instance. */
export function isRemoteHandle(text: string): boolean {
  const handle = parseHandle(text);
  return handle !== null && !isOwnHost(handle.host);
}

/** The default profile for people on other instances and programs with a key. */
export const FEDERATION_PROFILE_ID = 'system:federation';

/**
 * The profiles that may bound work for people on other instances and for programs with a key:
 * the default and the hard profiles that users created. The server refuses any other system
 * profile. `current` stays in the list when it was stored before that rule.
 */
export function federationProfileChoices(
  profiles: StepProfileDefinition[],
  current = ''
): { value: string; label: string }[] {
  return profiles
    .filter((profile) => profile.mode === 'hard'
      && (profile.profile_id === FEDERATION_PROFILE_ID || !profile.is_system || profile.profile_id === current))
    .map((profile) => ({
      value: profile.profile_id,
      label: profile.profile_id === FEDERATION_PROFILE_ID
        ? "Web, clock, and the agent's own knowledge bases and skills"
        : profile.name
    }));
}

// Plain words for the tools a profile includes. Unknown tools are named by their own name.
const TOOL_WORDS: Record<string, string> = {
  get_current_datetime: 'the clock',
  convert_timezone: 'the clock',
  date_arithmetic: 'the clock',
  format_datetime: 'the clock',
  web_search: 'web search',
  web_fetch: 'web pages',
  knowledgebase_search: "the agent's own knowledge bases",
  knowledgebase_read_source_context: "the agent's own knowledge bases",
  skill_load: "the agent's own skills"
};

/** What a profile lets them ask for, in plain words, from its included tools. */
export function describeProfileTools(profile: StepProfileDefinition | undefined): string {
  const include = profile?.config.tool_overrides?.include ?? [];
  if (!include.length) return 'It can use no tools.';
  const words = [...new Set(include.map((id) => {
    const name = id.replace(/^[a-z_]+:/, '');
    return TOOL_WORDS[name] ?? name.replaceAll('_', ' ');
  }))];
  const listed = words.length > 1 ? `${words.slice(0, -1).join(', ')} and ${words.at(-1)}` : words[0];
  return `It can use ${listed}, and nothing else.`;
}

/** The Library's "Shared with me", where what other instances share is listed. */
export const SHARED_WITH_ME_HREF = '/library?lib_tab=shared';

export const INCOMING_KIND_LABELS: Record<IncomingItemKind, string> = {
  document: 'Document',
  channel: 'Conversation',
  agent: 'Agent',
  project: 'Project'
};

export function incomingTitle(item: IncomingItem): string {
  return item.title || `Untitled ${INCOMING_KIND_LABELS[item.kind].toLowerCase()}`;
}

/** Where an accepted item opens. Kinds without a page of their own yet have none. */
export function incomingHref(item: IncomingItem): string | null {
  if (item.kind === 'document') return `/library/shared/${encodeURIComponent(item.item_id)}`;
  if (item.kind === 'project') return `/projects/${encodeURIComponent(item.item_id)}`;
  if (item.kind === 'channel' && item.local_conversation_id) return `/chat/${encodeURIComponent(item.local_conversation_id)}`;
  return null;
}

/** Whether an in-app address opens a document of another instance. */
export const isSharedDocumentHref = (href: string): boolean => /^\/library\/shared\/[^/?#]+$/.test(href);

/** What a list of opened links shows for such a document. Its content, kind and icon are at its owner's. */
export function sharedDocumentPreview(item: IncomingItem): LinkPreviewItem {
  const link = `/library/shared/${encodeURIComponent(item.item_id)}`;
  return {
    link, available: true, kind: 'document', open_href: link, app: null,
    document: { kind: 'deliverable', id: item.item_id, lineage_id: item.item_id, title: incomingTitle(item), format: 'shared', icon: null },
  };
}

/** A person chosen in the people picker. `ref` is what a share call takes. */
export type PickedPerson =
  | { scope: 'local'; ref: string; name: string }
  | { scope: 'remote'; ref: string; person: RemotePerson };

/** A person here whom the picker's host already knows about. */
export interface LocalPerson {
  email: string;
  name?: string | null;
  username?: string | null;
}
