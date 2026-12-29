<script lang="ts">
  import { blockTitle, type RichBlock } from '$lib/rich-deliverable';
  import { getActionsContext, type TableRowAction } from '../actions';
  import { actionIcon } from '../action-icons';
  import { getRichViewerContext } from '../viewer-context';
  import CopyTextButton from '../CopyTextButton.svelte';

  /** A panel of action buttons; each opens its form in a dialog or bottom sheet. */
  export let block: RichBlock;
  type Launcher = { run: string; label?: string; icon?: TableRowAction['icon'] };
  const actionState = getActionsContext()?.state;
  const viewer = getRichViewerContext();
  $: title = blockTitle(block);
  $: items = (Array.isArray(block.items) ? block.items : []).filter((item): item is Launcher =>
    !!item && typeof item === 'object' && typeof (item as Launcher).run === 'string');
  $: labelOf = (item: Launcher) => item.label || $actionState?.definitions[item.run]?.label || item.run;
  // Copying changes nothing, so it also works for a reader who cannot act.
  $: copies = 'copy_text' in block;
  $: copyText = typeof block.copy_text === 'string' ? block.copy_text : '';
  $: runs = items.length > 0 && Boolean($actionState?.interactive);
</script>

<section class="rich-actions-block" data-rich-block-type="actions">
  {#if title}<h3 class="text-sm font-semibold text-secondary">{title}</h3>{/if}
  {#if runs || copies}
    <div class="launchers">
      {#if runs}
        {#await import('../ActionControl.svelte') then module}
          {#each items as item, index (index)}
            {#await actionIcon(item.icon) then icon}
              <svelte:component this={module.default} name={item.run} launcher icon={icon.default} triggerLabel={labelOf(item)} />
            {/await}
          {/each}
        {/await}
      {/if}
      {#if copies}<CopyTextButton text={copyText} cs={viewer?.language() === 'cs'} />{/if}
    </div>
  {/if}
  {#if !runs && (items.length || !copies)}
    <ul class="text-sm text-secondary">
      {#each items as item, index (index)}<li>{labelOf(item)}</li>{/each}
    </ul>
    <p class="text-xs text-muted">Available in the live document.</p>
  {/if}
</section>

<style>
  .rich-actions-block { display: flex; flex-direction: column; gap: .5rem; min-width: 0; }
  .launchers { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem 1rem; }
  ul { margin: 0; padding-inline-start: 1.1rem; list-style: disc; }
</style>
