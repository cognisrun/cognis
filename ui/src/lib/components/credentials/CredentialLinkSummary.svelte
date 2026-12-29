<script lang="ts">
  import Badge from '$lib/components/ui/Badge.svelte';
  import { credentialItemTypeLabel } from '$lib/credential-link';
  import type { CredentialRequestLink } from '$lib/types/api';

  let { link } = $props<{ link: CredentialRequestLink }>();
</script>

<div class="space-y-2 rounded-2xl border border-separator bg-inset px-4 py-3 text-sm" data-testid="credential-link-summary">
  <div class="flex flex-wrap items-center gap-2">
    <p class="min-w-0 break-words font-medium text-strong">{link.item_name}</p>
    <Badge>Vaultwarden</Badge>
    <Badge>{credentialItemTypeLabel(link.item_type)}</Badge>
  </div>
  {#if link.field_names.length > 0}
    <p class="text-secondary">Fields: <span class="font-mono text-xs">{link.field_names.join(', ')}</span></p>
  {/if}
  <p class="text-xs text-muted">The value stays in Vaultwarden and is never shown to the model.</p>
</div>
