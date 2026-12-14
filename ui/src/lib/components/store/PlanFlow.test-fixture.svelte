<script lang="ts">
  import { fixture } from '$lib/packages.fixtures';
  import type { PackagePlanResult } from '$lib/types/api';

  /** Stands in for PlanFlow: the buttons report the recorded outcomes of an apply, as PlanReview does. */
  let { onApplied }: { onApplied?: (result: PackagePlanResult) => void } = $props();
  const outcomes = fixture((all) => all.apply) as Record<string, PackagePlanResult>;
</script>

{#each Object.entries(outcomes) as [name, result] (name)}
  <button type="button" onclick={() => onApplied?.(result)}>Apply {name}</button>
{/each}
