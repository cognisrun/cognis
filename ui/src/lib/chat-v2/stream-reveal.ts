interface StreamRevealState {
  html: string;
  streaming: boolean;
}

const SKIPPED = 'pre, code, button, [data-copy-exclude]';

/** The visible prose text nodes in `root`, in order; code, controls and copy-excluded parts do not count. */
function proseTexts(root: Node): Text[] {
  if (root instanceof Text) return [root];
  if (!(root instanceof Element) || root.matches(SKIPPED)) return [];
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
    acceptNode: (node) => node instanceof Element
      ? node.matches(SKIPPED) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP
      : NodeFilter.FILTER_ACCEPT,
  });
  const texts: Text[] = [];
  while (walker.nextNode()) texts.push(walker.currentNode as Text);
  return texts;
}

/**
 * Fade newly arrived prose without a typing queue or per-letter work. Top-level children that are the same
 * nodes as at the last update (a streaming body keeps its finished blocks) are not read again: the work per
 * update follows the text that changed, not the length of the reply.
 */
export function streamReveal(node: HTMLElement, initial: StreamRevealState) {
  let previous = '';
  let wrappers: HTMLSpanElement[] = [];
  // The top-level children read at the last update, with their prose text.
  let read: Array<{ child: ChildNode; text: string }> = [];

  function clear(): void {
    for (const wrapper of wrappers) {
      if (wrapper.parentNode) wrapper.replaceWith(...wrapper.childNodes);
    }
    wrappers = [];
  }

  function update(state: StreamRevealState): void {
    clear();
    const children = [...node.childNodes];
    let kept = 0;
    while (kept < read.length && kept < children.length && read[kept].child === children[kept]) kept += 1;
    read = read.slice(0, kept);
    const keptLength = read.reduce((length, entry) => length + entry.text.length, 0);
    const texts: Text[] = [];
    for (const child of children.slice(kept)) {
      const childTexts = proseTexts(child);
      texts.push(...childTexts);
      read.push({ child, text: childTexts.map((text) => text.data).join('') });
    }
    const content = read.map((entry) => entry.text).join('');
    if (!state.streaming || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
      previous = content.trimEnd();
      // A settled body is read again in full when it streams again.
      if (!state.streaming) read = [];
      return;
    }
    // Delimiters can reinterpret Markdown; do not fade existing text again.
    let prefix = Math.min(keptLength, previous.length);
    while (prefix < previous.length && prefix < content.length && previous[prefix] === content[prefix]) prefix++;
    const appendOnly = prefix === previous.length;
    // Markdown renderers append block newlines. They are not part of the
    // visible prefix when more text arrives inside the last paragraph.
    previous = content.trimEnd();
    if (!appendOnly) return;

    let offset = keptLength;
    for (const text of texts) {
      const end = offset + text.length;
      if (end > prefix && text.data.trim()) {
        const added = prefix > offset ? text.splitText(prefix - offset) : text;
        const fragment = document.createDocumentFragment();
        // Fade words together as received, never stagger or queue delivery.
        for (const part of added.data.match(/\S+\s*|\s+/gu) ?? []) {
          if (!part.trim()) {
            fragment.append(document.createTextNode(part));
            continue;
          }
          const span = document.createElement('span');
          span.className = 'stream-reveal';
          span.textContent = part;
          fragment.append(span);
          wrappers.push(span);
        }
        added.replaceWith(fragment);
      }
      offset = end;
    }
  }

  update(initial);
  return { update, destroy: clear };
}
