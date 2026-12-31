<script lang="ts">
  import type { Snippet } from 'svelte';
  import ChevronDown from 'lucide-svelte/icons/chevron-down';

  let { count, hasError, children }: { count: number; hasError: boolean; children: Snippet } = $props();
  let open = $state(false);

  // Opens when an error appears; the reader can still close it, and fixing the error does not close it.
  $effect(() => { if (hasError) open = true; });
</script>

<details bind:open class="group mt-4 border-t border-separator" data-testid="provider-model-list">
  <summary class="flex min-h-11 cursor-pointer select-none list-none items-center justify-between gap-2 rounded-md px-1 text-sm font-medium text-foreground focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent [&::-webkit-details-marker]:hidden">
    {count === 0 ? 'No models' : count === 1 ? '1 model' : `${count} models`}
    <ChevronDown aria-hidden="true" class="h-4 w-4 shrink-0 text-muted transition-transform group-open:rotate-180 motion-reduce:transition-none" />
  </summary>
  {@render children()}
</details>
