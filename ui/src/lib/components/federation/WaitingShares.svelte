<script lang="ts">
  import { untrack } from 'svelte';
  import Globe from 'lucide-svelte/icons/globe';

  import { goto } from '$app/navigation';
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import { SHARED_WITH_ME_HREF } from '$lib/federation';
  import { onSharesChanged } from './shares-changed';

  /** Says in the Library that shares wait for an answer. Mount only while federation is active. */
  let count = $state(0);
  let generation = 0;

  async function load(): Promise<void> {
    const current = ++generation;
    try {
      const page = await api.federation.items({ status: ['pending'], limit: 1 });
      if (current === generation) count = page.pending_count;
    } catch {
      // Only a pointer to the list, which reports its own failures.
      if (current === generation) count = 0;
    }
  }

  $effect(() => {
    untrack(() => void load());
    const stop = onSharesChanged(() => void load());
    return () => {
      generation += 1;
      stop();
    };
  });
</script>

{#if count}
  <div data-testid="waiting-shares">
    <Card class="flex items-center gap-3 px-4 py-2.5">
      <Globe size={18} class="shrink-0 text-accent" aria-hidden="true" />
      <p class="min-w-0 flex-1 text-sm text-foreground">
        {count === 1 ? '1 share from another instance is waiting for you.' : `${count} shares from other instances are waiting for you.`}
      </p>
      <Button variant="secondary" size="sm" class="shrink-0" onclick={() => void goto(SHARED_WITH_ME_HREF, { keepFocus: true })}>Review</Button>
    </Card>
  </div>
{/if}
