<script lang="ts">
  import { api } from '$lib/api/client';
  import BlockingDialog from '$lib/components/ui/BlockingDialog.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import { credentialIdFromName } from '$lib/stored-values';
  import type { CredentialMetadata } from '$lib/types/api';

  /**
   * Saves a secret a setup needs (a token, a client secret) as a credential of the person. The
   * value goes straight to the credential store; the form keeps only the credential's ID.
   */
  let { label, suggestedName, onClose, onsaved }: {
    label: string;
    suggestedName: string;
    onClose: () => void;
    onsaved: (credential: CredentialMetadata) => void;
  } = $props();

  let name = $state(suggestedName);
  let secret = $state('');
  let busy = $state(false);
  let error = $state('');

  async function save(event: Event): Promise<void> {
    event.preventDefault();
    const id = credentialIdFromName(name);
    if (!id || !secret || busy) return;
    busy = true;
    error = '';
    try {
      const known = await api.credentials.list();
      if (known.some((item) => item.credential_id === id)) throw new Error('A credential with this name exists already. Choose it, or pick another name.');
      onsaved(await api.credentials.upsert({
        credential_id: id, kind: 'token', label: name.trim(), payload: { token: secret },
        // Removing the setup that uses it deletes it, unless something else uses it.
        metadata: { created_for: 'app_setup' }
      }));
    } catch (caught) {
      error = caught instanceof Error && caught.message ? caught.message : 'The value was not saved.';
    } finally {
      busy = false;
    }
  }
</script>

<BlockingDialog label={`Save ${label}`} panelClass="max-w-md" bodyClass="space-y-3" {onClose} dismissible={!busy} backdropDismissible={!secret}>
  {#snippet header()}
    <h3 class="text-lg font-semibold text-strong">Save {label}</h3>
    <p class="mt-1 text-sm text-muted">Cognis keeps it as a credential. Agents use it without seeing it.</p>
  {/snippet}
  <form class="space-y-3" onsubmit={save}>
    <label class="block space-y-1 text-sm text-foreground">
      <span>Name</span>
      <Input bind:value={name} autocomplete="off" />
    </label>
    <label class="block space-y-1 text-sm text-foreground">
      <span>Value</span>
      <Input type="password" bind:value={secret} autocomplete="off" data-testid="new-credential-value" />
    </label>
    {#if error}<p class="text-sm text-danger" role="alert">{error}</p>{/if}
    <div class="flex justify-end gap-2">
      <Button variant="secondary" disabled={busy} onclick={onClose}>Cancel</Button>
      <Button type="submit" disabled={busy || !secret || !credentialIdFromName(name)}>{busy ? 'Saving…' : 'Save'}</Button>
    </div>
  </form>
</BlockingDialog>
