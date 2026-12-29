<script lang="ts">
  import ChevronLeft from 'lucide-svelte/icons/chevron-left';
  import ChevronRight from 'lucide-svelte/icons/chevron-right';
  import type { Snippet } from 'svelte';
  import '$lib/dashboard/hscroll.css';

  /**
   * Frames one `use:hscroll` scroller with a faint chevron inside each edge fade that still has content
   * beyond it (`hscroll.css` shows the one on the side `data-hscroll` names). The chevrons overlay the
   * scroller and take no space: the layout is the same with and without overflow. A press scrolls one page;
   * on touch they are purely visual, as swiping already scrolls.
   */
  let { class: className = '', children }: { class?: string; children: Snippet } = $props();
  let frame = $state<HTMLElement | null>(null);

  function page(direction: -1 | 1): void {
    const scroller = frame?.querySelector<HTMLElement>(':scope > [data-hscroll]');
    if (!scroller) return;
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
    scroller.scrollBy({ left: direction * scroller.clientWidth * 0.8, behavior: reduced ? 'auto' : 'smooth' });
  }
</script>

<div bind:this={frame} class={`hscroll-frame ${className}`}>
  {@render children()}
  <button type="button" class="hscroll-hint hscroll-hint--start" tabindex="-1" aria-hidden="true" data-testid="hscroll-hint-start" onclick={() => page(-1)}>
    <ChevronLeft class="h-3 w-3" aria-hidden="true" />
  </button>
  <button type="button" class="hscroll-hint hscroll-hint--end" tabindex="-1" aria-hidden="true" data-testid="hscroll-hint-end" onclick={() => page(1)}>
    <ChevronRight class="h-3 w-3" aria-hidden="true" />
  </button>
</div>
