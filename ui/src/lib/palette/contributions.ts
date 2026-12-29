import { derived, writable, type Readable } from 'svelte/store';
import type { PaletteItem } from './model';

// Kept apart from the palette model so a page (or a Rich block) can contribute without loading it.

/** An action a mounted page offers in ⌘K, such as acting on what the reader selected. */
export interface PaletteContribution { id: string; title: string; run: () => unknown; keywords?: string; available?: () => boolean }

const contributions = writable<ReadonlyMap<string, { token: symbol; items: PaletteItem[] }>>(new Map());

/**
 * Lists a page's actions first in ⌘K while the page is mounted; call the returned dispose when it
 * unmounts. Contributing again with the same source replaces that source's items. `searchOnly` items (the
 * rows of a list) show only once the reader types.
 */
export function contributePaletteItems(source: string, items: readonly PaletteContribution[], options: { searchOnly?: boolean } = {}): () => void {
  const token = Symbol(source);
  const entries: PaletteItem[] = items.map((item) => ({
    kind: 'action', id: `contributed:${source}:${item.id}`, title: item.title, project_id: null, agent_id: null,
    status: null, format: null, updated_at: '', href: '', run: item.run, keywords: item.keywords, available: item.available, search_only: options.searchOnly,
  }));
  contributions.update((current) => {
    const next = new Map(current);
    next.delete(source);
    next.set(source, { token, items: entries });
    return next;
  });
  return () => contributions.update((current) => {
    if (current.get(source)?.token !== token) return current;
    const next = new Map(current);
    next.delete(source);
    return next;
  });
}

/** The mounted pages' actions, the most recent contribution first. */
export const contributedPaletteItems: Readable<PaletteItem[]> = derived(contributions, (current) =>
  [...current.values()].reverse().flatMap((entry) => entry.items));
