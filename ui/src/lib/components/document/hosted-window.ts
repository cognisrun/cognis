import { getContext, setContext } from 'svelte';
import { get, writable, type Writable } from 'svelte/store';

/** A side panel a document can show beside its text in a window. */
export type HostedPanel = 'details' | 'contents';

/**
 * A workspace window that hosts a document lends the document a slot in its title bar and carries the
 * document's sidebar toggle. A document that finds this context renders its control strip in the slot instead
 * of its own toolbar, so the window has one set of controls and one close button, and it reports its live-data
 * state so the window's single sidebar toggle can carry the stale/error badge.
 */
export interface HostedWindow {
  /** The title-bar element the document controls move into; null until the window has mounted it. */
  slot: Writable<HTMLElement | null>;
  /** The document's live-data state: amber when stale, red on an error, none when fresh. */
  badge: Writable<'stale' | 'error' | null>;
  /** Opens the sidebar on Live status; set by the document while it has live data to show. */
  openLive: Writable<(() => void) | null>;
  /** The width beside the full text column the window can give side panels; set by the window. */
  panelRoom: Writable<number>;
  /** The width each shown panel takes docked beside the text; 0 for a panel shown over the text. */
  docked: Writable<Partial<Record<HostedPanel, number>>>;
  /** Whether the reader keeps the document's Contents open in this window; the window saves it with its layout. */
  contentsOpen: Writable<boolean>;
}
const KEY = Symbol('hosted-document-window');

export function provideHostedWindow(contentsOpen = false): HostedWindow {
  const hosted: HostedWindow = {
    slot: writable(null), badge: writable(null), openLive: writable(null),
    panelRoom: writable(Number.POSITIVE_INFINITY), docked: writable({}), contentsOpen: writable(contentsOpen),
  };
  setContext<HostedWindow>(KEY, hosted);
  return hosted;
}

export function getHostedWindow(): HostedWindow | undefined {
  return getContext<HostedWindow | undefined>(KEY);
}

/**
 * Whether `panel`, `width` wide, docks beside the text: when it fits in the window's room next to the panels
 * already docked. The decision is recorded, so a panel docked first keeps its place when another one opens.
 * Panels decide again whenever `docked` changes, so one shown over the text docks once another one closes; an
 * unchanged decision is not written again, which keeps those decisions from re-triggering each other.
 */
export function dockHostedPanel(hosted: HostedWindow, panel: HostedPanel, width: number): boolean {
  const current = get(hosted.docked);
  const others = Object.entries(current)
    .reduce((sum, [name, docked]) => sum + (name === panel ? 0 : docked ?? 0), 0);
  const docked = width + others <= get(hosted.panelRoom);
  const recorded = docked ? width : 0;
  if (current[panel] !== recorded) hosted.docked.update((panels) => ({ ...panels, [panel]: recorded }));
  return docked;
}

/** The panel is hidden and takes no width. */
export function releaseHostedPanel(hosted: HostedWindow, panel: HostedPanel): void {
  hosted.docked.update((panels) => {
    if (!(panel in panels)) return panels;
    const next = { ...panels };
    delete next[panel];
    return next;
  });
}
