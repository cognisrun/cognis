import { releaseVelocity, verticalScroller, type Sample } from './dom';

/**
 * Drag a modal bottom sheet down to dismiss it, as on iOS. The decisions are pure functions; the
 * `sheetDrag` action reads touches on the panel and reports an offset. Touch events, not pointer
 * events: on iOS a native pan scroll cancels the pointer, and only a non-passive `touchmove` can take
 * the gesture over from it.
 */

/** A sheet dragged past this part of its height closes on release. */
export const DISMISS_FRACTION = 0.25;
/** A downward flick faster than this (px/ms) closes the sheet whatever the distance. */
export const FLICK_VELOCITY = 0.6;
/** The most the sheet follows a finger that pulls it up (px). */
export const MAX_OVERDRAG = 16;
/** Travel before a touch is read as a drag or a scroll (px). */
export const SLOP = 6;
const EXPAND_DISTANCE = 48;

export type DragZone = 'surface' | 'content';

/**
 * Whether a touch that moved by (dx, dy) starts a sheet drag. The grabber, header and footer
 * ('surface') drag either way; scrolled content only drags down from its very top, and a gesture
 * that begins mostly horizontal never drags. `null` while the touch has not moved far enough.
 */
export function startsSheetDrag(zone: DragZone, scrollTop: number, dx: number, dy: number): boolean | null {
  if (Math.max(Math.abs(dx), Math.abs(dy)) < SLOP) return null;
  if (Math.abs(dx) > Math.abs(dy)) return false;
  if (zone === 'surface') return true;
  return dy > 0 && scrollTop <= 0;
}

/** The sheet's offset (px, positive is down) for a finger that has moved `dy`: upward pulls resist. */
export function sheetOffset(dy: number): number {
  return dy >= 0 ? dy : -MAX_OVERDRAG * (1 - Math.exp(dy / (MAX_OVERDRAG * 4)));
}

/** Whether letting go closes the sheet: dragged past a quarter of its height, or flicked down. */
export function shouldDismissSheet(offset: number, height: number, velocity: number): boolean {
  if (offset <= 0) return false;
  return offset > height * DISMISS_FRACTION || velocity > FLICK_VELOCITY;
}

export interface SheetDragParams {
  /** Read on every touch start: a sheet that is not the top overlay or not dismissible never drags. */
  enabled(): boolean;
  /** Dragging the grabber or header up grows the sheet. */
  expandable(): boolean;
  /** The sheet follows the finger by `offset` px; `dragging` is false once released. */
  onDrag(offset: number, dragging: boolean): void;
  onExpand(): void;
  onDismiss(): void;
}

const TEXT_INPUT = 'input, textarea, select, [contenteditable=""], [contenteditable="true"]';

export function sheetDrag(node: HTMLElement, initial: SheetDragParams) {
  let params = initial;
  let touchId: number | null = null;
  let zone: DragZone = 'content';
  let scroller: HTMLElement | null = null;
  let origin: Sample | null = null;
  let active = false;
  let samples: Sample[] = [];
  let offset = 0;

  function reset(): void {
    touchId = null;
    origin = null;
    active = false;
    samples = [];
    scroller = null;
  }

  function findTouch(event: TouchEvent): Touch | null {
    for (const touch of Array.from(event.touches)) if (touch.identifier === touchId) return touch;
    return null;
  }

  function onTouchStart(event: TouchEvent): void {
    reset();
    if (event.touches.length !== 1 || !params.enabled()) return;
    const target = event.target instanceof Element ? event.target : null;
    if (!target || target.closest(TEXT_INPUT)) return;
    const touch = event.touches[0];
    touchId = touch.identifier;
    zone = target.closest('[data-sheet-drag-surface]') ? 'surface' : 'content';
    scroller = zone === 'content' ? verticalScroller(target, node) : null;
    origin = { x: touch.clientX, y: touch.clientY, t: event.timeStamp };
    samples = [origin];
  }

  function onTouchMove(event: TouchEvent): void {
    const touch = findTouch(event);
    if (!touch || !origin) return;
    const sample = { x: touch.clientX, y: touch.clientY, t: event.timeStamp };
    if (!active) {
      const verdict = startsSheetDrag(zone, scroller?.scrollTop ?? 0, sample.x - origin.x, sample.y - origin.y);
      if (verdict === null) return;
      if (!verdict) { reset(); return; }
      // The drag starts here: the sheet does not jump by the distance that was spent deciding.
      active = true;
      origin = sample;
      samples = [];
    }
    if (event.cancelable) event.preventDefault();
    samples.push(sample);
    if (samples.length > 12) samples.shift();
    const dy = sample.y - origin.y;
    offset = sheetOffset(dy);
    params.onDrag(offset, true);
    if (dy < -EXPAND_DISTANCE && params.expandable()) {
      params.onExpand();
      reset();
      params.onDrag(0, false);
    }
  }

  function onTouchEnd(event: TouchEvent): void {
    if (!active) { reset(); return; }
    const velocity = releaseVelocity(samples);
    const dismiss = event.type === 'touchend' && shouldDismissSheet(offset, node.getBoundingClientRect().height, velocity);
    reset();
    // A sheet that stays open (the owner refused to close) springs back too.
    params.onDrag(0, false);
    if (dismiss) params.onDismiss();
  }

  node.addEventListener('touchstart', onTouchStart, { passive: true });
  node.addEventListener('touchmove', onTouchMove, { passive: false });
  node.addEventListener('touchend', onTouchEnd, { passive: true });
  node.addEventListener('touchcancel', onTouchEnd, { passive: true });

  return {
    update(next: SheetDragParams) { params = next; },
    destroy() {
      node.removeEventListener('touchstart', onTouchStart);
      node.removeEventListener('touchmove', onTouchMove);
      node.removeEventListener('touchend', onTouchEnd);
      node.removeEventListener('touchcancel', onTouchEnd);
    }
  };
}
