<script lang="ts">
  import type { Snippet } from 'svelte';
  import ChevronLeft from 'lucide-svelte/icons/chevron-left';
  import ChevronRight from 'lucide-svelte/icons/chevron-right';
  export interface AccessibleTab {
    id: string;
    label: string;
    count?: number;
    suffix?: string;
  }

  let {
    tabs,
    activeId,
    idPrefix,
    ariaLabel,
    onChange,
    onReselect,
    sticky = false,
    edgeFade = true,
    divider = true,
    scrollCue = false,
    cueLabelStart = 'Show earlier tabs',
    cueLabelEnd = 'Show more tabs',
    testIdPrefix = 'tab',
    tabLabel,
  } = $props<{
    tabs: AccessibleTab[];
    activeId: string;
    idPrefix: string;
    ariaLabel: string;
    onChange: (id: string) => void;
    onReselect?: (id: string) => void;
    sticky?: boolean;
    edgeFade?: boolean;
    divider?: boolean;
    /** A row that scrolls sideways shows a button at the edge where more tabs wait. */
    scrollCue?: boolean;
    cueLabelStart?: string;
    cueLabelEnd?: string;
    testIdPrefix?: string;
    tabLabel?: Snippet<[AccessibleTab]>;
  }>();

  // About the visible width, less the faded edges the cues sit on, so the tab cut at one edge comes out whole.
  function scrollByPage(direction: 1 | -1): void {
    if (!scroller) return;
    const reduce = typeof matchMedia !== 'undefined' && matchMedia('(prefers-reduced-motion: reduce)').matches;
    scroller.scrollBy({ left: direction * Math.max(120, scroller.clientWidth - 96), behavior: reduce ? 'auto' : 'smooth' });
  }

  // Room kept beside the selected tab so its neighbour shows and the row reads as scrollable.
  const NEIGHBOUR_PEEK = 32;
  // The button at the edge covers more than that.
  const CUE_ROOM = 48;

  let scroller = $state<HTMLDivElement | null>(null);
  // A row scrolled to the selected tab hides the first tabs; fade the left
  // edge so the clipped label reads as more tabs, not a cut-off word.
  let scrolledFromStart = $state(false);
  let moreAfter = $state(false);

  // Scrolling only repaints (the cues and the edge fades); nothing here may change the row's layout, or the
  // resize observer below would pull the row back to the selected tab in the middle of a swipe.
  function measure(): void {
    if (!scroller) return;
    scrolledFromStart = scroller.scrollLeft > 1;
    moreAfter = scroller.scrollLeft < scroller.scrollWidth - scroller.clientWidth - 1;
  }

  // On a narrow screen the row scrolls sideways: keep the selected tab fully in view
  // (this row only; the page itself does not move). Both rects are viewport based, so
  // the result holds however far the row is already scrolled.
  function revealActive(): void {
    const active = scroller?.querySelector<HTMLElement>('[aria-selected="true"]');
    if (!scroller || !active) return;
    const tab = active.getBoundingClientRect();
    const row = scroller.getBoundingClientRect();
    const peek = Math.max(0, Math.min(scrollCue ? CUE_ROOM : NEIGHBOUR_PEEK, (row.width - tab.width) / 2));
    if (tab.left < row.left + peek) scroller.scrollLeft += tab.left - row.left - peek;
    else if (tab.right > row.right - peek) scroller.scrollLeft += tab.right - row.right + peek;
    measure();
  }

  $effect(() => {
    void activeId;
    void tabs;
    revealActive();
  });

  // Fonts and the viewport change tab widths after the first layout. Only a real size change reveals the
  // selected tab again; a size the row already had (the observer's first call) leaves the reader's scroll alone.
  $effect(() => {
    const row = scroller;
    if (!row || typeof ResizeObserver === 'undefined') return;
    const sizes = new WeakMap<Element, number>();
    const observer = new ResizeObserver(entries => {
      let changed = false;
      for (const entry of entries) {
        const width = entry.contentRect.width;
        if (sizes.has(entry.target) && sizes.get(entry.target) !== width) changed = true;
        sizes.set(entry.target, width);
      }
      if (changed) revealActive(); else measure();
    });
    observer.observe(row);
    if (row.firstElementChild) observer.observe(row.firstElementChild);
    return () => observer.disconnect();
  });

  function selectAt(index: number): void {
    const tab = tabs[index];
    if (!tab) return;
    onChange(tab.id);
    requestAnimationFrame(() => document.getElementById(`${idPrefix}-tab-${tab.id}`)?.focus());
  }

  function onKeydown(event: KeyboardEvent, index: number): void {
    let next = index;
    if (event.key === 'ArrowRight') next = (index + 1) % tabs.length;
    else if (event.key === 'ArrowLeft') next = (index - 1 + tabs.length) % tabs.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = tabs.length - 1;
    else return;
    event.preventDefault();
    selectAt(next);
  }
