interface MarkdownBody {
  html: string;
  /** While the body streams: its finished blocks and its unfinished tail, which together make `html`. */
  blocks?: readonly string[];
}

/**
 * Owns the rendered body of a message. A settled body is set as a whole. While the body streams, the blocks
 * that did not change keep their DOM (highlighted code, code buttons, loaded images, the reader's selection) and
 * only the tail and any block after the first change are replaced. A long reply then lays out and paints the
 * text that arrived, not the whole reply on every frame.
 *
 * Use it as the first action on its element: the other actions read the body this one writes. Pass blocks only
 * while the actions that enhance a settled body (link chips, diagrams) are off: kept blocks are never re-rendered.
 */
export function markdownBody(node: HTMLElement, initial: MarkdownBody) {
  // The HTML the body shows; while streaming also its blocks, each after an empty comment that marks its start.
  let shownHtml: string | null = null;
  let shownBlocks: Array<{ html: string; start: Comment }> | null = null;

  function update({ html, blocks }: MarkdownBody): void {
    if (!blocks) {
      shownBlocks = null;
      // A reply that settles with the HTML it already shows keeps its DOM and what other actions added to it.
      if (shownHtml === html) return;
      node.innerHTML = html;
      shownHtml = html;
      return;
    }
    if (!shownBlocks) {
      // Streaming starts from clean blocks: a settled body can hold enhancements (link chips, diagrams) that
      // their actions undo only by a new render.
      node.replaceChildren();
      shownBlocks = [];
    }
    let keep = 0;
    while (keep < shownBlocks.length && keep < blocks.length && shownBlocks[keep].html === blocks[keep]) keep += 1;
    if (keep < shownBlocks.length) {
      // Everything from the first changed block on goes, with what other actions added to it.
      const start = shownBlocks[keep].start;
      while (start.nextSibling) start.nextSibling.remove();
      start.remove();
      shownBlocks = shownBlocks.slice(0, keep);
    }
    for (const block of blocks.slice(keep)) {
      const start = document.createComment('');
      const template = document.createElement('template');
      template.innerHTML = block;
      node.append(start, template.content);
      shownBlocks.push({ html: block, start });
    }
    shownHtml = html;
  }

  update(initial);
  return { update };
}
