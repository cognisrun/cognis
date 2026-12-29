/**
 * Which item list of a document shows the keyboard hint row: the list that has focus, otherwise
 * the first visible list of the document. One row per page instead of one under every list.
 * While a pointer is pressed the row stays: moving it would shift the page under the pointer, and
 * the click would miss the button it was aimed at.
 */
const lists = $state<{ all: Array<{ list: HTMLElement; shown: boolean }>; focused: HTMLElement | null }>({ all: [], focused: null });

const documentOf = (list: HTMLElement) => list.closest('.rich-deliverable') ?? list.ownerDocument.body;
const shown = (list: HTMLElement) => list.getClientRects().length > 0;

let pressed = false;
let waiting: (() => void) | null = null;
if (typeof window !== 'undefined') {
  window.addEventListener('pointerdown', () => { pressed = true; }, { capture: true, passive: true });
  for (const end of ['pointerup', 'pointercancel']) {
    // After the click that follows the release.
    window.addEventListener(end, () => setTimeout(() => { pressed = false; waiting?.(); waiting = null; }), { capture: true, passive: true });
  }
}

export function registerItemList(list: HTMLElement): () => void {
  lists.all = [...lists.all, { list, shown: shown(list) }];
  // A list in a hidden tab panel has no boxes; its size changes when the panel shows or hides.
  const observer = new ResizeObserver(() => {
    const entry = lists.all.find((candidate) => candidate.list === list);
    if (entry && entry.shown !== shown(list)) entry.shown = shown(list);
  });
  observer.observe(list);
  return () => {
    observer.disconnect();
    lists.all = lists.all.filter((entry) => entry.list !== list);
    if (lists.focused === list) lists.focused = null;
  };
}

export function focusItemList(list: HTMLElement, focused: boolean) {
  const before = waiting;
  const move = () => {
    before?.();
    if (focused) lists.focused = list;
    else if (lists.focused === list) lists.focused = null;
  };
  if (pressed) waiting = move;
  else move();
}

/** The next (1) or previous (-1) shown list of the document that has rows. */
export function neighbourList(list: HTMLElement, step: number): HTMLElement | null {
  const scope = documentOf(list);
  const others = lists.all.map((entry) => entry.list).filter((other) => other !== list && other.isConnected && shown(other)
    && documentOf(other) === scope && other.querySelector('[data-item-row]'));
  const side = step > 0 ? Node.DOCUMENT_POSITION_FOLLOWING : Node.DOCUMENT_POSITION_PRECEDING;
  return others.filter((other) => list.compareDocumentPosition(other) & side)
    .sort((a, b) => (a.compareDocumentPosition(b) & side ? -1 : 1))[0] ?? null;
}

export function showsKeyHint(list: HTMLElement): boolean {
  const scope = documentOf(list);
  const siblings = lists.all.filter((entry) => entry.shown && entry.list.isConnected && documentOf(entry.list) === scope)
    .map((entry) => entry.list);
  if (lists.focused && siblings.includes(lists.focused)) return lists.focused === list;
  const first = siblings.reduce<HTMLElement | null>((earliest, entry) => !earliest
    || earliest.compareDocumentPosition(entry) & Node.DOCUMENT_POSITION_PRECEDING ? entry : earliest, null);
  return first === list;
}
