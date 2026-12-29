/**
 * Dragging an item row: a lifted copy of the row follows the pointer, the drop zone under it
 * (`[data-item-drop]`) is marked `data-drop-active`, and the page (and a board sideways) scrolls when the pointer nears the
 * edge of what scrolls. Escape, a cancelled pointer or a release outside every zone cancels; the
 * owner decides what a zone means. The click a release would send to the row is swallowed.
 *
 * Mouse and pen start a drag once the pointer moved; touch starts it after a long press (the row's
 * swipe layer, `row-swipe.ts`), and while it lasts the page does not scroll under the finger.
 */

export interface DragOptions {
  row: HTMLElement;
  pointerId: number;
  x: number;
  y: number;
  /** The zone under the pointer changed or the pointer moved over it. */
  onhover(zone: HTMLElement | null, x: number, y: number): void;
  /** Whether a zone takes this row; the innermost zone under the pointer that does is the target. */
  accepts(zone: HTMLElement): boolean;
  /** Released over a zone. */
  ondrop(zone: HTMLElement): void;
  /** The drag ended, dropped or not. */
  onend(): void;
}

const EDGE = 56;
const MAX_SPEED = 18;

const reducedMotion = (): boolean => typeof window !== 'undefined' && Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches);

/** The nearest ancestor that scrolls vertically, else the page. */
function scroller(node: HTMLElement): HTMLElement {
  for (let element = node.parentElement; element; element = element.parentElement) {
    const overflow = getComputedStyle(element).overflowY;
    if ((overflow === 'auto' || overflow === 'scroll') && element.scrollHeight > element.clientHeight) return element;
  }
  return (document.scrollingElement as HTMLElement | null) ?? document.documentElement;
}

/** The nearest ancestor that scrolls sideways (a board's columns), if any. */
function sideScroller(node: HTMLElement): HTMLElement | null {
  for (let element = node.parentElement; element; element = element.parentElement) {
    const overflow = getComputedStyle(element).overflowX;
    if ((overflow === 'auto' || overflow === 'scroll') && element.scrollWidth > element.clientWidth) return element;
  }
  return null;
}

/** The click a browser sends where the pointer was released would open the row; it is not the reader's. */
function swallowClick(at: { x: number; y: number }) {
  const stop = (event: MouseEvent) => {
    if (Math.hypot(event.clientX - at.x, event.clientY - at.y) > 24) return;
    event.preventDefault(); event.stopPropagation(); done();
  };
  const done = () => { window.removeEventListener('click', stop, true); clearTimeout(timer); };
  window.addEventListener('click', stop, true);
  const timer = setTimeout(done, 400);
}

