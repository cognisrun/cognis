<script lang="ts">
  import type { Snippet } from 'svelte';
  import { getRenderBudget } from './progressive-render';

  let { block, children }: { block: unknown; children: Snippet } = $props();
  const budget = getRenderBudget();
  let shown = $state(false);
  // Admitted once, at mount; a block keeps rendering after its content changes.
  // svelte-ignore state_referenced_locally
  shown = !budget || budget.admit(block, () => { shown = true; });
</script>

{#if shown}{@render children()}{/if}
