export interface PlacementRect { left: number; top: number; width: number; height: number }

/** Where the panel's arrow points at the anchor: on its top edge (panel below) or bottom edge, `x` from its left. */
export interface PlacementArrow { side: 'top' | 'bottom'; x: number }

const GAP = 6;
const ARROW_INSET = 16;

/**
 * Place a panel below the line that ends the anchor, so the rest of that sentence stays
 * readable. It flips above the anchor's first line only when it does not fit below, and
 * clamps to the viewport when it fits neither way. The panel never leaves the viewport:
 * an anchor scrolled out of view pins it to the nearest edge, without an arrow.
 */
export function placeBelowOrAbove(
  anchor: PlacementRect[], size: { width: number; height: number },
  area: { left?: number; top?: number; width: number; height: number }, margin = 8,
): { left: number; top: number; arrow: PlacementArrow | null } {
  // The area is the viewport, or a window inside it: place in its own coordinates, then move back.
  const originLeft = area.left ?? 0, originTop = area.top ?? 0;
  if (originLeft || originTop) {
    const local = placeBelowOrAbove(
      // Not a spread: anchors are often DOMRects, whose fields live on the prototype.
      anchor.map((rect) => ({ left: rect.left - originLeft, top: rect.top - originTop, width: rect.width, height: rect.height })),
      size, { width: area.width, height: area.height }, margin);
    return { ...local, left: local.left + originLeft, top: local.top + originTop };
  }
  const viewport = area;
  const clampLeft = (left: number) => Math.max(margin, Math.min(left, viewport.width - margin - size.width));
  const clampTop = (top: number) => Math.max(margin, Math.min(top, viewport.height - margin - size.height));
  const last = anchor.at(-1), first = anchor[0];
  if (!last || !first) return { left: clampLeft(viewport.width), top: margin, arrow: null };
  const left = clampLeft(last.left);
  const arrowAt = (rect: PlacementRect, side: PlacementArrow['side']): PlacementArrow | null => {
    const x = rect.left + Math.min(rect.width, 24) / 2 - left;
    return { side, x: Math.max(ARROW_INSET, Math.min(x, size.width - ARROW_INSET)) };
  };
  const visible = last.top + last.height > 0 && first.top < viewport.height;
  if (!visible) return { left, top: first.top >= viewport.height ? clampTop(viewport.height) : margin, arrow: null };
  const below = last.top + last.height + GAP;
  if (below >= margin && below + size.height <= viewport.height - margin) return { left, top: below, arrow: arrowAt(last, 'top') };
  const above = first.top - GAP - size.height;
  if (above >= margin && first.top <= viewport.height - margin) return { left, top: above, arrow: arrowAt(first, 'bottom') };
  return { left, top: clampTop(below), arrow: null };
}