</script>

<div class={`${sticky ? 'sticky top-0 z-20 bg-chrome/95 material-chrome' : ''} relative ${divider ? 'border-b border-separator' : ''}`}>
  <div bind:this={scroller} class="tabs-scroll overflow-x-auto [scrollbar-width:none]" role="tablist" aria-label={ariaLabel}
    data-more-before={scrolledFromStart} data-more-after={moreAfter}
    onscroll={measure}>
    <div class={`tabs-track flex min-w-max gap-1 ${edgeFade ? 'pr-8' : ''}`}>
      {#each tabs as tab, index (tab.id)}
        <button
          id={`${idPrefix}-tab-${tab.id}`}
          type="button"
          role="tab"
          aria-selected={activeId === tab.id}
          aria-controls={`${idPrefix}-panel-${tab.id}`}
          tabindex={activeId === tab.id ? 0 : -1}
          class={`inline-flex min-h-10 items-center gap-2 rounded-t-lg border-b-2 px-3 text-xs font-medium transition ${activeId === tab.id ? 'border-accent bg-accent-subtle text-accent' : 'border-transparent text-muted hover:bg-raised/60 hover:text-foreground'}`}
          onclick={() => activeId === tab.id && onReselect ? onReselect(tab.id) : onChange(tab.id)}
          onkeydown={(event) => onKeydown(event, index)}
          data-testid={`${testIdPrefix}-${tab.id}`}
        >
           {#if tabLabel}{@render tabLabel(tab)}{:else}{tab.label}{/if}
          {#if tab.count !== undefined}
            <span class="rounded-full bg-raised px-1.5 py-0.5 text-[10px] tabular-nums">{tab.count}</span>
          {/if}
          {#if tab.suffix}<span class="font-mono text-[10px]">{tab.suffix}</span>{/if}
        </button>
      {/each}
    </div>
  </div>
  <!-- The fade alone reads as a clipped label when a tab ends at the edge: a button says that more tabs wait. -->
  {#if scrollCue && scrolledFromStart}
    <button type="button" class="tabs-cue start" tabindex="-1" aria-label={cueLabelStart} data-testid="tabs-cue-start" onclick={() => scrollByPage(-1)}><ChevronLeft size={18} aria-hidden="true" /></button>
  {/if}
  {#if scrollCue && moreAfter}
    <button type="button" class="tabs-cue end" tabindex="-1" aria-label={cueLabelEnd} data-testid="tabs-cue-end" onclick={() => scrollByPage(1)}><ChevronRight size={18} aria-hidden="true" /></button>
  {/if}
  {#if edgeFade && scrolledFromStart}
    <div class="pointer-events-none absolute inset-y-0 left-0 w-8 bg-gradient-to-r from-chrome to-transparent" aria-hidden="true" data-testid="tabs-edge-fade-start"></div>
  {/if}
  {#if edgeFade}
    <div class="pointer-events-none absolute inset-y-0 right-0 w-8 bg-gradient-to-l from-chrome to-transparent" aria-hidden="true" data-testid="tabs-edge-fade"></div>
  {/if}
</div>

<style>
  .tabs-scroll::-webkit-scrollbar { display: none; width: 0; height: 0; }
  .tabs-cue {
    position: absolute; top: 50%; z-index: 2; display: grid; place-items: center; width: 2.25rem; height: 2.25rem; margin-top: -1.125rem;
    border: 1px solid rgb(var(--color-separator)); border-radius: 999px; background: rgb(var(--color-elevated)); color: rgb(var(--color-foreground));
    box-shadow: var(--shadow-card);
  }
  .tabs-cue:focus-visible { outline: 2px solid rgb(var(--color-accent)); outline-offset: 2px; }
  .tabs-cue.end { right: .25rem; }
  .tabs-cue.start { left: .25rem; }
  @media (pointer: coarse) { .tabs-cue::after { content: ''; position: absolute; inset: -.3125rem; } }
</style>
