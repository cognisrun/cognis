<script lang="ts">
  import { apiUrl } from '$lib/config';
  import { fileKind, formatLabel, thumbnailPath, type LibraryItem } from '$lib/library';
  import DeliverableIcon from '../DeliverableIcon.svelte';
  import { fileKindIcons } from './file-kind-icons';

  let { item, compact = false }: { item: Pick<LibraryItem, 'id' | 'kind' | 'format' | 'title' | 'size_bytes' | 'icon'>; compact?: boolean } = $props();
  const kind = $derived(fileKind(item));
  const Icon = $derived(fileKindIcons[kind]);
  const path = $derived(thumbnailPath(item));
  let failed = $state<string | null>(null);
  let loaded = $state<string | null>(null);
</script>

<!-- Fixed square: the icon holds the space until the image arrives, so the list never shifts.
     A deliverable's own icon wins over the type icon and any thumbnail. -->
<span class={`relative flex shrink-0 items-center justify-center overflow-hidden rounded-lg border border-control-border/70 bg-surface text-accent ${compact ? 'h-8 w-8' : 'h-12 w-12'}`}
  data-testid="resource-thumb" data-kind={kind} title={formatLabel(item.format)}>
  {#if item.icon}
    <DeliverableIcon icon={item.icon} size="fill">
      {#snippet fallback()}<Icon size={compact ? 16 : 20} aria-hidden="true" />{/snippet}
    </DeliverableIcon>
  {:else}
    <Icon size={compact ? 16 : 20} aria-hidden="true" />
    {#if path && failed !== path}
      <img src={apiUrl(path)} alt="" loading="lazy" decoding="async" width="44" height="44"
        class={`absolute inset-0 h-full w-full object-cover transition-opacity ${loaded === path ? 'opacity-100' : 'opacity-0'}`}
        onload={() => { loaded = path; }} onerror={() => { failed = path; }} data-testid="resource-thumb-image" />
    {/if}
  {/if}
</span>
