/** DOM helpers shared by the touch gestures (sheet drag, edge-swipe back). */

export const prefersReducedMotion = (): boolean =>
  typeof window !== 'undefined' && Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches);

/** A touch point of one finger, with the time it was read at. */
export interface Sample { x: number; y: number; t: number }

/** The nearest ancestor from `target` up to (excluding) `boundary` that scrolls vertically, or null. */
export function verticalScroller(target: Element, boundary: Element): HTMLElement | null {
  for (let el: Element | null = target; el && el !== boundary; el = el.parentElement) {
    if (!(el instanceof HTMLElement) || el.scrollHeight <= el.clientHeight + 1) continue;
    const overflowY = getComputedStyle(el).overflowY;
    if (overflowY === 'auto' || overflowY === 'scroll') return el;
  }
  return null;
}

/** The nearest ancestor of `target` that scrolls horizontally and can still scroll towards the left edge. */
export function scrollableToLeft(target: Element): HTMLElement | null {
  for (let el: Element | null = target; el; el = el.parentElement) {
    if (!(el instanceof HTMLElement) || el.scrollWidth <= el.clientWidth + 1) continue;
    const overflowX = getComputedStyle(el).overflowX;
    if ((overflowX === 'auto' || overflowX === 'scroll') && el.scrollLeft > 0) return el;
  }
  return null;
}

const VELOCITY_WINDOW_MS = 100;

/** Speed along an axis (px/ms, positive is down or right) over the last moments of a drag. */
export function releaseVelocity(samples: Sample[], axis: 'x' | 'y' = 'y'): number {
  const last = samples[samples.length - 1];
  if (!last) return 0;
  const first = samples.find((sample) => last.t - sample.t <= VELOCITY_WINDOW_MS) ?? last;
  return last.t > first.t ? (last[axis] - first[axis]) / (last.t - first.t) : 0;
}

