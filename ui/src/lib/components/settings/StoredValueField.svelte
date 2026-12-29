<script lang="ts">
  import Button from '$lib/components/ui/Button.svelte';
  import StoredValuePicker from '$lib/components/settings/StoredValuePicker.svelte';
  import { describeReference, type SecretUse, type StoredValueCatalog } from '$lib/stored-values';

  /** The stored value a setting uses: what it is, where it is kept, and a way to choose another. */
  let { value, label, catalog, shared = false, secrets = 'all', suggestedName = '', onchange }: {
    /** The reference, or an empty string while none is chosen. */
    value: string;
    /** What the value is for, such as `API_KEY`. */
    label: string;
    catalog: StoredValueCatalog;
    /** A shared server cannot use a personal credential. */
    shared?: boolean;
    /** Which older saved secrets can be used here. */
    secrets?: SecretUse;
    suggestedName?: string;
    onchange: (reference: string) => void;
  } = $props();

  let picking = $state(false);
  const chosen = $derived(describeReference(value, catalog));
</script>

<div class="flex min-h-[44px] items-center justify-between gap-3 rounded-xl border border-control-border bg-inset py-1.5 pl-3 pr-1.5 md:min-h-[36px]">
  <div class="min-w-0 text-sm" data-testid="stored-value">
    {#if chosen}
      <p class="truncate text-foreground">{chosen.title}</p>
      <p class="truncate text-xs text-muted">{chosen.place}</p>
    {:else if value}
      <p class="text-foreground">Hidden value</p>
    {:else}
      <p class="text-muted">No value chosen</p>
    {/if}
  </div>
  <Button size="sm" variant="secondary" type="button" aria-label={`${value ? 'Change' : 'Choose'} the value of ${label || 'this entry'}`}
    onclick={() => { picking = true; }}>{value ? 'Change' : 'Choose…'}</Button>
</div>

{#if picking}
  <StoredValuePicker {catalog} {value} {label} {shared} {secrets} {suggestedName}
    onClose={() => { picking = false; }}
    onpick={(reference) => { picking = false; onchange(reference); }} />
{/if}
