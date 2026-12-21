/**
 * The touch gesture layer of an actionable row: swipe right and swipe left commit an action, a long
 * press opens the row's menu. Used by `ItemRow` and by the dashboard's rows, so every list answers the
 * same gestures. Presentation stays with the owner: the action reports the drag offset and the owner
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
  /** Long press, or a far swipe with reduced motion. */
  onMenu(anchor: HTMLElement): void;
  /** The long press began: lift the row. */
  onLift(): void;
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
  let moved = 0;
  const threshold = () => Math.min(120, (node.offsetWidth || 360) * 0.3);

  function pointerdown(event: PointerEvent) {
    if (event.pointerType === 'mouse') return;
    // A second finger is a pinch or scroll, never a swipe.
    if (start) { cancel(); return; }
    if (event.clientX < EDGE || event.clientX > window.innerWidth - EDGE) return;
    if ((event.target as Element).closest('a, input, textarea, [data-item-control]')) return;
    start = { x: event.clientX, y: event.clientY, id: event.pointerId };
    axis = null;
    pressed = false;
    pressTimer = setTimeout(() => {
      if (!start || axis) return;
      pressed = true;
      params.onLift();
      navigator.vibrate?.(10);
      params.onMenu(node);
      start = null;
    }, LONG_PRESS);
  }

  function pointermove(event: PointerEvent) {
    if (!start || event.pointerId !== start.id) return;
    const dx = event.clientX - start.x;
    const dy = event.clientY - start.y;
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

  /** The click a browser may still send when the finger lifts after a long press would land on what the press opened. */
  function swallowClick() {
    const stop = (event: Event) => { event.preventDefault(); event.stopPropagation(); done(); };
    const done = () => { window.removeEventListener('click', stop, true); clearTimeout(timer); };
    window.addEventListener('click', stop, true);
    const timer = setTimeout(done, 400);
  }

  function pointerup(event: PointerEvent) {
    if (start && event.pointerId !== start.id) return;
    clearTimeout(pressTimer);
    if (pressed) { pressed = false; swallowClick(); }
    if (!start || axis !== 'x') { start = null; return; }
    const dx = event.clientX - start.x;
    start = null;
    const far = Math.abs(dx) >= threshold();
    settle();
    if (!far) return;
    if (reducedMotion()) params.onMenu(node);
    else if (dx > 0 && params.canRight()) params.onCommit('right', node);
    else if (dx < 0 && params.canLeft()) params.onCommit('left', node);
  }

  function cancel() {
    clearTimeout(pressTimer);
    if (pressed) { pressed = false; swallowClick(); }
    start = null;
    axis = null;
    if (moved) settle();
  }

  function settle() {
    moved = 0;
    params.onSettle();
    params.onOffset(0);
  }

  node.addEventListener('pointerdown', pointerdown);
  node.addEventListener('pointermove', pointermove);
  node.addEventListener('pointerup', pointerup);
  node.addEventListener('pointercancel', cancel);
  return {
    update(next: RowSwipeParams) { params = next; },
    destroy() {
      clearTimeout(pressTimer);
      node.removeEventListener('pointerdown', pointerdown);
      node.removeEventListener('pointermove', pointermove);
      node.removeEventListener('pointerup', pointerup);
      node.removeEventListener('pointercancel', cancel);
    },
  };
}
