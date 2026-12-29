<script lang="ts">
  import type { RichBlock } from '$lib/rich-deliverable';
  import { getActionsContext } from '../actions';

  /** An `action` block that is only its button; consecutive ones form one set of options (RichBlockList). */
  export let block: RichBlock;
  const actionState = getActionsContext()?.state;
  $: name = String(block.run);
  $: label = $actionState?.definitions[name]?.label || name;
</script>

<section class="rich-action-option" data-rich-block-type="action">
  {#if $actionState?.interactive}
    {#await import('../ActionControl.svelte') then module}<svelte:component this={module.default} {name} />{/await}
  {:else}
    <p class="label">{label}</p>
    <p class="note">Available in the live document.</p>
  {/if}
</section>

<style>
  .rich-action-option { min-width: 0; }
  .rich-action-option :global(.rich-action-form) { margin-top: 0; }
  .label { margin: 0; font-weight: 600; }
  .note { margin: .15rem 0 0; font-size: .8125rem; color: var(--rich-text-secondary); }
</style>