export function startDrag(options: DragOptions): { cancel(): void } {
  const { row, pointerId } = options;
  const box = row.getBoundingClientRect();
  const style = getComputedStyle(row);
  const still = reducedMotion();
  // Inside a copy of its shell, whose classes lay out a board card and carry the row's colours.
  const ghost = (row.parentElement?.cloneNode(false) ?? document.createElement('div')) as HTMLElement;
  ghost.append(row.cloneNode(true));
  // The copy is a picture of the row: nothing in it is found, focused or read out.
  for (const element of [ghost, ...ghost.querySelectorAll<HTMLElement>('*')]) {
    element.removeAttribute('id');
    element.removeAttribute('data-item-key');
    element.removeAttribute('data-item-row');
    element.removeAttribute('data-testid');
    if (element.hasAttribute('tabindex')) element.setAttribute('tabindex', '-1');
  }
  ghost.setAttribute('aria-hidden', 'true');
  // Out of its list the copy keeps the row's theme: its custom properties come along.
  for (const name of Array.from(style)) {
    if (name.startsWith('--')) ghost.style.setProperty(name, style.getPropertyValue(name));
  }
  ghost.dataset.itemDragGhost = '';
  Object.assign(ghost.style, {
    position: 'fixed', left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`, margin: '0', border: '0',
    zIndex: '2147483000', pointerEvents: 'none', background: style.backgroundColor, color: style.color,
    borderRadius: '.75rem', boxShadow: 'var(--rich-shadow, var(--shadow-overlay))',
    transition: still ? 'none' : 'transform 150ms cubic-bezier(.2, .8, .2, 1)', transformOrigin: 'center',
  });
  document.body.append(ghost);
  row.dataset.itemDragging = '';
  document.documentElement.dataset.itemDragging = '';
  const start = { x: options.x, y: options.y };
  let point = { x: options.x, y: options.y };
  let zone: HTMLElement | null = null;
  let frame = 0;
  let ended = false;
  const area = scroller(row);
  const side = sideScroller(row);

  function place() {
    const lift = still ? '' : ' scale(1.02)';
    ghost.style.transform = `translate(${point.x - start.x}px, ${point.y - start.y}px)${lift}`;
  }
  function hover() {
    let under = document.elementFromPoint(point.x, point.y)?.closest<HTMLElement>('[data-item-drop]') ?? null;
    while (under && !options.accepts(under)) under = under.parentElement?.closest<HTMLElement>('[data-item-drop]') ?? null;
    if (under !== zone) {
      zone?.removeAttribute('data-drop-active');
      zone = under;
      zone?.setAttribute('data-drop-active', '');
    }
    options.onhover(zone, point.x, point.y);
  }
  function scroll() {
    frame = 0;
    if (ended) return;
    const page = area === document.scrollingElement || area === document.documentElement;
    const rect = page ? { top: 0, bottom: window.innerHeight } : area.getBoundingClientRect();
    const top = Math.max(rect.top, 0);
    const bottom = Math.min(rect.bottom, window.innerHeight);
    let moved = false;
    if (side) {
      const box = side.getBoundingClientRect();
      const left = Math.max(box.left, 0);
      const right = Math.min(box.right, window.innerWidth);
      const across = point.x < left + EDGE ? -MAX_SPEED * (1 - Math.max(0, point.x - left) / EDGE)
        : point.x > right - EDGE ? MAX_SPEED * (1 - Math.max(0, right - point.x) / EDGE) : 0;
      if (across) {
        const before = side.scrollLeft;
        side.scrollLeft += across;
        moved = side.scrollLeft !== before;
      }
    }
    const speed = point.y < top + EDGE ? -MAX_SPEED * (1 - Math.max(0, point.y - top) / EDGE)
      : point.y > bottom - EDGE ? MAX_SPEED * (1 - Math.max(0, bottom - point.y) / EDGE) : 0;
    if (!speed && !moved) return;
    if (speed) {
      const before = area.scrollTop;
      area.scrollTop += speed;
      moved ||= area.scrollTop !== before;
    }
    if (moved) hover();
    frame = requestAnimationFrame(scroll);
  }
  function move(event: PointerEvent) {
    if (event.pointerId !== pointerId) return;
    event.preventDefault();
    point = { x: event.clientX, y: event.clientY };
    place();
    hover();
    if (!frame) frame = requestAnimationFrame(scroll);
  }
  function end(drop: boolean) {
    if (ended) return;
    ended = true;
    cancelAnimationFrame(frame);
    window.removeEventListener('pointermove', move, true);
    window.removeEventListener('pointerup', up, true);
    window.removeEventListener('pointercancel', cancelled, true);
    window.removeEventListener('keydown', key, true);
    window.removeEventListener('touchmove', hold, true);
    window.removeEventListener('contextmenu', blocked, true);
    window.removeEventListener('blur', lost);
    document.removeEventListener('visibilitychange', lost);
    ghost.remove();
    delete row.dataset.itemDragging;
    delete document.documentElement.dataset.itemDragging;
    const target = zone;
    zone?.removeAttribute('data-drop-active');
    if (drop) swallowClick(point);
    if (drop && target) options.ondrop(target);
    options.onend();
  }
  const up = (event: PointerEvent) => {
    if (event.pointerId !== pointerId) return;
    point = { x: event.clientX, y: event.clientY };
    hover();
    end(true);
  };
  const cancelled = (event: PointerEvent) => { if (event.pointerId === pointerId) end(false); };
  const key = (event: KeyboardEvent) => {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    event.stopImmediatePropagation();
    end(false);
  };
  // A touch drag owns the finger: the page must not scroll or open a menu under it.
  const hold = (event: TouchEvent) => { if (event.cancelable) event.preventDefault(); };
  const blocked = (event: Event) => event.preventDefault();
  // The window lost the pointer (another app, another tab): its release never arrives here.
  const lost = () => end(false);
  window.addEventListener('pointermove', move, true);
  window.addEventListener('pointerup', up, true);
  window.addEventListener('pointercancel', cancelled, true);
  window.addEventListener('keydown', key, true);
  window.addEventListener('touchmove', hold, { capture: true, passive: false });
  window.addEventListener('contextmenu', blocked, true);
  window.addEventListener('blur', lost);
  document.addEventListener('visibilitychange', lost);
  getSelection()?.removeAllRanges();
  place();
  hover();
  return { cancel: () => end(false) };
}
