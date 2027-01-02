<script lang="ts">
  import type { Snippet } from 'svelte';

  /** An inset grouped list, as in iOS settings: a quiet heading, one surface, hairlines. */
  let { heading = '', footnote = '', children }: { heading?: string; footnote?: string; children: Snippet } = $props();
</script>

<section aria-label={heading || undefined}>
  {#if heading}<h2 class="mb-1.5 px-4 text-xs font-medium text-muted">{heading}</h2>{/if}
  <ul class="divide-y divide-separator overflow-hidden rounded-2xl bg-surface">
    {@render children()}
  </ul>
  {#if footnote}<p class="mt-1.5 px-4 text-xs text-muted">{footnote}</p>{/if}
</section>
