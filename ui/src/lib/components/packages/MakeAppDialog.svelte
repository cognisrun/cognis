<script lang="ts">
  import { untrack } from 'svelte';
  import { api } from '$lib/api/client';
  import BlockingDialog from '$lib/components/ui/BlockingDialog.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { adoptedKindLabel, adoptionSummary, planFailure } from '$lib/packages';
  import type { PackageAppObject, PackageMakeAppPreview, PackagePlan } from '$lib/types/api';

  /**
   * "Make this an app" for one of the person's Rich documents: one sentence of what the app
   * keeps, one button. What exactly it adopts (kinds and IDs), the workflows and schedules
   * that only mention its data (left out unless ticked) and what stays out wait under Details.
   * The plan the button applies must adopt exactly what was shown, or nothing is applied.
   */
  let { documentId, onClose, onMade }: {
    documentId: string;
    onClose: () => void;
    onMade?: (configurationId: string) => void;
  } = $props();

  let preview = $state.raw<PackageMakeAppPreview | null>(null);
  let loadError = $state('');
  let error = $state('');
  let busy = $state(false);
  let made = $state<string | null>(null);
  // The setup a failed apply left with some items in it, to open.
  let partial = $state<string | null>(null);
  let included = $state<Record<string, boolean>>({});
  let loads = 0;

  async function load(): Promise<void> {
    const attempt = ++loads;
    loadError = ''; preview = null; included = {};
    try {
      const loaded = await api.packages.previewApp(documentId);
      if (attempt === loads) preview = loaded;
    } catch (caught) {
      if (attempt === loads) loadError = planFailure(caught).message;
    }
  }
  $effect(() => { void documentId; untrack(() => void load()); });

  const chosen = $derived(preview ? preview.optional.filter((item) => included[item.id]) : []);
  const adopts = $derived<PackageAppObject[]>(preview ? [...preview.adopts, ...chosen] : []);
  const summary = $derived(preview ? adoptionSummary(preview.name, adopts, preview.configuration_id !== null) : '');

  /** Whether the plan adopts (or keeps) exactly the objects shown, and does nothing else. */
  function asShown(plan: PackagePlan, shown: PackageAppObject[]): boolean {
    if (!plan.operations.every((operation) => operation.detail === 'in_place' && ['adopt', 'noop'].includes(operation.action))) return false;
    const planned = plan.operations.map((operation) => `${operation.kind}:${operation.resource_id}`).sort();
    const expected = shown.map((item) => `${item.kind}:${item.id}`).sort();
    return planned.length === expected.length && planned.every((value, index) => value === expected[index]);
  }

  async function make(): Promise<void> {
    if (!preview || busy) return;
    const shown = adopts;
    busy = true; error = ''; partial = null;
    try {
      const result = await api.packages.makeApp({ document_id: preview.document_id, include: chosen.map((item) => item.id) });
      if (!asShown(result.plan, shown)) {
        await api.packages.discardPlan(result.plan.plan_id).catch(() => undefined);
        error = 'Something changed since you looked. Check it again.';
        await load();
        return;
      }
      const applied = await api.packages.applyPlan(result.plan.plan_id, result.plan.plan_hash);
      if (applied.status !== 'applied' || !applied.configuration_id) {
        const failed = applied.operation_results.find((item) => item.status === 'failed')?.error;
        // Items are added one by one: a setup may already hold the ones added before the failure.
        partial = applied.configuration_id;
        error = `${failed ?? 'Not everything could be added.'} ${partial ? 'Open the app to see what it has.' : 'Nothing was added.'}`;
        return;
      }
      made = applied.configuration_id;
      onMade?.(applied.configuration_id);
    } catch (caught) {
      error = `The app could not be made: ${planFailure(caught).message}`;
    } finally {
      busy = false;
    }
  }
</script>

<BlockingDialog label="Make this an app" titleId="make-app-title" {onClose} class="z-[2147483100]">
  {#snippet header()}
    <h2 class="text-lg font-semibold text-strong" id="make-app-title">{made ? `${preview?.name ?? 'It'} is an app` : 'Make this an app'}</h2>
  {/snippet}
  {#snippet children()}
    <div class="space-y-4 text-sm leading-6 text-secondary" data-testid="make-app-dialog">
      {#if loadError}
        <p role="alert" class="text-danger">{loadError}</p>
      {:else if !preview}
        <p role="status" class="text-muted">Looking at what the app keeps…</p>
      {:else if made}
        <p role="status">It is in your apps. The document, its data and schedules stay where they are.</p>
      {:else}
        <p class="text-foreground" data-testid="make-app-summary">{summary}</p>
        <details data-testid="make-app-details">
          <summary class="cursor-pointer">Details</summary>
          <ul class="mt-2 space-y-2" aria-label="What the app adopts">
            {#each adopts as item (item.id)}
              <li class="min-w-0" data-testid="make-app-adopted" data-kind={item.kind}>
                <span class="text-xs text-muted">{adoptedKindLabel(item.kind)}</span>
                <span class="font-medium text-foreground [overflow-wrap:anywhere]">{item.title}</span>
                <span class="block font-mono text-xs text-muted [overflow-wrap:anywhere]">{item.id}</span>
              </li>
            {/each}
          </ul>
          {#if preview.optional.length}
            <p class="mt-3 text-xs text-muted">These only mention its data, so they stay out unless you tick them:</p>
            <ul class="mt-1 space-y-2">
              {#each preview.optional as item (item.id)}
                <li>
                  <label class="flex items-start gap-2">
                    <input type="checkbox" class="mt-1.5" bind:checked={included[item.id]} data-testid="make-app-optional" />
                    <span class="min-w-0">
                      <span class="text-xs text-muted">{adoptedKindLabel(item.kind)}</span>
                      <span class="text-foreground [overflow-wrap:anywhere]">{item.title}</span>
                      <span class="block text-xs text-muted">{item.reason}</span>
                      <span class="block font-mono text-xs text-muted [overflow-wrap:anywhere]">{item.id}</span>
                    </span>
                  </label>
                </li>
              {/each}
            </ul>
          {/if}
          {#if preview.left_out.length}
            <p class="mt-3 text-xs text-muted">Not part of the app:</p>
            <ul class="mt-1 space-y-1">
              {#each preview.left_out as item (item.id)}
                <li class="text-xs" data-testid="make-app-left-out"><span class="text-foreground">{item.title}</span> · {item.reason}</li>
              {/each}
            </ul>
          {/if}
        </details>
        {#if error}<p role="alert" class="text-danger">{error}</p>{/if}
      {/if}
    </div>
  {/snippet}
  {#snippet footer()}
    <div class="flex flex-wrap justify-end gap-3">
      {#if made}
        <a class="inline-flex items-center text-sm font-medium text-accent hover:underline" href={`/apps/${encodeURIComponent(made)}`}>App details</a>
        <Button onclick={onClose}>Done</Button>
      {:else if partial}
        <a class="inline-flex items-center text-sm font-medium text-accent hover:underline" href={`/apps/${encodeURIComponent(partial)}`}>App details</a>
        <Button onclick={onClose}>Close</Button>
      {:else if loadError}
        <Button variant="secondary" onclick={onClose}>Close</Button>
        <Button onclick={() => void load()}>Try again</Button>
      {:else}
        <Button variant="secondary" onclick={onClose}>Cancel</Button>
        <Button disabled={!preview || busy} onclick={() => void make()}>{busy ? 'Making…' : 'Make it an app'}</Button>
      {/if}
    </div>
  {/snippet}
</BlockingDialog>
