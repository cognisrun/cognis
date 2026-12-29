import { isChatPath, isDocumentPath, type DocumentReturn } from '$lib/navigation/document-return';
import { prefersReducedMotion, releaseVelocity, scrollableToLeft, type Sample } from './dom';

/**
 * Swipe back from the left screen edge on a pushed page: the standalone iOS app has no system back
 * swipe. The page follows the finger and goes back past a third of the width or on a rightward flick.
 * Only the edge zone is handled; a touch that starts in a horizontal scroller that can still scroll
 * left stays with it.
 */

/** Where the swipe goes: the chat or document's origin (its own return rule), or a list page. */
export type BackTarget = { kind: 'origin'; fallback: string } | { kind: 'href'; href: string };

/** Sections whose detail pages go back to the section's list. */
const LIST_SECTIONS = ['tasks', 'apps', 'schedules', 'agents', 'projects', 'knowledge', 'store', 'notifications', 'docs'];

/**
 * The one place that decides what a back swipe does on a page, or `null` when the page has none (the
 * dashboard, a top-level page: the edge then opens the navigation). A chat goes back only when it was
 * opened from another page; otherwise its edge swipe opens the conversation list.
 */
export function backTarget(pathname: string, search: URLSearchParams, origin: DocumentReturn | null): BackTarget | null {
  if (isChatPath(pathname)) return origin ? { kind: 'origin', fallback: '/chat' } : null;
  if (isDocumentPath(pathname)) return { kind: 'origin', fallback: search.get('from') === 'apps' ? '/apps' : '/library' };
  const [section, ...rest] = pathname.split('/').filter(Boolean);
  return LIST_SECTIONS.includes(section) && rest.length > 0 ? { kind: 'href', href: `/${section}` } : null;
}

export const EDGE_WIDTH = 20;
/** Past this part of the width the page goes back on release. */
export const BACK_FRACTION = 0.35;
/** A rightward flick faster than this (px/ms) goes back whatever the distance. */
export const BACK_FLICK_VELOCITY = 0.5;
const SLOP = 8;
const MIN_FLICK_DISTANCE = 40;
const SPRING_MS = 200;

/** Whether letting go goes back: a third of the width, or a quick flick that travelled a little. */
export function shouldGoBack(dx: number, width: number, velocity: number): boolean {
  return dx > width * BACK_FRACTION || (dx > MIN_FLICK_DISTANCE && velocity > BACK_FLICK_VELOCITY);
}

export interface EdgeBackParams {
  /** Read on every touch start. */
  disabled: boolean;
  /** Changes when the page changes; a committed swipe keeps the old page off screen until then. */
  key: string;
  onBack(): void;
  /**
   * The page when it is rendered outside the node: a document's docked full view is portaled to the body.
   * Touches on it start the swipe too, and it is what follows the finger.
   */
  surface?: () => HTMLElement | null;
}

