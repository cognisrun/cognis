<script lang="ts">
  import { onMount, tick } from 'svelte';

  import { api } from '$lib/api/client';
  import VaultConnectionDetail from '$lib/components/credentials/VaultConnectionDetail.svelte';
  import VaultConnectionForm from '$lib/components/credentials/VaultConnectionForm.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import StatusBadge from '$lib/components/ui/StatusBadge.svelte';
  import { connectionState, connectionSummary, ownAgents, requestErrorMessage, type VaultAgent } from '$lib/credential-store';
  import { statusPresentation } from '$lib/status';
  import { addToast } from '$lib/stores/toasts';
  import type {
    CredentialMetadata,
    CredentialStoreConnection,
    CredentialStoreOperator,
    CredentialStoreServerInfo
  } from '$lib/types/api';

  let { agents, credentials, connections = $bindable([]), onCredentialsChanged } = $props<{
    agents: VaultAgent[];
    credentials: CredentialMetadata[];
    /** Loaded here; the credential list reads it to name the vault of a linked credential. */
    connections?: CredentialStoreConnection[];
    /** The vault account or the linked credentials changed. */
    onCredentialsChanged: () => void | Promise<void>;
  }>();

  let servers = $state<CredentialStoreServerInfo[]>([]);
  let loaded = $state(false);
  let loadError = $state('');
  let selectedId = $state<string | null>(null);
  let form = $state<'create' | 'edit' | null>(null);
  let headingEl = $state<HTMLElement | null>(null);

  /** The control a sheet was opened from may be gone once it closes; the card heading always lives. */
  async function focusCard(): Promise<void> {
    await tick();
    headingEl?.focus();
  }

  const selected = $derived(
    connections.find((connection: CredentialStoreConnection) => connection.connection_id === selectedId) ?? null
  );

  async function reload(): Promise<void> {
    try {
      const [list, catalog] = await Promise.all([api.credentialStores.list(), api.credentialStores.servers()]);
      connections = list;
      servers = catalog;
      loadError = '';
    } catch (caught) {
      loadError = requestErrorMessage(caught, 'load the vault connections');
    } finally {
      loaded = true;
    }
  }

  onMount(() => { void reload(); });

  function replaceConnection(next: CredentialStoreConnection): void {
    connections = connections.some((item: CredentialStoreConnection) => item.connection_id === next.connection_id)
      ? connections.map((item: CredentialStoreConnection) => item.connection_id === next.connection_id ? next : item)
      : [...connections, next];
  }

  async function saved(connection: CredentialStoreConnection): Promise<void> {
    const created = form === 'create';
    replaceConnection(connection);
    form = null;
    selectedId = created ? null : connection.connection_id;
    addToast(created ? 'Vault connected.' : 'Vault connection saved.', 'success');
    // Focus first: a refresh must not take it from a sheet that opens meanwhile.
    if (created) await focusCard();
    await reload();
  }

  function operatorsChanged(connectionId: string, operators: CredentialStoreOperator[]): void {
    connections = connections.map((item: CredentialStoreConnection) =>
      item.connection_id === connectionId ? { ...item, operators } : item);
  }

  async function changed(connection: CredentialStoreConnection | null): Promise<void> {
    if (connection) replaceConnection(connection);
    else await reload();
  }

  async function deleted(connection: CredentialStoreConnection): Promise<void> {
    selectedId = null;
    connections = connections.filter((item: CredentialStoreConnection) => item.connection_id !== connection.connection_id);
    await focusCard();
    await onCredentialsChanged();
  }
</script>

<Card class="mt-5 space-y-4 p-5">
  <div class="flex flex-wrap items-start justify-between gap-3">
    <div>
      <h2 bind:this={headingEl} tabindex="-1" class="text-lg font-semibold text-strong focus:outline-none">Vault connections</h2>
      <p class="mt-1 text-sm text-muted">Link logins from a Bitwarden or Vaultwarden vault. The values stay in the vault.</p>
    </div>
    {#if connections.length > 0}
      <Button size="sm" onclick={() => { form = 'create'; }}>Connect a vault</Button>
    {/if}
  </div>

  {#if loadError}
    <div class="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-danger-border bg-danger-subtle px-4 py-3 text-sm" role="alert">
      <span class="text-danger">{loadError}</span>
      <Button size="sm" variant="secondary" onclick={reload}>Retry</Button>
    </div>
  {:else if !loaded}
    <p class="text-sm text-muted" role="status">Loading vault connections…</p>
  {:else if connections.length === 0}
    <div class="space-y-3 rounded-2xl border border-dashed border-separator px-4 py-6 text-center">
      <p class="text-sm text-muted">No vault connected. Connect one to let agents link items from it, with your approval.</p>
      <Button onclick={() => { form = 'create'; }}>Connect a vault</Button>
    </div>
  {:else}
    <ul class="space-y-2">
      {#each connections as connection (connection.connection_id)}
        {@const state = connectionState(connection)}
        {@const summary = connectionSummary(connection)}
        <li class="relative flex flex-wrap items-center justify-between gap-x-3 gap-y-1 rounded-2xl border border-separator bg-canvas/70 px-4 py-3">
          <div class="min-w-0">
            <Button variant="link" size="inline" class="max-w-full truncate font-medium text-strong after:absolute after:inset-0 after:content-['']" onclick={() => { selectedId = connection.connection_id; }}>{connection.name}</Button>
            {#if summary}<p class="text-xs text-muted">{summary}</p>{/if}
          </div>
          <StatusBadge status={state.status} presentation={{ ...statusPresentation(state.status), label: state.label }} />
        </li>
      {/each}
    </ul>
  {/if}
</Card>

<VaultConnectionDetail
  connection={form === 'edit' ? null : selected}
  {servers}
  {agents}
  onClose={() => { selectedId = null; void focusCard(); }}
  onEdit={() => { form = 'edit'; }}
  onChanged={changed}
  onDeleted={deleted}
/>

<VaultConnectionForm
  open={form !== null}
  connection={form === 'edit' ? selected : null}
  {servers}
  {credentials}
  agents={ownAgents(agents)}
  onClose={() => { const last = form === 'create'; form = null; if (last) void focusCard(); }}
  onSaved={saved}
  {onCredentialsChanged}
  onOperatorsChanged={operatorsChanged}
/>
