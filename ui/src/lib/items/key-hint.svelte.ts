/**
 * Which item list of a document shows the keyboard hint row: the list that has focus, otherwise
 * the first visible list of the document. One row per page instead of one under every list.
 */
const lists = $state<{ all: Array<{ list: HTMLElement; shown: boolean }>; focused: HTMLElement | null }>({ all: [], focused: null });

const documentOf = (list: HTMLElement) => list.closest('.rich-deliverable') ?? list.ownerDocument.body;
const shown = (list: HTMLElement) => list.getClientRects().length > 0;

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
  if (focused) lists.focused = list;
  else if (lists.focused === list) lists.focused = null;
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
