/**
 * What the lists of one page share so that agent work opens in the card of its item: the hidden item list that
 * selects the open work's item hands its row over, and the list of finished work opens the card, also for live work.
 */
import { writable, type Writable } from 'svelte/store';
import type { ColumnDef } from '$lib/components/rich/block-helpers';
import type { RichViewerContext } from '$lib/components/rich/viewer-context';
import type { ShownWorkItem } from '$lib/stores/workItems';
import type { RichBlock } from '$lib/rich-deliverable';
import type { ItemDeclaration } from './types';

export interface WorkCard {
  /** The item, with the detail param that selected it and the value it was selected by. */
  item: Writable<{ param: string; value: unknown; block: RichBlock; rows: Record<string, unknown>[]; columns: ColumnDef[] } | null>;
  /** Opens a piece of live work in the card of its item. */
  open: Writable<((work: ShownWorkItem) => void) | null>;
  /** Whether a link may still open its work: only as the page loads, never again when the reader comes back to it. */
  linked: boolean;
}

/** Whether a list only hands the item of the open work over: it has the detail param, and nothing of its own to show for it. */
export function givesItem(item: ItemDeclaration | undefined): boolean {
  return !!item?.detail?.param && !item.run && !item.detail.page && !item.detail.sections?.length;
}

const cards = new WeakMap<RichViewerContext, WorkCard>();

/** The card of one mounted viewer: the same document can be open twice, each view with its own card. */
export function workCardOf(viewer: RichViewerContext | undefined): WorkCard {
  const known = viewer && cards.get(viewer);
  if (known) return known;
  const card: WorkCard = { item: writable(null), open: writable(null), linked: true };
  if (viewer) cards.set(viewer, card);
  return card;
}
