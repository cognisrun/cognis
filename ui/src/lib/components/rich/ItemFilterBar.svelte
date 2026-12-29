<script lang="ts">
  /**
   * Puts what stands right before the `item_filter` inside its bar: the page's param filters in its
   * panel, and the page's own buttons at its end.
   */
  import type { Snippet } from 'svelte';
  import { setBarLauncher, setLeadingFilters, type LeadingFilters } from '$lib/items/page-filter';

  let { filters, params, launcher, children }: {
    filters: Snippet; params: LeadingFilters['params']; launcher?: Snippet; children: Snippet;
  } = $props();
  setLeadingFilters(() => (params.length ? { controls: filters, params } : undefined));
  setBarLauncher(() => launcher);
</script>

{@render children()}
