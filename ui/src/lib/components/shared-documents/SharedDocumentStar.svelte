<script lang="ts">
  import Star from 'lucide-svelte/icons/star';
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import type { IncomingItem } from '$lib/types/api';

  /** The star of a document from another instance. Only this instance knows about it. */
  let { item, onChange }: { item: IncomingItem; onChange: (item: IncomingItem) => void } = $props();
  let busy = $state(false);
  let error = $state('');
  const label = $derived(item.starred ? 'Remove from favorites' : 'Add to favorites');

  async function toggle() {
    busy = true;
    error = '';
    try { onChange(await api.federation.updateItem(item.item_id, { starred: !item.starred })); }
    catch { error = 'Could not update favorite. Please retry.'; }
    finally { busy = false; }
  }
</script>

<Button variant="ghost" size="icon" class={`shrink-0 ${item.starred ? 'text-warning' : ''}`} aria-label={label} aria-pressed={item.starred}
  title={error || label} disabled={busy} onclick={() => void toggle()} data-testid="shared-document-star">
  <Star size={18} fill={item.starred ? 'currentColor' : 'none'} aria-hidden="true" />
</Button>
{#if error}<span role="status" class="sr-only">{error}</span>{/if}
