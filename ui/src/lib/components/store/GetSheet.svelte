<script lang="ts">
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import { lifecycleFailure, versionOf } from '$lib/store-lifecycle';
  import type { StoreProduct } from '$lib/types/api';
  import CapabilityList from './CapabilityList.svelte';
  import RemotePublisher from './RemotePublisher.svelte';

  /**
   * Getting an app is a decision each person makes for themselves. The sheet says what the app can do and,
   * when it runs its own programs, who wrote it; only then does Get add it.
   */
  let { open, product, onClose, onGot, onStale }: {
    open: boolean;
    product: StoreProduct;
    onClose: () => void;
    /** The product as it is now, once the app is added. */
    onGot: (product: StoreProduct) => void;
    /** What the sheet showed is out of date: the page reads the product again. */
    onStale: () => void;
  } = $props();

  let busy = $state(false);
  let error = $state('');
  let generation = 0;

  $effect(() => {
    if (!open) return;
    generation += 1;
    error = ''; busy = false;
  });

  async function get(): Promise<void> {
    if (busy) return;
    const mine = generation;
    busy = true; error = '';
    try {
      // Binds Get to the release this sheet shows: a store whose release changed meanwhile is refused, not installed.
      const digest = versionOf(product, product.latest_version)?.release_digest;
      const updated = await api.store.install(product.package_id, {
        version: product.latest_version, audience: { type: 'user' }, ...(digest ? { release_digest: digest } : {}),
      });
      // The app is added whatever happened to the sheet meanwhile: the page must show it.
      onGot(updated);
    } catch (caught) {
      const failure = lifecycleFailure(caught, 'get');
      if (mine === generation) error = failure.message;
      if (failure.refetch) onStale();
    } finally {
      if (mine === generation) busy = false;
    }
  }
</script>

<Sheet {open} {onClose} side="center" label={`Get ${product.name}`} dismissible={!busy}>
  {#snippet header()}<h2 class="m-0 text-base font-semibold text-foreground">Get “{product.name}”</h2>{/snippet}
  <div class="space-y-4 text-sm">
    {#if product.remote}
      <p class="m-0 text-secondary" data-testid="get-remote">
        Made by <RemotePublisher listing={product} />. Cognis Store has not reviewed it. You get your own copy, and your data stays here.
      </p>
    {/if}
    {#if product.executable}
      <p class="m-0 rounded-xl border border-warning-border bg-warning-subtle p-3 text-foreground" data-testid="get-trust">
        This app runs its own programs on your agents’ computer. Get it only if you trust {product.publisher.name}.
      </p>
    {/if}
    <div class="space-y-2">
      <h3 class="m-0 text-sm font-semibold text-foreground">What it can do</h3>
      {#if product.capabilities.length}
        <CapabilityList capabilities={product.capabilities} label="What it can do after you get it" />
      {:else if product.executable}
        <p class="m-0 text-secondary">Nothing else is listed.</p>
      {:else}
        <p class="m-0 text-secondary">It only adds instructions for your agents.</p>
      {/if}
    </div>
    {#if error}<p class="m-0 text-danger" role="alert">{error}</p>{/if}
  </div>
  {#snippet footer()}
    <Button variant="secondary" onclick={onClose} disabled={busy}>Cancel</Button>
    <!-- Stays focusable while it works, so the sheet's focus trap always has a control; a second press does nothing. -->
    <Button onclick={() => void get()} aria-busy={busy}>{busy ? 'Getting…' : 'Get'}</Button>
  {/snippet}
</Sheet>
