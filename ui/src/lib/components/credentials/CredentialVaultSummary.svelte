<script lang="ts">
  import Badge from '$lib/components/ui/Badge.svelte';
  import type { CredentialRequestVault } from '$lib/types/api';

  let { vault } = $props<{ vault: CredentialRequestVault }>();

  const place = $derived([vault.store_name, vault.collection_name].filter(Boolean).join(' · '));
</script>

<div class="space-y-2 rounded-2xl border border-separator bg-inset px-4 py-3 text-sm" data-testid="credential-vault-summary">
  <div class="flex flex-wrap items-center gap-2">
    <p class="min-w-0 break-words font-medium text-strong">{vault.item_name}</p>
    <Badge>{vault.action === 'create' ? 'New vault item' : 'Vault item'}</Badge>
  </div>
  <p class="min-w-0 break-words text-secondary">{place}</p>
  <p class="min-w-0 break-words text-secondary">{vault.browser_use}</p>
  <p class="text-xs text-muted">
    {vault.action === 'create' ? 'Saved in your vault' : 'Replaces the current value in your vault'}. The model never sees it.
  </p>
</div>
