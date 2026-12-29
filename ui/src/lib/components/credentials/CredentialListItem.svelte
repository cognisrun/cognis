<script lang="ts">
  import Trash2 from 'lucide-svelte/icons/trash-2';

  import Badge from '$lib/components/ui/Badge.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { credentialSourceLabel } from '$lib/credential-link';
  import type { CredentialMetadata } from '$lib/types/api';

  let { credential, busy = false, connectionName = null, usedBy = null, onDelete } = $props<{
    credential: CredentialMetadata;
    busy?: boolean;
    /** The vault a linked credential comes from, when it is known. */
    connectionName?: string | null;
    /** Names of the agents that may use it; none hides the line. */
    usedBy?: string[] | null;
    onDelete: (credential: CredentialMetadata) => void | Promise<void>;
  }>();
  const sourceLabel = $derived(credentialSourceLabel(credential.source));
</script>

<li class="flex items-center justify-between gap-3 rounded-2xl border border-separator bg-canvas/70 px-4 py-3">
  <div class="min-w-0">
    <div class="flex min-w-0 items-center gap-2">
      <p class="truncate font-medium text-strong">{credential.label}</p>
      {#if sourceLabel}<Badge class="shrink-0">{sourceLabel}</Badge>{/if}
      {#if sourceLabel && connectionName}<Badge class="shrink-0">{connectionName}</Badge>{/if}
    </div>
    <p class="truncate text-xs text-muted">{credential.credential_id} · {credential.kind} · {credential.status}</p>
    {#if usedBy}
      <p class="truncate text-xs text-muted" data-testid="credential-used-by">{usedBy.length > 0 ? `Used by: ${usedBy.join(', ')}` : 'No agent yet'}</p>
    {/if}
  </div>
  <Button size="icon" variant="danger" title="Delete credential" aria-label={`Delete credential ${credential.label}`} onclick={() => onDelete(credential)} disabled={busy}>
    <Trash2 class="h-4 w-4" aria-hidden="true" />
  </Button>
</li>
