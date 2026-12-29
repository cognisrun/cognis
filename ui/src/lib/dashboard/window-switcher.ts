/**
 * The keys of the window switcher (WindowSwitcher.svelte). Ctrl+Tab reaches the page only where the host has no
 * tabs of its own (an installed app, the macOS app); Ctrl+` reaches it everywhere. Both do the same.
 */

/** Dispatched on `window` by a sandboxed view that holds the keyboard focus, whose keys the page cannot see. */
export const WINDOW_SWITCH_EVENT = 'cognis:window-switch';
export interface WindowSwitchDetail {
  back: boolean;
  /** False when Ctrl was released inside the view. */
  held: boolean;
}

/** The step a key press asks for: 1 forward, -1 back, 0 when it is not the switcher's shortcut. */
export function switcherStep(event: Pick<KeyboardEvent, 'ctrlKey' | 'altKey' | 'metaKey' | 'shiftKey' | 'key' | 'code'>): -1 | 0 | 1 {
  if (!event.ctrlKey || event.altKey || event.metaKey) return 0;
  if (event.key !== 'Tab' && event.key !== '`' && event.code !== 'Backquote') return 0;
  return event.shiftKey ? -1 : 1;
}

/** `index` moved by `step` in a ring of `count`. */
export function ringStep(index: number, step: number, count: number): number {
  return count === 0 ? 0 : (((index + step) % count) + count) % count;
}

/**
 * Where a new switch starts. The front window comes first in the list, so one step forward is the window used before
 * it; with every window minimized nothing is in front, and one step forward is the first in the list.
 */
export function firstSelection(count: number, step: number, hasFront: boolean): number {
  return ringStep(hasFront ? 0 : -1, step > 0 ? 1 : hasFront ? -1 : 0, count);
}
