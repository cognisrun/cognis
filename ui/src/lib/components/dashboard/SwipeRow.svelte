<script lang="ts" module>
  export interface SwipeAction {
    label: string;
    tone?: 'accent' | 'success' | 'warning' | 'danger';
  }
</script>

<script lang="ts">
  /**
   * A dashboard row with the touch gestures of the item framework (`items/row-swipe`): swipe right runs
   * the row's primary action, swipe left its secondary one, a long press (or the context-menu key) opens
   * the row's menu. The owner decides what each does; this draws what lies under the row. A row with no
   * action in a direction does not move that way. Nothing slides with reduced motion: a far swipe opens
   * the menu instead.
   */
  import type { Snippet } from 'svelte';

  import { rowSwipe, type RowSwipeParams } from '$lib/components/items/row-swipe';

  let { right = null, left = null, onright, onleft, onmenu, children }: {
    right?: SwipeAction | null;
    left?: SwipeAction | null;
    onright?: (anchor: HTMLElement) => void;
    onleft?: (anchor: HTMLElement) => void;
    /** Opens the row's menu: long press, context-menu key, or a far swipe with reduced motion. */
    onmenu?: (anchor: HTMLElement) => void;
    children: Snippet;
  } = $props();

  let offset = $state(0);
  let settling = $state(false);
  let lifted = $state(false);

  const params = (): RowSwipeParams => ({
    canRight: () => Boolean(right && onright),
    canLeft: () => Boolean(left && onleft),
    hasMenu: () => Boolean(onmenu),
    onOffset: (value) => { offset = value; },
    onSettle: () => { settling = true; setTimeout(() => { settling = false; }, 180); },
    onCommit: (direction, anchor) => (direction === 'right' ? onright : onleft)?.(anchor),
    onMenu: (anchor) => onmenu?.(anchor),
    onLift: () => { lifted = true; setTimeout(() => { lifted = false; }, 600); },
  });

  function contextmenu(event: MouseEvent): void {
    if (!onmenu || (event.target as Element).closest('input, textarea')) return;
    event.preventDefault();
    if (!lifted) onmenu(event.currentTarget as HTMLElement);
  }
</script>

<div class="swipe-row" class:swiping={offset !== 0} data-swipe={offset > 0 ? 'right' : offset < 0 ? 'left' : null} data-testid="swipe-row">
  {#if offset > 0 && right}<div class={`under right ${right.tone ?? 'accent'}`} aria-hidden="true">{right.label}</div>{/if}
  {#if offset < 0 && left}<div class={`under left ${left.tone ?? 'warning'}`} aria-hidden="true">{left.label}</div>{/if}
  <!-- svelte-ignore a11y_no_static_element_interactions -->
  <div class="face" class:settling class:lifted use:rowSwipe={params()} oncontextmenu={contextmenu}
    style:transform={offset ? `translateX(${offset}px)` : null}>
    {@render children()}
  </div>
</div>

<style>
  .swipe-row { position: relative; }
  .swipe-row.swiping { overflow: hidden; }
  .under {
    position: absolute; inset: 0; display: flex; align-items: center; padding: 0 1.25rem;
    font-weight: 700; font-size: 0.875rem; color: rgb(var(--color-surface));
  }
  .under.left { justify-content: flex-end; }
  .under.accent { background: rgb(var(--color-accent)); }
  .under.success { background: rgb(var(--color-success)); }
  .under.warning { background: rgb(var(--color-warning)); }
  .under.danger { background: rgb(var(--color-danger)); }
  .face { position: relative; background: rgb(var(--color-surface)); touch-action: pan-y; -webkit-touch-callout: none; }
  .face.settling { transition: transform 180ms ease-out; }
  .face.lifted { transform: scale(0.98); transition: transform 120ms ease-out; }
  @media (prefers-reduced-motion: reduce) {
    .face.settling, .face.lifted { transition: none; }
    .face.lifted { transform: none; }
  }
</style>
