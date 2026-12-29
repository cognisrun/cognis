/**
 * Height of a sent message's comment list (SentCommentReferences) before it loads, from the
 * content-free sizes the message records (`message_metadata.feedback.count` and `.layout`: for each
 * of the first three comments, whether a target label line shows, the quote and body lengths and the
 * body's line breaks). The list itself loads through the access-checked feedback API.
 */
export interface SentCommentsHint { count?: number; layout?: number[][] }

const SHOWN = 3;

function lines(chars: number, charWidth: number, breaks: number, width: number, max: number): number {
  return Math.min(max, Math.max(breaks + 1, Math.ceil((chars * charWidth) / Math.max(width, 1))));
}

/**
 * Estimated list height at `width` px for a root font of `rem` px; one plain comment when the
 * message recorded no sizes. Lengths follow the list's Tailwind classes (text-xs).
 */
export function estimateSentCommentsHeight(hint: SentCommentsHint | null | undefined, width: number, rem = 16): number {
  const layout = hint?.layout?.length ? hint.layout.slice(0, SHOWN) : [[1, 0, 0, 0]];
  const line = rem, char = 0.38 * rem, quoteChar = 0.35 * rem;
  const items = layout.map(([label = 1, quote = 0, body = 0, breaks = 0]) => {
    // Item: py-1.5 and a 1px border; target: border-l-2 pl-2 py-0.5 (the quote also has pl-2 and quote marks);
    // body: mt-0.5 pl-2.5 under the item's px-2.
    const target = (label ? line : 0) + (quote ? lines(quote + 2, quoteChar, 0, width - 2 - 1.5 * rem, 2) * line : 0);
    return 0.75 * rem + 2 + 0.25 * rem + target + 0.125 * rem + lines(body, char, breaks, width - 2 - rem, 3) * line;
  });
  const more = (hint?.count ?? layout.length) > SHOWN ? 1.25 * rem : 0;
  // mt-2 above the list, space-y-1.5 between items.
  return (0.5 * rem + items.reduce((sum, height) => sum + height, 0) + (items.length - 1) * 0.375 * rem + more);
}

/** Natural width of the list: a message bubble fits its content, so the list can widen it. */
function naturalWidth(hint: SentCommentsHint | null | undefined, rem: number): number {
  const layout = hint?.layout?.length ? hint.layout.slice(0, SHOWN) : [[1, 0, 0, 0]];
  return 2 + 1.5 * rem + Math.max(...layout.map(([label = 1, quote = 0, body = 0, breaks = 0]) =>
    Math.max(label ? 6 * rem : 0, (quote + 2) * 0.35 * rem, (body / (breaks + 1)) * 0.38 * rem)));
}

/**
 * Gives a placeholder `node` the estimated size of the list, within the width it may take. `false` reserves
 * nothing: the row already keeps the height it settled at.
 */
export function reserveSentComments(node: HTMLElement, hint: SentCommentsHint | null | undefined | false) {
  const apply = (value: SentCommentsHint | null | undefined | false) => {
    if (value === false) {
      node.style.width = node.style.maxWidth = node.style.minHeight = '';
      return;
    }
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
    // Slack so a line that just fits at the estimated width is not counted twice.
    node.style.width = `${Math.ceil(naturalWidth(value, rem) * 1.05)}px`;
    node.style.maxWidth = '100%';
    node.style.minHeight = `${estimateSentCommentsHeight(value, node.clientWidth, rem)}px`;
  };
  apply(hint);
  return { update: apply };
}