export function edgeBack(node: HTMLElement, initial: EdgeBackParams) {
  let params = initial;
  let touchId: number | null = null;
  let start: Sample | null = null;
  let claimed = false;
  let samples: Sample[] = [];
  let dx = 0;
  let settleTimer: ReturnType<typeof setTimeout> | undefined;
  /** The element that follows the finger in the current gesture. */
  let moved: HTMLElement = node;

  function clearStyle(): void {
    moved.style.transform = '';
    moved.style.transition = '';
  }

  function reset(): void {
    touchId = null;
    start = null;
    claimed = false;
    samples = [];
  }

  /** The page goes back to where it was: a release short of going back, or a second finger. */
  function springBack(): void {
    reset();
    if (prefersReducedMotion()) { clearStyle(); return; }
    moved.style.transition = `transform ${SPRING_MS}ms cubic-bezier(.32,.72,0,1)`;
    moved.style.transform = '';
  }

  function onTouchStart(event: TouchEvent): void {
    // Another finger, anywhere, ends a swipe in progress.
    if (touchId !== null) {
      if (claimed) springBack(); else reset();
      return;
    }
    if (params.disabled || event.touches.length !== 1 || window.innerWidth >= 1024) return;
    const touch = event.touches[0];
    if (touch.clientX > EDGE_WIDTH) return;
    if (!(event.target instanceof Node)) return;
    const surface = params.surface?.() ?? null;
    const target = surface?.contains(event.target) ? surface : node.contains(event.target) ? node : null;
    if (!target) return;
    // A modal sheet open on the page (document Details) keeps its own edge.
    if (target.querySelector('[aria-modal="true"]')) return;
    if (event.target instanceof Element && scrollableToLeft(event.target)) return;
    if (target !== moved) { clearTimeout(settleTimer); settleTimer = undefined; clearStyle(); moved = target; }
    touchId = touch.identifier;
    start = { x: touch.clientX, y: touch.clientY, t: event.timeStamp };
    samples = [start];
  }

  function onTouchMove(event: TouchEvent): void {
    if (touchId === null || !start) return;
    const touch = Array.from(event.touches).find((item) => item.identifier === touchId);
    if (!touch) return;
    dx = touch.clientX - start.x;
    const dy = touch.clientY - start.y;
    if (!claimed) {
      if (Math.max(Math.abs(dx), Math.abs(dy)) < SLOP) return;
      // Mostly vertical, or leftwards: the page scrolls as usual.
      if (Math.abs(dy) >= Math.abs(dx) || dx < 0) { reset(); return; }
      claimed = true;
    }
    // Claim the gesture from the system: iOS would otherwise start its own history swipe or scroll.
    if (event.cancelable) event.preventDefault();
    samples.push({ x: touch.clientX, y: touch.clientY, t: event.timeStamp });
    if (samples.length > 12) samples.shift();
    dx = Math.max(0, dx);
    if (!prefersReducedMotion()) {
      moved.style.transition = 'none';
      moved.style.transform = `translateX(${dx}px)`;
    }
  }

  function onTouchEnd(event: TouchEvent): void {
    if (touchId === null || !Array.from(event.changedTouches).some((item) => item.identifier === touchId)) return;
    if (!claimed) { reset(); return; }
    const width = moved.getBoundingClientRect().width || window.innerWidth;
    const commit = event.type === 'touchend' && shouldGoBack(dx, width, releaseVelocity(samples, 'x'));
    if (!commit) { springBack(); return; }
    reset();
    if (prefersReducedMotion()) { params.onBack(); return; }
    moved.style.transition = `transform ${SPRING_MS}ms cubic-bezier(.32,.72,0,1)`;
    moved.style.transform = `translateX(${width}px)`;
    // The old page slides off while the page it goes back to loads, which replaces it at once (`key` changes); it stays
    // off screen until then.
    settleTimer = setTimeout(clearStyle, 2000);
    params.onBack();
  }

  // Listen on the document: a portaled surface is not inside the node. Touch start filters to the node and the surface.
  const doc = node.ownerDocument;
  doc.addEventListener('touchstart', onTouchStart, { passive: true });
  doc.addEventListener('touchmove', onTouchMove, { passive: false });
  doc.addEventListener('touchend', onTouchEnd, { passive: true });
  doc.addEventListener('touchcancel', onTouchEnd, { passive: true });

  return {
    update(next: EdgeBackParams) {
      if (next.key !== params.key && settleTimer) {
        clearTimeout(settleTimer);
        settleTimer = undefined;
        clearStyle();
      }
      params = next;
    },
    destroy() {
      clearTimeout(settleTimer);
      doc.removeEventListener('touchstart', onTouchStart);
      doc.removeEventListener('touchmove', onTouchMove);
      doc.removeEventListener('touchend', onTouchEnd);
      doc.removeEventListener('touchcancel', onTouchEnd);
    }
  };
}
