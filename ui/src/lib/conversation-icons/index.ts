import type { IconNode } from 'lucide-svelte';

/**
 * Conversation topic icons. `conversation-icons.json` maps every allowlisted
 * Lucide name to its icon node; `scripts/generate-conversation-icons.mjs`
 * writes it together with the server's allowlist. It loads lazily, in its own
 * chunk, so nothing here weighs on the chat critical path.
 */
export type ConversationIconNodes = Record<string, IconNode>;

/** The Lucide name of a stored `lucide:<name>` icon, or null. */
export function conversationIconName(icon: string | null | undefined): string | null {
  if (typeof icon !== 'string' || !icon.startsWith('lucide:')) return null;
  return icon.slice('lucide:'.length) || null;
}

/** Up to two initials of a title, for conversations without an icon. */
export function topicInitials(title: string | null | undefined): string {
  const words = (title ?? '').match(/[\p{L}\p{N}]+/gu) ?? [];
  return words.slice(0, 2).map((word) => word[0]!.toLocaleUpperCase()).join('');
}

export interface ConversationIconOption {
  id: string;
  label: string;
  node: IconNode;
}

/** The allowlisted icons as picker options, with the picker's search. */
export async function loadConversationIconCatalog(): Promise<{
  filter: (query: string) => ConversationIconOption[];
}> {
  const loaded = await loadConversationIconNodes();
  const options = Object.entries(loaded).map(([name, node]) => ({
    id: `lucide:${name}`,
    label: name.split('-').map((word) => word[0]!.toUpperCase() + word.slice(1)).join(' '),
    node,
  }));
  return {
    filter(query: string) {
      const terms = query.toLowerCase().trim().split(/[\s-]+/).filter(Boolean);
      return options.filter((option) => terms.every((term) => option.id.includes(term)));
    },
  };
}

let nodes: Promise<ConversationIconNodes> | null = null;

/** Load the icon nodes once; a failed load is retried by the next caller. */
export function loadConversationIconNodes(): Promise<ConversationIconNodes> {
  nodes ??= import('./conversation-icons.json').then(
    (module) => module.default as unknown as ConversationIconNodes,
    (error: unknown) => {
      nodes = null;
      throw error;
    },
  );
  return nodes;
}
