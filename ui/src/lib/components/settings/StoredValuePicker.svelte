<script lang="ts">
  import { untrack } from 'svelte';

  import { api, asApiError } from '$lib/api/client';
  import BlockingDialog from '$lib/components/ui/BlockingDialog.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import SegmentedControl from '$lib/components/ui/SegmentedControl.svelte';
  import { credentialItemTypeLabel } from '$lib/credential-link';
  import {
    builtInCredentials, credentialIdFromName, credentialReference, fieldLabel, parseStoredReference,
    preferredField, secretReference, usableFields, usableSecrets, type SecretUse, type StoredValueCatalog
  } from '$lib/stored-values';
  import type { CredentialStoreItems } from '$lib/types/api';

  let { catalog, value, label, shared, secrets, suggestedName, onClose, onpick }: {
    catalog: StoredValueCatalog;
    value: string;
    label: string;
    shared: boolean;
    secrets: SecretUse;
    suggestedName: string;
    onClose: () => void;
    onpick: (reference: string) => void;
  } = $props();

  type Choice = {
    key: string; title: string; detail: string; fields: string[];
    /** The credential that stands for the choice; for a vault item it is made on demand. */
    reference: (field: string) => string | Promise<string>;
  };

  const COGNIS = 'cognis';
  const current = untrack(() => parseStoredReference(value));
  const currentCredential = untrack(() =>
    current?.kind === 'credential' ? catalog.credentials.find((item) => item.credential_id === current.name) : undefined);
  const vaults = $derived(shared ? [] : catalog.connections.filter((item) => item.enabled));

  let store = $state(untrack(() =>
    vaults.some((item) => item.connection_id === currentCredential?.connection_id)
      ? currentCredential?.connection_id ?? COGNIS : COGNIS));
  let query = $state('');
  let listing = $state<CredentialStoreItems | null>(null);
  let listError = $state('');
  let reloads = $state(0);
  let selectedKey = $state(untrack(() =>
    current?.kind === 'secret' ? `secret:${current.name}` : current ? `credential:${current.name}` : ''));
  let selectedField = $state(current?.field ?? '');
  let creating = $state(false);
  let newName = $state(untrack(() => suggestedName));
  let newValue = $state('');
  let busy = $state(false);
  let error = $state('');

  const own = $derived.by((): Choice[] => [
    ...(shared ? [] : builtInCredentials(catalog.credentials)).map((item) => ({
      key: `credential:${item.credential_id}`, title: item.label, detail: item.credential_id,
      fields: usableFields(item.field_names),
      reference: (field: string) => credentialReference(item.credential_id, field)
    })),
    ...usableSecrets(catalog.secrets, secrets).map((item) => ({
      key: `secret:${item.name}`, title: item.name, detail: item.description || (item.scope === 'system' ? 'System secret' : 'Saved secret'), fields: [],
      reference: () => secretReference(item.name)
    }))
  ]);
  const vaultItems = $derived((listing?.items ?? []).map((item): Choice => ({
    key: item.linked_credential_id ? `credential:${item.linked_credential_id}` : `item:${item.item_id}`,
    title: item.name, detail: credentialItemTypeLabel(item.item_type), fields: usableFields(item.field_names),
    reference: async (field: string) => {
      const linked = await api.credentials.link({ connection_id: store, item_id: item.item_id });
      if (!catalog.credentials.some((known) => known.credential_id === linked.credential_id)) {
        catalog.update({ credentials: [...catalog.credentials, linked] });
      }
      return credentialReference(linked.credential_id, field);
    }
  })).filter((item) => item.fields.length > 0));
  const choices = $derived.by(() => {
    if (store !== COGNIS) return vaultItems;
    const needle = query.trim().toLowerCase();
    return own.filter((item) => `${item.title} ${item.detail}`.toLowerCase().includes(needle));
  });
  const selected = $derived(choices.find((item) => item.key === selectedKey) ?? null);
  const ready = $derived(selected !== null && (selected.fields.length === 0 || selected.fields.includes(selectedField)));

  // The vault answers searches itself, because it lists at most 200 items.
  $effect(() => {
    const [connection, needle] = [store, query.trim()];
    void reloads;
    if (connection === COGNIS) return;
    let stale = false;
    listError = '';
    const timer = setTimeout(async () => {
      try {
        const found = await api.credentialStores.items(connection, needle);
        if (!stale) listing = found;
      } catch (caught) {
        if (!stale) listError = asApiError(caught).message;
      }
    }, needle ? 250 : 0);
    return () => { stale = true; clearTimeout(timer); };
  });

  function choose(item: Choice): void {
    selectedKey = item.key;
    if (!item.fields.includes(selectedField)) selectedField = preferredField(item.fields);
  }

  function openStore(next: string): void {
    store = next;
    listing = null;
    creating = false;
    error = '';
  }

  async function run(action: () => Promise<string>, failure: string): Promise<void> {
    if (busy) return;
    busy = true;
    error = '';
    try {
      onpick(await action());
    } catch (caught) {
      error = `${failure} ${asApiError(caught).message}`;
    } finally {
      busy = false;
    }
  }

  function use(): Promise<void> {
    const choice = selected;
    if (!choice || !ready) return Promise.resolve();
    return run(async () => choice.reference(selectedField), 'The value cannot be used.');
  }

  const NAME_TAKEN = 'A value with this name already exists. Choose it from the list or use another name.';

  /**
   * Saved in Cognis. A shared server can only name a secret, and every user needs its value.
   *
   * Saving replaces a value of the same name, so the names are read again right before: the
   * catalog may still be loading or be older than a change made elsewhere.
   */
  async function create(): Promise<void> {
    const [name, entered] = [newName.trim(), newValue];
    const id = credentialIdFromName(name);
    if (!id || !entered) return;
    await run(async () => {
      if (shared) {
        if ((await api.secrets.list()).some((item) => item.name === name)) throw new Error(NAME_TAKEN);
        await api.secrets.upsert({ name, value: entered, scope: 'system', agent_id: null, description: null });
        catalog.update({ secrets: await api.secrets.list() });
        return secretReference(name);
      }
      const known = await api.credentials.list();
      if (known.some((item) => item.credential_id === id)) throw new Error(NAME_TAKEN);
      const saved = await api.credentials.upsert({
        credential_id: id, kind: 'token', label: name, payload: { token: entered }, metadata: {}
      });
      catalog.update({ credentials: [...known, saved] });
      return credentialReference(saved.credential_id, 'token');
    }, 'The value was not saved.');
  }
