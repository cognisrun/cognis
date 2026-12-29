/**
 * The touch gesture layer of an actionable row: swipe right and swipe left commit an action, a long
 * press opens the row's menu. On a row that can be dragged the long press also lifts it: moving the
 * finger on from there drags it (`onDragStart`, whose owner closes the menu). A swipe may start on
 * one of the row's buttons (the trailing ⋯ and × fill its right edge); it then never taps the button,
 * and a press on a button never opens the menu. Used by `ItemRow` and by the dashboard's rows, so every
 * list answers the same gestures. Presentation stays with the owner: the action reports the drag offset and the owner
 * draws what lies under the row and runs the action.
 *
 * Touch pointers only. `touch-action: pan-y` on the row hands vertical drags to the page scroll (the
 * browser then cancels the pointer) and horizontal drags to the row. The screen edges belong to the
 * system back gesture. With reduced motion nothing slides: a far swipe opens the menu instead.
 */

export type SwipeDirection = 'right' | 'left';

export interface RowSwipeParams {
  /** Which directions have an action; read at the moment of the drag, so they may change. */
  canRight(): boolean;
  canLeft(): boolean;
  /** The row has a menu, so a horizontal drag is the row's even with no direction action. */
  hasMenu(): boolean;
  /** The row follows the finger by `offset` px (0 when it lets go). Not called with reduced motion. */
  onOffset(offset: number): void;
  /** The row springs back: the owner may animate the return. */
  onSettle(): void;
  onCommit(direction: SwipeDirection, anchor: HTMLElement): void;
  /** Long press (unless `onPress` takes it), or a far swipe with reduced motion. */
  onMenu(anchor: HTMLElement): void;
  /** Long press, when it does something else than open the menu (a list that selects rows). */
  onPress?(anchor: HTMLElement): void;
  /** The long press began: lift the row. */
  onLift(): void;
  /** The row can be dragged now; read at the long press. */
  canDrag?(): boolean;
  /** The lifted row moved: the owner drags it from here on with this pointer. */
  onDragStart?(event: PointerEvent): void;
}

/**
 * What a left swipe, a long press or the context menu does for a row that offers `actionCount` actions:
 * nothing, the one action at once, or open the menu. A menu is never opened to offer a single choice.
 */
export function rowMenuPlan(actionCount: number): 'none' | 'run' | 'menu' {
  return actionCount <= 0 ? 'none' : actionCount === 1 ? 'run' : 'menu';
}

const EDGE = 24;
const SLOP = 10;
const LONG_PRESS = 480;

const reducedMotion = (): boolean => typeof window !== 'undefined' && Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches);

export function rowSwipe(node: HTMLElement, initial: RowSwipeParams) {
  let params = initial;
  let start: { x: number; y: number; id: number } | null = null;
  let axis: 'x' | 'y' | null = null;
  let pressTimer: ReturnType<typeof setTimeout> | undefined;
  let pressed = false;
  // Lifted by a long press on a draggable row: moving on drags it.
  let held = false;
  let moved = 0;
  const threshold = () => Math.min(120, (node.offsetWidth || 360) * 0.3);

  function pointerdown(event: PointerEvent) {
    if (event.pointerType === 'mouse') return;
    // A second finger is a pinch or scroll, never a swipe.
    if (start) { cancel(event); return; }
    if (event.clientX < EDGE || event.clientX > window.innerWidth - EDGE) return;
    const target = event.target as Element;
    if (target.closest('a, input, textarea, select')) return;
    // The grip and other non-button controls keep their own handling.
    const onButton = !!target.closest('button, [role="button"]');
    if (!onButton && target.closest('[data-item-control]')) return;
    start = { x: event.clientX, y: event.clientY, id: event.pointerId };
    axis = null;
    pressed = false;
    if (!onButton) pressTimer = setTimeout(() => {
      if (!start || axis) return;
      pressed = true;
      params.onLift();
      navigator.vibrate?.(10);
      held = !!params.canDrag?.() && !!params.onDragStart;
      (params.onPress ?? params.onMenu)(node);
      if (!held) start = null;
    }, LONG_PRESS);
  }

  function pointermove(event: PointerEvent) {
    if (!start || event.pointerId !== start.id) return;
    const dx = event.clientX - start.x;
    const dy = event.clientY - start.y;
    if (held) {
      if (Math.abs(dx) < SLOP && Math.abs(dy) < SLOP) return;
      held = false;
      pressed = false;
      start = null;
      params.onDragStart?.(event);
      return;
    }
    if (!axis) {
      if (Math.abs(dx) < SLOP && Math.abs(dy) < SLOP) return;
      clearTimeout(pressTimer);
      axis = Math.abs(dx) > Math.abs(dy) * 1.3 && (params.canRight() || params.canLeft() || params.hasMenu()) ? 'x' : 'y';
      if (axis === 'y') { start = null; return; }
    }
    if (reducedMotion()) return;
    // Only directions with an action move; the other resists.
    const allowed = dx > 0 ? params.canRight() : params.canLeft();
    moved = allowed ? dx : dx / 6;
    params.onOffset(moved);
  }

  /**
   * The click a browser may still send where the finger lifts (after a long press it would land on what
   * the press opened). Only a click at that point: a tap on another row right after stays a tap.
   */
  function swallowClick(at: { clientX: number; clientY: number }) {
    const stop = (event: MouseEvent) => {
      if (Math.hypot(event.clientX - at.clientX, event.clientY - at.clientY) > EDGE) return;
      event.preventDefault(); event.stopPropagation(); done();
    };
    const done = () => { window.removeEventListener('click', stop, true); clearTimeout(timer); };
    window.addEventListener('click', stop, true);
    const timer = setTimeout(done, 400);
  }

  function pointerup(event: PointerEvent) {
    if (start && event.pointerId !== start.id) return;
    clearTimeout(pressTimer);
    // Let go without moving: the long press was for the menu it opened.
    if (held) { held = false; start = null; }
    if (pressed) { pressed = false; swallowClick(event); }
    if (!start || axis !== 'x') { start = null; return; }
    // A swipe that started on a button must not also press it.
    swallowClick(event);
    const dx = event.clientX - start.x;
    start = null;
    const far = Math.abs(dx) >= threshold();
    settle();
    if (!far) return;
    if (reducedMotion()) params.onMenu(node);
    else if (dx > 0 && params.canRight()) params.onCommit('right', node);
    else if (dx < 0 && params.canLeft()) params.onCommit('left', node);
  }

  function cancel(event: PointerEvent) {
    clearTimeout(pressTimer);
    held = false;
    if (pressed) { pressed = false; swallowClick(event); }
    start = null;
    axis = null;
    if (moved) settle();
  }

  function settle() {
    moved = 0;
    params.onSettle();
    params.onOffset(0);
  }

  // A lifted row keeps the finger: the page does not start scrolling under it.
  function touchmove(event: TouchEvent) { if (held && event.cancelable) event.preventDefault(); }

  node.addEventListener('pointerdown', pointerdown);
  node.addEventListener('pointermove', pointermove);
  node.addEventListener('pointerup', pointerup);
  node.addEventListener('pointercancel', cancel);
  node.addEventListener('touchmove', touchmove, { passive: false });
  return {
    update(next: RowSwipeParams) { params = next; },
    destroy() {
      clearTimeout(pressTimer);
      node.removeEventListener('pointerdown', pointerdown);
      node.removeEventListener('pointermove', pointermove);
      node.removeEventListener('pointerup', pointerup);
      node.removeEventListener('pointercancel', cancel);
      node.removeEventListener('touchmove', touchmove);
    },
  };
}
