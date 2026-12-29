<script lang="ts">
  import type { Snippet } from 'svelte';
  import { backOut } from 'svelte/easing';
  import { portal } from '$lib/actions/portal';
  import { prefersReducedMotion } from '$lib/gestures/dom';

  /**
   * A dock stack's items fanned out upward from the stack, as a macOS Dock stack does: a column anchored to
   * the stack's button, each item springing out of it in turn, collapsing back into it on close. Escape or a
   * press outside closes it (a press on the stack itself is its own toggle), and it stays inside the screen.
   */
  let { anchor, label, onClose, children, testId }: {
    anchor: HTMLElement;
    label: string;
    onClose: () => void;
    children: Snippet;
    testId?: string;
  } = $props();

  const MARGIN = 8;
  let panel = $state<HTMLElement>();
  let spot = $state({ left: MARGIN, bottom: MARGIN, width: 280, maxHeight: 320, origin: 0 });

  function place(): void {
    const rect = anchor.getBoundingClientRect();
    const width = Math.min(280, window.innerWidth - 2 * MARGIN);
    const left = Math.min(Math.max(MARGIN, rect.left + rect.width / 2 - width / 2), window.innerWidth - width - MARGIN);
    spot = {
      left, width,
      bottom: window.innerHeight - rect.top + MARGIN,
      maxHeight: Math.max(120, rect.top - 2 * MARGIN),
      origin: rect.left + rect.width / 2 - left,
    };
  }

  $effect(() => {
    place();
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    void panel?.querySelector<HTMLElement>('input, button')?.focus({ preventScroll: true });
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  });

  function pointerdown(event: PointerEvent): void {
    const target = event.target;
    if (!(target instanceof Element) || panel?.contains(target) || anchor.contains(target)) return;
    onClose();
  }
  function keydown(event: KeyboardEvent): void {
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    event.preventDefault();
    onClose();
  }

  /** The column grows out of the stack and shrinks back into it. */
  function fan(node: Element, options: { duration: number }) {
    const duration = prefersReducedMotion() || typeof node.animate !== 'function' ? 0 : options.duration;
    return { duration, easing: backOut, css: (t: number) => `opacity:${Math.min(1, t * 2)};transform:translateY(${(1 - t) * 28}px) scale(${0.7 + 0.3 * t})` };
  }
</script>

<svelte:window onpointerdown={pointerdown} onkeydown={keydown} />

<div use:portal class="contents">
  <div
    bind:this={panel}
    role="dialog"
    aria-label={label}
    data-anchored-panel
    data-testid={testId}
    class="dock-fan"
    style:left={`${spot.left}px`}
    style:bottom={`${spot.bottom}px`}
    style:width={`${spot.width}px`}
    style:max-height={`${spot.maxHeight}px`}
    style:transform-origin={`${spot.origin}px 100%`}
    transition:fan|global={{ duration: 260 }}
  >
    {@render children()}
  </div>
</div>

<style>
  /* One backing for the whole column, the dock's own material, so nothing behind reads through between the items. */
  .dock-fan {
    position: fixed; z-index: 2147483103; display: flex; flex-direction: column; justify-content: flex-end; overflow-y: auto; overscroll-behavior: contain; padding: 6px;
    border-radius: 16px; background: rgb(var(--color-chrome)); border: 1px solid rgb(var(--color-control-border) / 0.55); box-shadow: var(--shadow-overlay);
  }
  /* Each item springs out of the stack in turn, the nearest first. */
  .dock-fan :global([data-fan-item]) {
    animation: dock-fan-in 300ms cubic-bezier(0.34, 1.56, 0.64, 1) both;
    animation-delay: calc(var(--k, 0) * 28ms);
  }
  @keyframes dock-fan-in { from { opacity: 0; transform: translateY(calc(var(--k, 0) * 100% + 12px)) scale(0.6); } }
  @media (prefers-reduced-motion: reduce) { .dock-fan :global([data-fan-item]) { animation: none; } }
</style>
