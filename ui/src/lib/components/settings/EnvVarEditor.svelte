<script lang="ts">
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import StoredValueField from '$lib/components/settings/StoredValueField.svelte';
  import { parseStoredReference, withPrefix, type ConfigEntry, type StoredValueCatalog } from '$lib/stored-values';

  let {
    entries, onChange, catalog = null, shared = false, prefixes = false,
    title = 'Environment variables',
    emptyMessage = 'No environment variables configured.',
    addLabel = 'Add variable',
    keyPlaceholder = 'GITHUB_TOKEN',
    valuePlaceholder = 'your-value'
  }: {
    entries: ConfigEntry[];
    onChange: (next: ConfigEntry[]) => void;
    /** What stored values can be chosen; without it every value is a literal. */
    catalog?: StoredValueCatalog | null;
    shared?: boolean;
    /** Whether text such as `Bearer` can stand in front of a stored credential. */
    prefixes?: boolean;
    title?: string;
    emptyMessage?: string;
    addLabel?: string;
    keyPlaceholder?: string;
    valuePlaceholder?: string;
  } = $props();

  function updateAt(index: number, patch: Partial<ConfigEntry>): void {
    onChange(entries.map((entry, current) => (current === index ? { ...entry, ...patch } : entry)));
  }

  function pick(index: number, reference: string): void {
    const entry = entries[index];
    const previous = parseStoredReference(entry.value)?.prefix.trim();
    const bearer = /^authorization$/i.test(entry.key.trim()) ? 'Bearer' : '';
    updateAt(index, { value: prefixes ? withPrefix(reference, previous ?? bearer) : reference });
  }
</script>

<div class="space-y-3">
  <div class="flex items-center justify-between gap-3">
    <span class="text-sm text-foreground">{title}</span>
    <Button size="sm" variant="secondary" type="button" onclick={() => onChange([...entries, { key: '', value: '', type: 'literal' }])}>{addLabel}</Button>
  </div>

  {#if entries.length === 0}
    <div class="rounded-2xl border border-separator bg-canvas/40 px-4 py-3 text-sm text-muted">
      {emptyMessage}
    </div>
  {/if}

  {#each entries as entry, index}
    {@const reference = entry.type === 'stored' ? parseStoredReference(entry.value) : null}
    <div class="space-y-3 rounded-2xl border border-separator bg-canvas/40 p-4">
      <div class="grid gap-3 {catalog ? 'md:grid-cols-[minmax(0,1fr)_160px]' : ''}">
        <label class="space-y-1 text-sm text-foreground">
          <span>Key</span>
          <Input value={entry.key} placeholder={keyPlaceholder} oninput={(event) => updateAt(index, { key: event.currentTarget.value })} />
        </label>
        {#if catalog}
          <label class="space-y-1 text-sm text-foreground">
            <span>Source</span>
            <select value={entry.type} class="w-full rounded-xl border border-control-border bg-canvas/80 px-3 py-2 text-sm text-foreground"
              onchange={(event) => updateAt(index, { type: event.currentTarget.value === 'stored' ? 'stored' : 'literal', value: '' })}>
              <option value="literal">Custom value</option>
              <option value="stored">Stored value</option>
            </select>
          </label>
        {/if}
      </div>

      {#if catalog && entry.type === 'stored'}
        <StoredValueField value={entry.value} label={entry.key} {catalog} {shared} suggestedName={entry.key}
          onchange={(next) => pick(index, next)} />
        {#if prefixes && reference?.kind === 'credential'}
          <label class="block space-y-1 text-sm text-foreground">
            <span>Text before the value</span>
            <Input value={reference.prefix.trim()} placeholder="None" oninput={(event) => updateAt(index, { value: withPrefix(entry.value, event.currentTarget.value) })} />
          </label>
        {/if}
      {:else}
        <label class="block space-y-1 text-sm text-foreground">
          <span>Value</span>
          <Input value={entry.value} placeholder={valuePlaceholder} oninput={(event) => updateAt(index, { value: event.currentTarget.value })} />
        </label>
      {/if}

      <div class="flex justify-end">
        <Button size="sm" variant="ghost" type="button" aria-label={`Remove ${entry.key || 'this entry'}`} onclick={() => onChange(entries.filter((_, current) => current !== index))}>Remove</Button>
      </div>
    </div>
  {/each}
</div>
