<script lang="ts">
  /**
   * A row's priority as a small glyph: three bars filled by level, and a filled square with an
   * exclamation mark for urgent. No pill and no colour beyond urgent's; the label is for assistive tech.
   */
  import type { ItemPriority } from '$lib/items/types';

  let { priority, label }: { priority: ItemPriority | null; label: string } = $props();
  const filled = $derived(priority === 'high' ? 3 : priority === 'normal' ? 2 : priority === 'low' ? 1 : 0);
</script>

<span class="priority-glyph" class:urgent={priority === 'urgent'} class:none={!priority} role="img" aria-label={label} title={label}
  data-priority={priority ?? ''}>
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
    {#if priority === 'urgent'}
      <rect x="1.5" y="1.5" width="13" height="13" rx="3" fill="currentColor" />
      <rect x="7.1" y="4" width="1.8" height="5" rx=".9" class="mark" />
      <circle cx="8" cy="11.4" r="1" class="mark" />
    {:else}
      {#each [0, 1, 2] as bar (bar)}
        <rect x={2 + bar * 4.5} y={10 - bar * 3.5} width="3" height={4 + bar * 3.5} rx="1"
          fill="currentColor" opacity={bar < filled ? 1 : .28} />
      {/each}
    {/if}
  </svg>
</span>

<style>
  .priority-glyph { display: inline-flex; flex: none; width: 14px; height: 14px; color: var(--item-text, currentColor); opacity: .8; }
  .priority-glyph.none { opacity: .35; }
  .mark { fill: var(--item-surface, rgb(var(--color-surface))); }
  .priority-glyph.urgent { color: var(--item-warning, rgb(var(--color-warning))); opacity: 1; }
</style>
