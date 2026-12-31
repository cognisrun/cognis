<script lang="ts">
  import Globe from 'lucide-svelte/icons/globe';

  import { api } from '$lib/api/client';
  import SharedDocumentStar from '$lib/components/shared-documents/SharedDocumentStar.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import { incomingHref, incomingTitle } from '$lib/federation';
  import type { IncomingItem } from '$lib/types/api';
  import { onSharesChanged } from './shares-changed';

  /**
   * The documents of other instances that a Library search or the favorites find. Their titles are all
   * that this instance has of them. Nothing shows without a match. Mount only while federation is active.
   */
  let { query, starred }: { query: string; starred: boolean } = $props();
  let items = $state<IncomingItem[]>([]);

  $effect(() => {
    const wanted = { status: ['accepted' as const], kind: 'document' as const, query, starred: starred || undefined, limit: 50 };
    let live = true;
    const load = () => api.federation.items(wanted).then((page) => { if (live) items = page.items; }, () => undefined);
    void load();
    const stop = onSharesChanged(() => void load());
    return () => { live = false; stop(); };
  });

  function changed(item: IncomingItem) {
    items = starred && !item.starred ? items.filter((other) => other.item_id !== item.item_id)
      : items.map((other) => (other.item_id === item.item_id ? item : other));
  }
</script>

{#if items.length}
  <section aria-label="From other instances" data-testid="shared-matches" class="space-y-2">
    <h2 class="text-sm font-semibold text-foreground">From other instances</h2>
    <Card class="overflow-hidden">
      <ul class="divide-y divide-separator">
        {#each items as item (item.item_id)}
          <li class="flex items-center gap-3 px-4 py-2">
            <Globe size={18} class="shrink-0 text-accent" aria-hidden="true" />
            <!-- Not preloaded on hover: opening the item tells its sender. -->
            <a href={incomingHref(item)} data-sveltekit-preload-data="off" class="min-w-0 flex-1 py-1 text-sm hover:underline">
              <bdi class="line-clamp-2 font-medium text-strong [overflow-wrap:anywhere]">{incomingTitle(item)}</bdi>
              <span class="block truncate text-xs text-muted">Shared by <bdi>{item.owner.display_name}</bdi> <bdi>{item.owner.handle}</bdi></span>
            </a>
            <SharedDocumentStar {item} onChange={changed} />
          </li>
        {/each}
      </ul>
    </Card>
  </section>
{/if}
