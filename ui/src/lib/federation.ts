import { derived, get } from 'svelte/store';

import { workspaceHealth } from '$lib/system';
import type { IncomingItem, IncomingItemKind, LinkPreviewItem, RemotePerson } from '$lib/types/api';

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
