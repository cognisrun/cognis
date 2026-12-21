import './hscroll.css';

/**
 * The dashboard's one rule for content that does not fit horizontally: it scrolls sideways under a hidden
 * scrollbar instead of being cut off with an ellipsis. `use:hscroll` on an element makes it that scroller
 * (see `hscroll.css`); the lines inside it stay on one line (`whitespace-nowrap`). A soft fade on each edge
 * that has more content beyond it is the only affordance, kept current here.
 *
 * Touch, trackpad and shift+wheel scroll it natively, a mostly vertical gesture still scrolls the page,
 * and a focused control scrolls into view clear of the fade (`scroll-padding` in the CSS).
 */

export interface HScrollMetrics {
  scrollLeft: number;
  clientWidth: number;
  scrollWidth: number;
}

export type HScrollEdges = 'none' | 'start' | 'end' | 'both';

/** Which sides still have content beyond them, for the edge fades. Sub-pixel rounding counts as the edge. */
export function hscrollEdges({ scrollLeft, clientWidth, scrollWidth }: HScrollMetrics): HScrollEdges {
  const start = scrollLeft > 1;
  const end = scrollLeft + clientWidth < scrollWidth - 1;
  if (start && end) return 'both';
  if (start) return 'start';
  return end ? 'end' : 'none';
}

/** Svelte action: make the element an invisible horizontal scroller with edge fades. */
export function hscroll(node: HTMLElement): { destroy: () => void } {
  const update = (): void => {
    node.dataset.hscroll = hscrollEdges(node);
  };
  // No measure here: reading the layout while the dashboard is still being inserted forces one layout
  // per row. The ResizeObserver below reports every element once before the first paint.
  node.dataset.hscroll = 'none';

  node.addEventListener('scroll', update, { passive: true });
  // The element's own size, its text and its children change what fits.
  const resize = new ResizeObserver(update);
  resize.observe(node);
  const mutation = new MutationObserver(update);
  mutation.observe(node, { childList: true, subtree: true, characterData: true });

  return {
    destroy() {
      node.removeEventListener('scroll', update);
      resize.disconnect();
      mutation.disconnect();
    },
  };
}
