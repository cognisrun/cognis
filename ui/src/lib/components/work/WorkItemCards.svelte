<script lang="ts">
  /**
   * The work under one place of a document: live cards, newest change first. Finished
   * work stays visible for 24 h, then folds behind "Dokončeno · zobrazit".
   */
  import { workClock, type ShownWorkItem } from '$lib/stores/workItems';
  import Button from '$lib/components/ui/Button.svelte';
  import WorkItemCard from './WorkItemCard.svelte';
  import { splitFinished, workCopy, type WorkLanguage } from './work-item-view';

  let { items, language = 'en', compact = false, label }: {
    items: ShownWorkItem[]; language?: WorkLanguage; compact?: boolean; label?: string;
  } = $props();

  const copy = $derived(workCopy(language));
  // Read the time again whenever the items change, not only on the shared clock's tick.
  const now = $derived.by(() => { void items; void $workClock; return Date.now(); });
  const parts = $derived(splitFinished(items, now));
  let unfolded = $state(false);
</script>

{#if items.length}
  <div class="work-cards" class:compact role="group" aria-label={label ?? copy.work}>
    {#each parts.shown as item (item.id)}
      <WorkItemCard {item} {language} {compact} {now} />
    {/each}
    {#if parts.folded.length}
      {#if unfolded}
        {#each parts.folded as item (item.id)}
          <WorkItemCard {item} {language} compact {now} />
        {/each}
        <Button variant="link" size="inline" class="work-fold" onclick={() => { unfolded = false; }}>{copy.hide}</Button>
      {:else}
        <Button variant="link" size="inline" class="work-fold" onclick={() => { unfolded = true; }}>{copy.finishedLink(parts.folded.length)}</Button>
      {/if}
    {/if}
  </div>
{/if}

<style>
  .work-cards { display: flex; flex-direction: column; gap: .5rem; margin-top: .5rem; }
  .work-cards.compact { gap: 0; margin-top: 0; }
  .work-cards :global(.work-fold) { align-self: flex-start; font-size: .8125rem; font-weight: 600; }
</style>
