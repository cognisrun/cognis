/**
 * The dock's window motion: a window shrinks toward its dock tile when minimized, grows from it when it
 * opens or is restored, and the tile bounces once when its window opens. Every animation is a one-shot
 * Web Animation of `transform` and `opacity`, so it runs on the compositor and costs nothing while idle.
 * Nothing plays under `prefers-reduced-motion`, while the page is hidden, or without a tile to aim at.
 */

interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** The transform that maps `window` onto `tile`: its centre moves to the tile's and it scales to the tile's width. */
export function genieTransform(window: Box, tile: Box): string {
  const dx = tile.x + tile.width / 2 - (window.x + window.width / 2);
  const dy = tile.y + tile.height / 2 - (window.y + window.height / 2);
  const scale = window.width > 0 ? Math.max(0.04, tile.width / window.width) : 0.1;
  return `translate(${dx}px, ${dy}px) scale(${scale})`;
}

/** The dock tile that stands for a window, if the dock shows one. */
export function dockTileOf(windowKey: string): HTMLElement | null {
  return document.querySelector<HTMLElement>(`[data-dock-window-key="${CSS.escape(windowKey)}"]`);
}

/** True when motion may play: not reduced, the page visible and the Web Animations API present. */
export function motionAllowed(element: Element): boolean {
  return typeof element.animate === 'function'
    && document.visibilityState !== 'hidden'
    && !(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false);
}

const EASE = 'cubic-bezier(0.2, 0.8, 0.2, 1)';

/** Plays a window toward its tile (`to`) or out of it (`from`). Returns false when nothing played. */
export function playGenie(element: HTMLElement, windowRect: Box, windowKey: string, direction: 'to' | 'from'): boolean {
  if (!motionAllowed(element)) return false;
  const tile = dockTileOf(windowKey);
  if (!tile) return false;
  const aside = genieTransform(windowRect, tile.getBoundingClientRect());
  const shown = { transform: 'translate(0, 0) scale(1)', opacity: 1 };
  const folded = { transform: aside, opacity: 0 };
  element.animate(direction === 'to' ? [shown, folded] : [folded, shown], { duration: 240, easing: EASE });
  return true;
}

/** A short bounce of a dock tile's face, for a window that was just launched from it. */
export function bounceTile(tile: HTMLElement): void {
  const face = tile.querySelector<HTMLElement>('.dock-face') ?? tile;
  if (!motionAllowed(face)) return;
  face.animate(
    [
      { transform: 'translateY(0)' },
      { transform: 'translateY(-16px)', offset: 0.3 },
      { transform: 'translateY(0)', offset: 0.55 },
      { transform: 'translateY(-8px)', offset: 0.75 },
      { transform: 'translateY(0)' },
    ],
    { duration: 560, easing: 'ease-out' },
  );
}
