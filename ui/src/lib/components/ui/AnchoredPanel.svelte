<script lang="ts">
  import { tick, type Snippet } from 'svelte';
  import Sheet from './Sheet.svelte';
  import { placeBelowOrAbove, type PlacementArrow } from './anchored-placement';

  /**
   * Content panel anchored to a piece of text: a popover beside the anchor on wide
   * screens, a bottom sheet below 720px. Escape or a press outside closes it and focus
   * returns to where it came from. `Popover` stays a text-only tooltip.
   */
  let { open, label, anchor, onClose, header, children, width = 384, initialFocus, returnFocus, trigger, bodyClass, testId, sheetMaxHeight, sheetClass = '', sheetExpandable = false, portalTarget }: {
    open: boolean;
    label: string;
    /** Viewport rects of the anchored text; read on every placement. */
    anchor: () => Array<{ left: number; top: number; width: number; height: number }>;
    onClose: () => void;
    header?: Snippet;
    children: Snippet;
    width?: number;
    /** Selector of the element that takes focus on open; the first control when omitted. */
    initialFocus?: string;
    /** Where focus goes on close, read then; where focus was on open when omitted or null. */
    returnFocus?: () => HTMLElement | null;
    /** The control that toggles this panel: a press on it is not outside, so its own click closes the panel instead of reopening it. */
    trigger?: () => Element | null;
    /** Classes of the body below the header; a host that scrolls its own content drops the default scroll and padding. */
    bodyClass?: string;
    testId?: string;
    /** The bottom sheet's height on a narrow screen; Sheet's default when omitted. */
    sheetMaxHeight?: string;
    /** Classes of the bottom sheet's panel, e.g. a full height for content that scrolls itself. */
    sheetClass?: string;
    /** The bottom sheet grows to the full height when dragged up. */
    sheetExpandable?: boolean;
    /** Where the bottom sheet mounts when the anchor sits in a modal layer (a document reader). */
    portalTarget?: HTMLElement;
  } = $props();

  const NARROW = 720, MARGIN = 8;
  let panel = $state<HTMLElement>();
  let narrow = $state(typeof window !== 'undefined' && window.innerWidth < NARROW);
  let position = $state<{ left: number; top: number; width: number; arrow: PlacementArrow | null }>({ left: MARGIN, top: MARGIN, width: 0, arrow: null });
  let origin: HTMLElement | null = null;
  // Marks where the panel was declared. Inside a dashboard window (the nearest [data-overlay-bounds]) the fixed popover
  // is laid out against that element, not the viewport, so it is placed within its box and moves, clips and
  // minimizes with the window.
  let marker = $state<HTMLElement>();
  let area = $state<{ left: number; top: number; width: number; height: number }>({ left: 0, top: 0, width: 0, height: 0 });

  function hostBounds(): HTMLElement | null {
    return marker?.closest<HTMLElement>('[data-overlay-bounds]') ?? null;
  }

  /** The visible area to stay in (viewport coordinates) and the origin `position: fixed` coordinates start from. */
  function measureArea() {
    const host = hostBounds()?.getBoundingClientRect();
    const left = Math.max(0, host?.left ?? 0), top = Math.max(0, host?.top ?? 0);
    const right = Math.min(window.innerWidth, host?.right ?? window.innerWidth);
    const bottom = Math.min(window.innerHeight, host?.bottom ?? window.innerHeight);
    return {
      left, top, width: Math.max(0, right - left), height: Math.max(0, bottom - top),
      originLeft: host?.left ?? 0, originTop: host?.top ?? 0,
    };
  }

  function place() {
    if (!panel) return;
    const bounds = measureArea();
    area = { left: bounds.left, top: bounds.top, width: bounds.width, height: bounds.height };
    const w = Math.min(width, bounds.width - 2 * MARGIN);
    const h = Math.min(panel.offsetHeight, bounds.height - 2 * MARGIN);
    const placed = placeBelowOrAbove(anchor(), { width: w, height: h }, bounds, MARGIN);
    position = { left: placed.left - bounds.originLeft, top: placed.top - bounds.originTop, width: w, arrow: placed.arrow };
  }

  $effect(() => {
    if (!open) return;
    const query = window.matchMedia(`(max-width: ${NARROW - 1}px)`);
    narrow = query.matches;
    const sync = () => { narrow = query.matches; };
    query.addEventListener('change', sync);
    return () => query.removeEventListener('change', sync);
  });

  // Focus goes back on close in both presentations, also when the host unmounts the panel.
  $effect(() => {
    if (!open) return;
    origin = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    return () => {
      const target = returnFocus?.() ?? origin;
      if (target?.isConnected) target.focus({ preventScroll: true });
    };
  });

  $effect(() => {
    if (!open || narrow || !panel) return;
    place();
    let frame = 0;
    const schedule = () => { if (!frame) frame = requestAnimationFrame(() => { frame = 0; place(); }); };
    const observer = new ResizeObserver(schedule);
    observer.observe(panel);
    const host = hostBounds();
    if (host) observer.observe(host);
    window.addEventListener('scroll', schedule, true);
    window.addEventListener('resize', schedule);
    void tick().then(() => panel?.querySelector<HTMLElement>(initialFocus ?? 'textarea, button, [tabindex]')?.focus({ preventScroll: true }));
    return () => {
      if (frame) cancelAnimationFrame(frame);
      observer.disconnect();
      window.removeEventListener('scroll', schedule, true);
      window.removeEventListener('resize', schedule);
    };
  });

  function pointerdown(event: PointerEvent) {
    if (!open || narrow || !panel || !(event.target instanceof Element) || panel.contains(event.target)) return;
    if (trigger?.()?.contains(event.target)) return;
    // A menu or dialog the panel's own content opened is portaled outside it: a press there is not outside.
    if (event.target.closest('[role="menu"], [role="listbox"], [aria-modal="true"]')) return;
    onClose();
  }
  function keydown(event: KeyboardEvent) {
    // A control inside that handled Escape (a menu, the composer's suggestions) keeps the panel open.
    if (open && !narrow && event.key === 'Escape' && !event.defaultPrevented) { event.preventDefault(); onClose(); }
  }
