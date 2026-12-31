<script lang="ts">
  import { tick } from 'svelte';

  import { api } from '$lib/api/client';
  import { restoreFocus } from '$lib/components/credentials/focus';
  import Button from '$lib/components/ui/Button.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import StatusBadge from '$lib/components/ui/StatusBadge.svelte';
  import {
    connectionState,
    requestErrorMessage,
    serverLabel,
    testResultText,
    type VaultAgent
  } from '$lib/credential-store';
  import { statusPresentation } from '$lib/status';
  import { confirmAction } from '$lib/stores/confirm';
  import { addToast } from '$lib/stores/toasts';
  import type {
    CredentialStoreConnection,
    CredentialStoreServerInfo,
    CredentialStoreTestResult
  } from '$lib/types/api';

  let { connection, servers, agents, onClose, onEdit, onChanged, onDeleted } = $props<{
    /** The connection shown; none closes the sheet. */
    connection: CredentialStoreConnection | null;
    servers: CredentialStoreServerInfo[];
    agents: VaultAgent[];
    onClose: () => void;
    onEdit: (connection: CredentialStoreConnection) => void;
    /** The connection changed on the server (enabled or tested); reload it. */
    onChanged: (connection: CredentialStoreConnection | null) => void | Promise<void>;
    onDeleted: (connection: CredentialStoreConnection) => void | Promise<void>;
  }>();

  let busy = $state(false);
  let testing = $state(false);
  let testResult = $state<CredentialStoreTestResult | null>(null);
  let error = $state('');
  let shownId: string | null = null;

  $effect(() => {
    const id = connection?.connection_id ?? null;
    if (id !== shownId) {
      shownId = id;
      testResult = null;
      error = '';
    }
  });

  const shownState = $derived(connection ? connectionState(connection) : null);
  const operatorNames = $derived(
    connection
      ? connection.operators.map((operator: { agent_id: string }) =>
        agents.find((agent: VaultAgent) => agent.agent_id === operator.agent_id)?.name ?? 'Unknown agent')
      : []
  );

  async function test(): Promise<void> {
    if (!connection) return;
    const origin = document.activeElement;
    testing = true;
    busy = true;
    error = '';
    testResult = null;
    try {
      testResult = await api.credentialStores.test(connection.connection_id);
      await onChanged(null);
    } catch (caught) {
      error = requestErrorMessage(caught, 'test the connection');
    } finally {
      testing = false;
      await settle(origin);
    }
  }

  /** The action ended and the sheet stays open: focus goes back to what started it. */
  async function settle(origin: Element | null): Promise<void> {
    busy = false;
    await tick();
    restoreFocus(origin, pendingEl?.closest('[role="dialog"]') ?? null);
  }

  async function setEnabled(input: HTMLInputElement): Promise<void> {
    if (!connection) return;
    const enabled = input.checked;
    const origin = document.activeElement;
    busy = true;
    error = '';
    try {
      await onChanged(await api.credentialStores.setEnabled(connection.connection_id, enabled));
    } catch (caught) {
      // The switch shows what the server holds, not what was asked for.
      input.checked = !enabled;
      error = requestErrorMessage(caught, 'change the connection');
    } finally {
      await settle(origin);
    }
  }

  async function remove(): Promise<void> {
    if (!connection || busy) return;
    const origin = document.activeElement;
    let deleted = false;
    busy = true;
    error = '';
    try {
      // The count on screen may be old: links are made by agents at any time.
      const current = await api.credentialStores.get(connection.connection_id);
      await onChanged(current);
      const links = current.link_count;
      const confirmed = await confirmAction({
        title: 'Delete vault connection?',
        message: links > 0
          ? `Deleting ${current.name} deletes every credential linked to it (${links} right now) and the agent access to them from Cognis. The items stay in your vault.`
          : `Delete ${current.name}? No credentials are linked to it. The items stay in your vault.`,
        confirmLabel: 'Delete connection'
      });
      if (!confirmed) return;
      await api.credentialStores.remove(current.connection_id, links > 0);
      addToast('Vault connection deleted.', 'success');
      deleted = true;
      await onDeleted(current);
    } catch (caught) {
      error = requestErrorMessage(caught, 'delete the connection');
      await onChanged(null);
    } finally {
      // After a delete the sheet is gone and the card has taken focus.
      if (deleted) busy = false;
      else await settle(origin);
    }
  }

  let pendingEl = $state<HTMLElement | null>(null);

  // A pending action disables every control; focus stays in the sheet, on this element.
  $effect(() => {
    if (busy) pendingEl?.focus();
  });

  function holdTab(event: KeyboardEvent): void {
    if (busy && event.key === 'Tab') event.preventDefault();
  }
</script>

<Sheet open={connection !== null} {onClose} side="center" label={connection ? `${connection.name} vault connection` : 'Vault connection'} dismissible={!busy} bodyClass="space-y-4">
  {#snippet header()}
    {#if connection && shownState}
      <div class="flex flex-wrap items-center gap-2">
        <h2 class="min-w-0 break-words text-lg font-semibold text-strong">{connection.name}</h2>
        <StatusBadge status={shownState.status} presentation={{ ...statusPresentation(shownState.status), label: shownState.label }} />
      </div>
    {/if}
  {/snippet}

  {#if connection}
    <!-- svelte-ignore a11y_no_noninteractive_element_interactions -- Tab is held here only while an action is pending -->
    <div bind:this={pendingEl} tabindex="-1" role="status" class="sr-only" onkeydown={holdTab}>{busy ? 'Working…' : ''}</div>
    <dl class="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2 text-sm">
      <dt class="text-muted">Server</dt>
      <dd class="min-w-0 break-words text-foreground">{serverLabel(connection, servers)}</dd>
      <dt class="text-muted">Account</dt>
      <dd class="min-w-0 break-words text-foreground">{connection.credential_label ?? 'Not available'}</dd>
      <dt class="text-muted">Access</dt>
      <dd class="text-foreground">{connection.read_only ? 'Read-only' : 'Read and write'}</dd>
      <dt class="text-muted">Linked credentials</dt>
      <dd class="text-foreground">{connection.link_count}</dd>
      <dt class="text-muted">Operators</dt>
      <dd class="min-w-0 text-foreground">
        {#if operatorNames.length === 0}
          None
        {:else}
          <ul>
            {#each operatorNames as operatorName, index (index)}
              <li>{operatorName}</li>
            {/each}
          </ul>
        {/if}
      </dd>
    </dl>

    <label class="flex min-h-[44px] items-center justify-between gap-3 text-sm md:min-h-0">
      <span class="font-medium text-strong">Enabled</span>
      <input type="checkbox" role="switch" checked={connection.enabled} disabled={busy} onchange={(event) => setEnabled(event.currentTarget)} />
    </label>

    {#if testResult}
      <p class={testResult.ok ? 'text-sm text-success' : 'text-sm text-danger'} role="status" data-testid="vault-test-result">{testResultText(testResult)}</p>
    {/if}
    {#if error}<p class="text-sm text-danger" role="alert">{error}</p>{/if}

    <div class="border-t border-separator pt-4">
      <Button variant="danger" onclick={remove} disabled={busy}>Delete connection</Button>
    </div>
  {/if}

  {#snippet footer()}
    <div class="flex flex-wrap justify-end gap-3">
      <Button variant="ghost" onclick={onClose} disabled={busy}>Close</Button>
      <Button variant="secondary" onclick={() => connection && onEdit(connection)} disabled={busy}>Edit</Button>
      <Button onclick={test} disabled={busy}>{testing ? 'Testing…' : 'Test connection'}</Button>
    </div>
  {/snippet}
</Sheet>
