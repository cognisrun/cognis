<script lang="ts">
  /**
   * The live work under one place of a document (a follow-up, a row, the action panel).
   * Reads the shared `workItems` store for the origin and loads the cards only once there
   * is work to show, so documents without work never download them.
   */
  import { readable } from 'svelte/store';
  import { workItemsFor, type ShownWorkItem, type WorkOriginRef } from '$lib/stores/workItems';
  import { getRichViewerContext } from '$lib/components/rich/viewer-context';
  import type { WorkLanguage } from './work-item-view';

  let { origin, match, compact = false, label }: {
    origin: WorkOriginRef | null;
    match: (item: ShownWorkItem) => boolean;
    compact?: boolean; label?: string;
  } = $props();
  // The document's declared language (app packages); the Cognis UI itself is English.
  const viewer = getRichViewerContext();
  const language: WorkLanguage = viewer?.language() ?? 'en';

  // Keyed by value: a parent passing a fresh origin object must not resubscribe.
  const key = $derived(origin?.id ? JSON.stringify([origin.type, origin.id]) : '');
  const source = $derived.by(() => {
    if (!key) return readable<ShownWorkItem[]>([]);
    const [type, id] = JSON.parse(key) as [WorkOriginRef['type'], string];
    return workItemsFor({ type, id });
  });
  const items = $derived($source.filter(match));
  let Cards = $state<typeof import('./WorkItemCards.svelte').default | null>(null);
  $effect(() => {
    if (items.length && !Cards) void import('./WorkItemCards.svelte').then((module) => { Cards = module.default; });
  });
</script>

{#if Cards && items.length}
  <Cards {items} {language} {compact} {label} />
{/if}
