<script lang="ts">
  import { onDestroy, tick, type Snippet } from 'svelte';
  import Ellipsis from 'lucide-svelte/icons/ellipsis';
  import { anchoredMenu } from '$lib/actions/anchored-menu';
  import { appDetailsHref, appLaunchHref } from '$lib/packages';
  import { preloadRichViewer } from '$lib/components/rich/preload';
  import type { PackageEntryRef } from '$lib/types/api';

  /**
   * One app on a launcher surface. Tapping launches the app: its entry document, or the app page
   * when it has none. Everything else sits in a small menu (Open, App details) that opens on
   * right-click, on a long press, or from the "More options" button, which keyboard and screen
   * reader users reach with Tab.
   */
  let { id, title, entry, label, anchorProps = {}, class: className = '', linkClass = '', moreClass = 'right-1 top-1', children }: {
    id: string;
    title: string;
    entry: PackageEntryRef | null;
    /** The accessible name of the launch link when its content is only an icon. */
    label?: string;
    /** Extra attributes of the launch link, such as a test id or a tooltip. */
    anchorProps?: Record<string, string | boolean | null | undefined>;
    class?: string;
    linkClass?: string;
    /** Where the More button sits in the tile; keep it clear of the tile's own badge. */
    moreClass?: string;
    children: Snippet;
  } = $props();

  const LONG_PRESS_MS = 500;
  const MOVE_TOLERANCE = 10;
  const SWALLOW_MS = 500;

  const launch = $derived(appLaunchHref({ id, entry }));
  const details = $derived(appDetailsHref(id));
  let menu = $state<HTMLDetailsElement>();
  let pressTimer: ReturnType<typeof setTimeout> | undefined;
  let pressOrigin: { x: number; y: number } | null = null;
  // The release of a long press that opened the menu lands on the tile or, once the menu is under the finger,
  // on one of its items; neither may count as a tap. Infinity while the finger is down, then a short window.
  let swallowUntil = 0;
  let lastTouchDown = -Infinity;

  async function openMenu(): Promise<void> {
    if (!menu || menu.open) return;
    menu.open = true;
    await tick();
    menu.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
  }
  function closeMenu(restoreFocus: boolean): void {
    if (!menu?.open) return;
    menu.open = false;
    if (restoreFocus) (menu.querySelector('summary') as HTMLElement | null)?.focus();
  }
  function cancelPress(): void {
    clearTimeout(pressTimer);
    pressTimer = undefined;
    pressOrigin = null;
  }
  function release(): void {
    cancelPress();
    if (swallowUntil === Infinity) swallowUntil = performance.now() + SWALLOW_MS;
  }
  function pressStart(event: PointerEvent): void {
    swallowUntil = 0;
    const touch = event.pointerType !== 'mouse';
    lastTouchDown = touch ? performance.now() : -Infinity;
    if (!touch || !event.isPrimary) return;
    pressOrigin = { x: event.clientX, y: event.clientY };
    pressTimer = setTimeout(() => { pressTimer = undefined; swallowUntil = Infinity; void openMenu(); }, LONG_PRESS_MS);
  }
  function pressMove(event: PointerEvent): void {
    if (pressOrigin && Math.hypot(event.clientX - pressOrigin.x, event.clientY - pressOrigin.y) > MOVE_TOLERANCE) cancelPress();
  }
  function contextMenu(event: MouseEvent): void {
    // Right-click, the menu key and a touch long press all land here; the browser's own menu never shows.
    event.preventDefault();
    cancelPress();
    // A touch long press ends with a release; the menu key and a right-click do not.
    if (performance.now() - lastTouchDown < 2000) swallowUntil = Infinity;
    void openMenu();
  }
  /** Pointing at an app that opens a document starts loading its viewer. */
  function warm(): void {
    if (entry) preloadRichViewer();
  }
  function clickCapture(event: MouseEvent): void {
    if (performance.now() >= swallowUntil) return;
    event.preventDefault();
    event.stopPropagation();
  }
  function outside(event: PointerEvent): void {
    if (menu?.open && event.target instanceof Node && !menu.contains(event.target)) menu.open = false;
  }
  function keydown(event: KeyboardEvent): void {
    if (!menu?.open) return;
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); closeMenu(true); return; }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    const items = [...menu.querySelectorAll<HTMLElement>('[role="menuitem"]')];
    if (!items.length) return;
    event.preventDefault();
    const index = items.indexOf(document.activeElement as HTMLElement);
    items[(index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length]?.focus();
  }
  onDestroy(cancelPress);
</script>

<svelte:window onpointerdown={outside} onkeydown={keydown} />

<div class={`app-tile group relative ${className}`} onclickcapture={clickCapture}>
  <!-- A dashboard or project workspace opens the app in a window (`$lib/dashboard/launcher`). -->
  <a href={launch} aria-label={label} class={`app-tile-link ${linkClass}`} draggable="false" data-workspace-launch {...anchorProps}
    onpointerenter={warm} onfocus={warm}
    onpointerdown={pressStart} onpointermove={pressMove} onpointerup={release} onpointercancel={release}
    oncontextmenu={contextMenu}>
    {@render children()}
  </a>
  <details bind:this={menu} class={`app-tile-more absolute ${moreClass}`}>
    <summary class="app-tile-more-button flex h-8 w-8 cursor-pointer list-none items-center justify-center rounded-full bg-surface/80 text-secondary hover:bg-raised hover:text-foreground focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
      aria-label={`More options for ${title}`} aria-haspopup="menu">
      <Ellipsis class="h-4 w-4" aria-hidden="true" />
    </summary>
    <div use:anchoredMenu={{ preferredSide: 'below' }} role="menu" aria-label={`${title} options`} class="app-tile-menu">
      {#if entry}<a href={launch} role="menuitem" class="app-tile-item" data-workspace-launch>Open</a>{/if}
      <a href={details} role="menuitem" class="app-tile-item">App details</a>
    </div>
  </details>
</div>

<style>
  .app-tile-link { -webkit-touch-callout: none; -webkit-user-select: none; user-select: none; -webkit-user-drag: none; }
  .app-tile-more summary::-webkit-details-marker { display: none; }
  /* Visible on hover and focus; on a touch screen it stays out of sight and reach (long press covers it), and still reaches the keyboard. */
  .app-tile-more:not([open]) .app-tile-more-button { opacity: 0; }
  .app-tile:hover .app-tile-more-button, .app-tile:focus-within .app-tile-more-button, .app-tile-more[open] .app-tile-more-button { opacity: 1; }
  @media (hover: none) {
    .app-tile-more:not([open]) .app-tile-more-button:not(:focus-visible) { pointer-events: none; }
    .app-tile:hover .app-tile-more-button:not(:focus-visible) { opacity: 0; }
  }
  .app-tile-menu {
    display: flex; flex-direction: column; min-width: 10rem; padding: 0.25rem;
    border: 1px solid rgb(var(--color-control-border)); border-radius: 0.75rem;
    background: rgb(var(--color-elevated)); color: rgb(var(--color-foreground)); font-size: 0.875rem; box-shadow: 0 8px 24px #0003;
  }
  .app-tile-item { display: flex; align-items: center; min-height: 2.25rem; padding: 0.375rem 0.75rem; border-radius: 0.5rem; color: inherit; text-decoration: none; }
  .app-tile-item:hover, .app-tile-item:focus-visible { background: rgb(var(--color-surface-hover)); outline: none; }
  @media (pointer: coarse) { .app-tile-item { min-height: 2.75rem; } }
</style>
