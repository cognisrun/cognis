<script lang="ts">
  import { tick, untrack } from 'svelte';
  import Globe from 'lucide-svelte/icons/globe';

  import { api, asApiError } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import { confirmAction } from '$lib/stores/confirm';
  import type { FederationBlock } from '$lib/types/api';
  import RemoteIdentity from './RemoteIdentity.svelte';

  /** Whom the person blocked on other instances. Mount only while federation is active. */
  const uid = $props.id();

  let blocks = $state<FederationBlock[] | null>(null);
  let loadError = $state('');
  let error = $state('');
  let busy = $state(false);
  let announcement = $state('');
  let heading = $state<HTMLElement>();
  let generation = 0;

  const name = (block: FederationBlock) => block.person ? block.person.handle : `everyone on ${block.instance}`;

  async function load(): Promise<void> {
    const current = ++generation;
    loadError = '';
    try {
      const found = await api.federation.blocks();
      if (current === generation) blocks = found;
    } catch (caught) {
      if (current === generation) loadError = asApiError(caught).message;
    }
  }

  $effect(() => {
    untrack(() => void load());
    return () => { generation += 1; };
  });

  async function unblock(block: FederationBlock): Promise<void> {
    const confirmed = await confirmAction({
      title: `Unblock ${name(block)}?`,
      message: 'New shares from there can reach you again. Declined shares stay declined.',
      confirmLabel: 'Unblock',
      variant: 'primary'
    });
    if (!confirmed || busy) return;
    busy = true;
    error = '';
    announcement = '';
    try {
      await api.federation.removeBlock(block.block_id);
      announcement = `Unblocked ${name(block)}. Declined shares stay declined.`;
      await load();
      await tick();
      heading?.focus();
    } catch (caught) {
      error = asApiError(caught).message;
      await load();
    } finally {
      busy = false;
    }
  }
</script>

<section class="space-y-2" aria-labelledby={`${uid}-heading`} data-testid="federation-blocks">
  <h3 bind:this={heading} id={`${uid}-heading`} tabindex="-1" class="text-sm font-medium text-foreground focus-visible:outline-none">Blocked on other instances</h3>
  <p role="status" class="sr-only">{announcement}</p>
  {#if loadError}
    <p role="alert" class="text-sm text-danger">Could not load your blocks: {loadError}</p>
    <Button variant="secondary" size="sm" onclick={load}>Try again</Button>
  {:else if blocks === null}
    <p role="status" class="text-sm text-muted">Loading…</p>
  {:else if blocks.length === 0}
    <p class="text-sm text-muted">You have not blocked anyone.</p>
  {:else}
    <ul class="divide-y divide-separator rounded-xl border border-separator">
      {#each blocks as block (block.block_id)}
        {@const label = `${uid}-${block.block_id}`}
        <li class="flex items-center gap-2 px-3 py-2.5">
          <div id={label} class="min-w-0 flex-1">
            {#if block.person}
              <RemoteIdentity person={block.person} />
            {:else}
              <span class="flex min-w-0 items-center gap-2.5">
                <span aria-hidden="true" class="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-inset text-secondary"><Globe size={16} /></span>
                <span class="min-w-0 text-sm text-foreground">
                  <span class="block font-medium [overflow-wrap:anywhere]">Everyone on {block.instance}</span>
                  <span class="block text-xs text-muted">Whole instance</span>
                </span>
              </span>
            {/if}
          </div>
          <Button variant="ghost" size="sm" class="shrink-0" disabled={busy} aria-describedby={label} onclick={() => void unblock(block)}>Unblock</Button>
        </li>
      {/each}
    </ul>
    <p class="text-xs text-muted">Declined shares stay declined after you unblock.</p>
  {/if}
  {#if error}<p role="alert" class="text-sm text-danger">{error}</p>{/if}
</section>
