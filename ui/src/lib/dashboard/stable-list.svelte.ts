import { StableOrder, SETTLE_MS } from '$lib/dashboard/stable-order';
import { dashboardSettling } from '$lib/dashboard/snapshot';

/** The FLIP animation a list uses when its held order is finally taken; none for people who ask for less motion. */
export function flipOptions(): { duration: number } {
  const reduced = typeof window !== 'undefined' && (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false);
  return { duration: reduced ? 0 : 220 };
}

/**
 * A dashboard list whose order follows the data without visibly jumping (see `StableOrder`). `keys` is
 * what to render; `attach` is the action for the list's element: it tells the order when the person is
 * using the list (pointer, touch or focus inside it), and a held order is taken once they are not.
 */
export function createStableList(proposed: () => string[], settleMs = SETTLE_MS) {
  const order = new StableOrder(settleMs);
  let interacting = false;
  // The first order is the data's own (from the snapshot of the last visit), in the first render.
  let keys = $state<string[]>(order.order(proposed(), { now: Date.now(), interacting: false }));
  let timer: ReturnType<typeof setTimeout> | undefined;
  let settling = $state(false);
  $effect.pre(() => dashboardSettling.subscribe((value) => { settling = value; }));

  function update(): void {
    keys = order.order(proposed(), { now: Date.now(), interacting, settling });
    clearTimeout(timer);
    const at = order.nextAt();
    if (at !== null && !interacting) timer = setTimeout(update, Math.max(0, at - Date.now()) + 10);
  }

  // The data (and the settling flag) drive it; the timer and the element's events complete it.
  $effect.pre(() => {
    void proposed();
    void settling;
    update();
  });
  $effect(() => () => clearTimeout(timer));

  return {
    get keys(): string[] { return keys; },
    attach(node: HTMLElement) {
      const set = (value: boolean) => () => { interacting = value; update(); };
      const enter = set(true), leave = set(false);
      node.addEventListener('pointerenter', enter);
      node.addEventListener('pointerleave', leave);
      node.addEventListener('focusin', enter);
      node.addEventListener('focusout', leave);
      node.addEventListener('touchstart', enter, { passive: true });
      node.addEventListener('touchend', leave, { passive: true });
      return {
        destroy() {
          node.removeEventListener('pointerenter', enter);
          node.removeEventListener('pointerleave', leave);
          node.removeEventListener('focusin', enter);
          node.removeEventListener('focusout', leave);
          node.removeEventListener('touchstart', enter);
          node.removeEventListener('touchend', leave);
        },
      };
    },
  };
}
