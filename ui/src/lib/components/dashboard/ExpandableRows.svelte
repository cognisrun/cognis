<script lang="ts">
  import type { Snippet } from 'svelte';

  import Button from '$lib/components/ui/Button.svelte';
  import { desktopLists } from '$lib/dashboard/desktop-lists';
  import { needsNextPage, scrollEdges } from '$lib/dashboard/list-bound';

  /** The height of one row of a dashboard list in px (49px minimum and a divider): what `rows` is measured in. The
   * root font size is not 16px, so rem would not match the rows. */
  const ROW_PX = 50;

  /**
   * A dashboard list's rows, with the one growth rule (`$lib/dashboard/list-bound`). On a desktop layout the
   * card has a fixed height from the start (`rows` rows and a peek of the next, or less when there are fewer
   * rows) and the rows scroll inside it at once. Elsewhere the list starts short and "Show more" expands it
   * once, to a bounded height with the same scrolling; "Show fewer" folds it back. In both, a fade marks each
   * edge that has more beyond it and reaching the end of the scroller loads the next server page. The page
   * itself never grows with the data.
   *
   * The scroller chains to the page at its ends (no scroll trap), and the expanded one is never taller than
   * 60% of the screen, so the page stays within reach beside it.
   */
  let {
    expanded = $bindable(false), overflowing = $bindable(false), canExpand, hasMore = false, loadingMore = false, stalled = false, label, testId,
    moreLabel = 'Show more', rows = 6, onNearEnd = () => undefined, children,
  }: {
    expanded?: boolean;
    /** Output: the rows are more than the scroller shows, so some are out of view. */
    overflowing?: boolean;
    /** Rows that fit the desktop card before it scrolls. */
    rows?: number;
    /** There is more to reveal; the control is hidden otherwise (unless expanded, so it can fold back). */
    canExpand: boolean;
    /** The server has further pages: reaching the end of the scroller loads the next one. */
    hasMore?: boolean;
    loadingMore?: boolean;
    /** The last page failed: no further page loads by itself until the owner retries. */
    stalled?: boolean;
    /** Accessible name of the scrolling region. */
    label: string;
    testId: string;
    moreLabel?: string;
    onNearEnd?: () => void;
    children: Snippet;
  } = $props();

  const inline = $derived($desktopLists);
  const scrolling = $derived(inline || expanded);
  let scroller = $state<HTMLElement | null>(null);
  let edges = $state({ before: false, after: false });

  function measure(): void {
    if (!scroller) return;
    edges = scrollEdges(scroller);
    overflowing = scroller.scrollHeight > scroller.clientHeight + 1;
    if (scrolling && hasMore && !loadingMore && !stalled && needsNextPage(scroller)) onNearEnd();
  }

  // A page that arrives, a row that changes height or a resized window can change what is scrollable.
  $effect(() => {
    if (!scrolling || !scroller) {
      overflowing = false;
      return;
    }
    const element = scroller;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    for (const child of Array.from(element.children)) observer.observe(child);
    // No sync measure: the observer reports each element once before the first paint, and reading the
    // layout here forces one while the rest of the dashboard is still being inserted.
    return () => observer.disconnect();
  });
  let measuredPaging = false;
  $effect(() => {
    void hasMore;
    void loadingMore;
    void stalled;
    // The first run is the mount, which the observer above covers.
    if (scrolling && measuredPaging) queueMicrotask(measure);
    measuredPaging = true;
  });
</script>

{#if scrolling}
  <!-- A scrollable region must be reachable by keyboard. -->
  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
  <div
    bind:this={scroller}
    class={`expandable-rows overflow-y-auto overscroll-y-auto ${inline ? '' : 'max-h-[min(32rem,60dvh)]'}`}
    style:max-height={inline ? `${(rows + 0.5) * ROW_PX}px` : undefined}
    data-edge-before={edges.before}
    data-edge-after={edges.after}
    data-testid={`${testId}-scroller`}
    role="group"
    aria-label={label}
    tabindex="0"
    onscroll={measure}
  >
    {@render children()}
  </div>
{:else}
  {@render children()}
{/if}
{#if !inline && (canExpand || expanded)}
  <Button variant="link" size="sm" class="w-full rounded-none border-t border-separator px-3 py-2 text-sm"
    aria-expanded={expanded} disabled={loadingMore && !expanded} data-testid={testId}
    onclick={() => { expanded = !expanded; }}>
    {expanded ? 'Show fewer' : loadingMore ? 'Loading…' : moreLabel}
  </Button>
{/if}

<style>
  .expandable-rows {
    /* A focused control scrolls clear of the faded edges, so its focus ring is not under the fade. */
    scroll-padding-block: 1.75rem;
    scrollbar-width: thin;
    scrollbar-color: rgb(var(--color-control-border)) transparent;
  }
  /* Rows fade out where more lie beyond the edge, so the card reads as scrollable. */
  .expandable-rows[data-edge-after='true'] {
    mask-image: linear-gradient(to bottom, black calc(100% - 1.75rem), transparent);
  }
  .expandable-rows[data-edge-before='true'] {
    mask-image: linear-gradient(to top, black calc(100% - 1.75rem), transparent);
  }
  .expandable-rows[data-edge-before='true'][data-edge-after='true'] {
    mask-image: linear-gradient(to bottom, transparent, black 1.75rem, black calc(100% - 1.75rem), transparent);
  }
  /* The scroller's own focus ring sits on its edges: no fade over it while it has keyboard focus. */
  .expandable-rows:focus-visible {
    mask-image: none;
    outline: 2px solid rgb(var(--color-accent));
    outline-offset: -2px;
  }
</style>
