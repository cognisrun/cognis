<script lang="ts">
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import type { LibraryItem } from '$lib/library';

  /** Searchable picker over the caller's Library files, optionally limited to one MIME type. */
  let { id, value, mimeType, onchange, invalid = false }: {
    id: string; value: string; mimeType?: string; onchange: (next: string) => void; invalid?: boolean;
  } = $props();

  let open = $state(false);
  let query = $state('');
  let items = $state<LibraryItem[]>([]);
  let loading = $state(false);
  let failed = $state(false);
  let selectedTitle = $state('');
  let timer: ReturnType<typeof setTimeout> | undefined;
  let generation = 0;

  async function search(text: string): Promise<void> {
    const mine = ++generation;
    loading = true; failed = false;
    try {
      const page = await api.library.list({ kind: 'artifact', q: text || undefined, format: mimeType, sort: 'updated' }, undefined, 20);
      if (mine === generation) items = page.items;
    } catch {
      if (mine === generation) { items = []; failed = true; }
    } finally {
      if (mine === generation) loading = false;
    }
  }

  function queryChanged(next: string): void {
    query = next;
    generation += 1;
    items = []; loading = true;
    clearTimeout(timer);
    timer = setTimeout(() => void search(next.trim()), 250);
  }

  function toggle(): void {
    open = !open;
    if (open) void search(query.trim());
  }

  function pick(item: LibraryItem): void {
    selectedTitle = item.title ?? item.id;
    onchange(item.id);
    open = false;
  }

  $effect(() => {
    const current = value;
    if (!current) { selectedTitle = ''; return; }
    let cancelled = false;
    void api.library.item('artifact', current)
      .then((item) => { if (!cancelled) selectedTitle = item.title ?? current; })
      .catch(() => { if (!cancelled) selectedTitle = ''; });
    return () => { cancelled = true; };
  });
  $effect(() => () => clearTimeout(timer));
</script>

<div class="min-w-0 space-y-2">
  <div class="flex items-center gap-2">
    <div id={`${id}-selected`} class="min-w-0 flex-1 truncate rounded-xl border border-control-border bg-inset px-3 py-2 text-sm text-foreground"
      aria-invalid={invalid || undefined}>
      {#if value}{selectedTitle || value}{:else}<span class="text-muted">No file selected</span>{/if}
    </div>
    <Button variant="secondary" size="sm" {id} aria-label={value ? 'Change file' : 'Choose file'} aria-expanded={open} aria-controls={`${id}-panel`} onclick={toggle}>{value ? 'Change' : 'Choose'}</Button>
  </div>
  {#if open}
    <div id={`${id}-panel`} class="min-w-0 space-y-2 rounded-xl border border-separator p-2">
      <Input type="search" value={query} placeholder="Search files" aria-label="Search files" oninput={(event: Event) => queryChanged((event.currentTarget as HTMLInputElement).value)} />
      <ul class="max-h-56 overflow-auto" aria-label="Matching files">
        {#each items as item (item.id)}
          <li>
            <Button variant="ghost" size="sm" class="w-full justify-between gap-3 text-left" aria-pressed={item.id === value} onclick={() => pick(item)}>
              <span class="min-w-0 truncate">{item.title ?? item.id}</span>
              <span class="shrink-0 font-mono text-xs text-muted">{item.id}</span>
            </Button>
          </li>
        {/each}
      </ul>
      {#if loading}<p class="px-2 text-xs text-muted" role="status">Loading files…</p>
      {:else if failed}<p class="px-2 text-xs text-danger" role="alert">Files could not be loaded.</p>
      {:else if !items.length}<p class="px-2 text-xs text-muted">No matching files.</p>{/if}
    </div>
  {/if}
</div>