</script>

<svelte:window onpointerdown={pointerdown} onkeydown={keydown} />

<span bind:this={marker} hidden></span>
{#if open}
  {#if narrow}
    <Sheet open {label} {onClose} {header} maxHeight={sheetMaxHeight} class={sheetClass} expandable={sheetExpandable}
      bodyClass={bodyClass ?? ''} restoreFocusOnClose={false} {portalTarget}>{@render children()}</Sheet>
  {:else}
    <div bind:this={panel} role="dialog" aria-label={label} data-anchored-panel data-testid={testId}
      class="fixed z-[2147483103] flex flex-col rounded-xl border border-separator bg-elevated text-sm text-foreground shadow-overlay"
      style:left={`${position.left}px`} style:top={`${position.top}px`} style:width={`${position.width || width}px`}
      style:max-height={`${Math.max(0, (area.height || window.innerHeight) - 2 * MARGIN)}px`}>
      {#if position.arrow}
        <span aria-hidden="true" data-anchored-arrow={position.arrow.side}
          class="pointer-events-none absolute h-3 w-3 -translate-x-1/2 rotate-45 border-separator bg-elevated {position.arrow.side === 'top' ? '-top-1.5 border-l border-t' : '-bottom-1.5 border-b border-r'}"
          style:left={`${position.arrow.x}px`}></span>
      {/if}
      {#if header}<div class="shrink-0 rounded-t-xl border-b border-separator px-3 py-2">{@render header()}</div>{/if}
      <div class="flex min-h-0 flex-1 flex-col overflow-hidden rounded-b-xl">
        <div class="min-h-0 flex-1 {bodyClass ?? 'overflow-y-auto p-3'}">{@render children()}</div>
      </div>
    </div>
  {/if}
{/if}