</script>

<BlockingDialog label={`Choose a value for ${label || 'this entry'}`} panelClass="max-w-lg" bodyClass="space-y-3" {onClose} dismissible={!busy}
  backdropDismissible={!newValue}>
  {#snippet header()}
    <h3 class="text-lg font-semibold text-strong">{creating ? 'New value' : 'Choose a value'}</h3>
    {#if label}<p class="mt-1 text-sm text-muted">{label}</p>{/if}
  {/snippet}

  {#if creating}
    <label class="block space-y-1 text-sm text-foreground">
      <span>Name</span>
      <Input bind:value={newName} autocomplete="off" placeholder="Weather API key" />
    </label>
    <label class="block space-y-1 text-sm text-foreground">
      <span>Value</span>
      <Input bind:value={newValue} type="password" autocomplete="new-password" />
    </label>
    <p class="text-xs text-muted">{shared ? 'Saved encrypted in Cognis for every user of this shared server.' : 'Saved encrypted in Cognis.'}</p>
  {:else}
    {#if vaults.length > 0}
      <SegmentedControl label="Where the value is kept" value={store} onchange={openStore}
        options={[{ value: COGNIS, label: 'Cognis' }, ...vaults.map((item) => ({ value: item.connection_id, label: item.name }))]} />
    {/if}
    <div class="flex items-center gap-2">
      <Input bind:value={query} type="search" placeholder="Search by name" aria-label="Search stored values" />
      {#if store === COGNIS}
        <Button size="sm" variant="secondary" type="button" onclick={() => { creating = true; error = ''; }}>New value</Button>
      {/if}
    </div>

    {#if store !== COGNIS && (listError || (listing && listing.state !== 'ok'))}
      <div class="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-danger-border bg-danger-subtle px-4 py-3 text-sm" role="alert">
        <span class="text-danger">{listError || 'The vault is not reachable right now, so its items cannot be listed.'}</span>
        <Button size="sm" variant="secondary" type="button" onclick={() => { listing = null; reloads += 1; }}>Retry</Button>
      </div>
    {:else if store !== COGNIS && !listing}
      <p class="py-4 text-sm text-muted" role="status">Loading items…</p>
    {:else if choices.length === 0}
      <p class="py-4 text-sm text-muted">{query.trim() ? 'Nothing matches.' : store === COGNIS ? 'No values saved in Cognis yet.' : 'This vault has no items Cognis can use.'}</p>
    {:else}
      <ul class="max-h-[45vh] space-y-1 overflow-y-auto" role="radiogroup" aria-label="Stored values">
        {#each choices as item (item.key)}
          <li>
            <label class="flex min-h-[44px] cursor-pointer items-center gap-3 rounded-xl px-3 py-2 text-sm hover:bg-surface-hover {selectedKey === item.key ? 'bg-inset' : ''}">
              <input type="radio" name="stored-value" class="h-4 w-4 border-control-border text-accent focus:ring-accent"
                checked={selectedKey === item.key} onchange={() => choose(item)} />
              <span class="min-w-0 flex-1">
                <span class="block truncate font-medium text-foreground">{item.title}</span>
                <span class="block truncate text-xs text-muted">{item.detail}</span>
              </span>
            </label>
            {#if selectedKey === item.key && item.fields.length > 1}
              <label class="flex items-center gap-3 px-3 py-2 pl-10 text-sm text-foreground">
                <span>Field</span>
                <select bind:value={selectedField} class="min-h-[44px] min-w-0 flex-1 rounded-xl border border-control-border bg-inset px-3 text-base text-foreground md:min-h-[36px] md:text-sm">
                  {#each item.fields as field}<option value={field}>{fieldLabel(field)}</option>{/each}
                </select>
              </label>
            {/if}
          </li>
        {/each}
      </ul>
      {#if store !== COGNIS && listing?.truncated}
        <p class="text-xs text-muted">More items match. Search to narrow the list.</p>
      {/if}
    {/if}
  {/if}
  {#if error}<p class="text-sm text-danger" role="alert">{error}</p>{/if}

  {#snippet footer()}
    <div class="flex justify-end gap-2">
      <Button variant="secondary" size="sm" type="button" disabled={busy}
        onclick={() => { if (creating) { creating = false; newValue = ''; error = ''; } else onClose(); }}>{creating ? 'Back' : 'Cancel'}</Button>
      {#if creating}
        <Button size="sm" type="button" disabled={busy || !credentialIdFromName(newName) || !newValue} onclick={create}>Save and use</Button>
      {:else}
        <Button size="sm" type="button" disabled={busy || !ready} onclick={use}>Use</Button>
      {/if}
    </div>
  {/snippet}
</BlockingDialog>
