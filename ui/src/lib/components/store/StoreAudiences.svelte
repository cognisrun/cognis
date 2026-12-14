<script lang="ts">
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import { audienceKey, audienceRequest, lifecycleFailure } from '$lib/store-lifecycle';
  import type { StoreAudience, StoreProduct } from '$lib/types/api';

  /** Who has the app: the person, projects they can see and everyone, each with the version and, where allowed, Remove. */
  let { product, onChanged }: {
    product: StoreProduct;
    /** Something changed, or what was shown is out of date: the page reads the product again and says `notice`. */
    onChanged: (notice: string) => void;
  } = $props();

  let target = $state<StoreAudience | null>(null);
  let open = $state(false);
  let busy = $state(false);
  let error = $state('');

  const asking = (item: StoreAudience): string => (item.audience.type === 'user'
    ? `Remove ${product.name} for you?`
    : `Remove ${product.name} from ${item.label}?`);
  const consequence = (item: StoreAudience): string => (item.audience.type === 'user'
    ? 'You will no longer be able to use it. Setups of yours that use it must be removed first.'
    : 'People there will no longer find it. Setups that use it through this audience must be removed first.');

  function ask(item: StoreAudience): void {
    target = item; error = ''; busy = false; open = true;
  }

  async function remove(): Promise<void> {
    if (busy || !target) return;
    const removing = target;
    busy = true; error = '';
    try {
      await api.store.remove(product.package_id, { audience: audienceRequest(removing.audience) });
      open = false;
      onChanged(removing.audience.type === 'user' ? 'Removed for you.' : `Removed from ${removing.label}.`);
    } catch (caught) {
      const failure = lifecycleFailure(caught, 'remove');
      error = failure.message;
      // The page reads the product again; the explanation stays here beside the button that was pressed.
      if (failure.refetch) onChanged('');
    } finally {
      busy = false;
    }
  }
</script>

{#if product.audiences.length}
  <div class="mt-4 space-y-2 border-t border-separator pt-3" data-testid="store-audiences">
    <h3 class="m-0 text-sm font-semibold text-foreground">Who has it</h3>
    <ul class="divide-y divide-separator" aria-label="Who has it">
      {#each product.audiences as item (audienceKey(item.audience))}
        <li class="flex min-w-0 flex-wrap items-center justify-between gap-x-3 gap-y-1 py-2" data-testid="store-audience">
          <div class="min-w-0">
            <p class="m-0 text-sm font-medium text-foreground [overflow-wrap:anywhere]">{item.label}</p>
            <p class="m-0 text-xs text-muted">
              Version <span class="font-mono">{item.version}</span>{#if item.pending_version}<span>&nbsp;· Update to <span class="font-mono">{item.pending_version}</span> needs your OK</span>{/if}
            </p>
          </div>
          {#if item.can_manage}
            <Button size="sm" variant="ghost" aria-label={`Remove from ${item.label}`} onclick={() => ask(item)}>Remove</Button>
          {/if}
        </li>
      {/each}
    </ul>
  </div>
{/if}

<Sheet {open} onClose={() => { if (!busy) open = false; }} side="center" label="Remove the app" dismissible={!busy}>
  {#snippet header()}<h2 class="m-0 text-base font-semibold text-foreground">{target ? asking(target) : 'Remove'}</h2>{/snippet}
  <div class="space-y-3 text-sm">
    {#if target}<p class="m-0 text-secondary">{consequence(target)}</p>{/if}
    {#if error}<p class="m-0 text-danger" role="alert">{error}</p>{/if}
  </div>
  {#snippet footer()}
    <Button variant="secondary" onclick={() => { open = false; }} disabled={busy}>Cancel</Button>
    <Button variant="danger" onclick={() => void remove()} aria-busy={busy}>{busy ? 'Removing…' : 'Remove'}</Button>
  {/snippet}
</Sheet>
