<script lang="ts">
  // One lazy chunk for `proposal` and `work_list`: a single loader entry keeps the initial
  // standalone bundle within its budget.
  import ProposalBlock from './ProposalBlock.svelte';
  import WorkListBlock from './WorkListBlock.svelte';
  import type { RichBlock } from '$lib/rich-deliverable';

  let { block }: { block: RichBlock } = $props();
</script>

{#if block.type === 'work_list'}<WorkListBlock {block} />{:else}<ProposalBlock {block} />{/if}
