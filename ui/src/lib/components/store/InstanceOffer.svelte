<script lang="ts">
  import { api } from '$lib/api/client';
  import Panel from '$lib/components/ui/Panel.svelte';
  import Switch from '$lib/components/ui/Switch.svelte';
  import { lifecycleFailure } from '$lib/store-lifecycle';
  import type { StoreProduct } from '$lib/types/api';

  /** For the person who published the app: whether people on trusted Cognis instances can get it. */
  let { product, onChanged }: {
    product: StoreProduct;
    /** The offer changed, or what was shown is out of date: the page reads the product again and says `notice`. */
    onChanged: (notice: string) => void;
  } = $props();

  let busy = $state(false);
  let error = $state('');
  const offered = $derived(product.offered_to_instances === true);
  const visible = $derived(product.publisher_visibility?.visibility === 'everyone');

  async function change(next: boolean): Promise<void> {
    if (busy) return;
    busy = true; error = '';
    try {
      await api.store.setOffered(product.package_id, next);
      onChanged(next ? 'People on trusted instances can get this app now.' : 'This app is no longer offered on other instances.');
    } catch (caught) {
      const failure = lifecycleFailure(caught, 'offer');
      error = failure.message;
      if (failure.refetch) onChanged('');
    } finally {
      busy = false;
    }
  }
</script>

<Panel title="Other Cognis instances">
  <div class="space-y-2 text-sm" data-testid="instance-offer">
    <div class="flex min-h-11 items-center justify-between gap-4">
      <label for="offer-to-instances" class="min-w-0 text-base text-foreground">Offer on trusted instances</label>
      <Switch id="offer-to-instances" checked={offered} disabled={busy || (!visible && !offered)} describedby="offer-to-instances-hint"
        onchange={(next) => void change(next)} />
    </div>
    <p id="offer-to-instances-hint" class="m-0 text-muted">
      {#if visible || offered}People there can get their own copy, with your name on it. Their data stays with them.
      {:else}Let everyone in this Cognis see the app first.{/if}
    </p>
    {#if error}<p class="m-0 text-danger" role="alert">{error}</p>{/if}
  </div>
</Panel>
