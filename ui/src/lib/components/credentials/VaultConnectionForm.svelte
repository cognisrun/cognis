<script lang="ts">
  import { tick } from 'svelte';

  import { api } from '$lib/api/client';
  import { restoreFocus } from '$lib/components/credentials/focus';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import {
    isVaultAccount,
    newAccountCredentialId,
    requestErrorMessage,
    testResultText,
    type VaultAgent
  } from '$lib/credential-store';
  import type {
    CredentialMetadata,
    CredentialStoreCollection,
    CredentialStoreConnection,
    CredentialStoreOperator,
    CredentialStoreServer,
    CredentialStoreServerInfo,
    CredentialStoreTestResult
  } from '$lib/types/api';

  const NEW_ACCOUNT = '__new__';

  let { open, connection = null, servers, credentials, agents, onClose, onSaved, onCredentialsChanged, onOperatorsChanged } = $props<{
    open: boolean;
    /** The connection to edit; none creates one. */
    connection?: CredentialStoreConnection | null;
    servers: CredentialStoreServerInfo[];
    credentials: CredentialMetadata[];
    /** The user's own agents: the only ones that can operate a vault. */
    agents: VaultAgent[];
    onClose: () => void;
    onSaved: (connection: CredentialStoreConnection) => void | Promise<void>;
    /** The vault account credential was written; the credential list is stale. */
    onCredentialsChanged: () => void | Promise<void>;
    /** Edit only: operators change at once, as the person toggles an agent. */
    onOperatorsChanged: (connectionId: string, operators: CredentialStoreOperator[]) => void;
  }>();

  const editing = $derived(connection !== null);
  let name = $state('');
  let server = $state<CredentialStoreServer>('bitwarden_us');
  let baseUrl = $state('');
  let accountChoice = $state(NEW_ACCOUNT);
  let replaceAccount = $state(false);
  let account = $state({ email: '', client_id: '', client_secret: '', master_password: '' });
  /** The account written by this form: later attempts reuse it instead of writing another. */
  let writtenAccount = $state<{ credential_id: string; label: string } | null>(null);
  let operatorIds = $state<string[]>([]);
  let readOnly = $state(true);
  /** Where new items go; empty keeps them among the account's own items. */
  let newItemsCollection = $state('');
  /** What the vault lists; none while it is not known. */
  let collections = $state<CredentialStoreCollection[] | null>(null);
  let collectionsError = $state('');
  let error = $state('');
  let busy = $state(false);
  let testing = $state(false);
  let testResult = $state<CredentialStoreTestResult | null>(null);
  let wasOpen = false;

  const selectedServer = $derived(servers.find((candidate: CredentialStoreServerInfo) => candidate.id === server));
  const needsBaseUrl = $derived(selectedServer?.requires_base_url ?? server === 'custom');
  const accountOptions = $derived.by(() => {
    const options = credentials
      .filter(isVaultAccount)
      .map((credential: CredentialMetadata) => ({ id: credential.credential_id, label: credential.label }));
    if (writtenAccount && !options.some((option: { id: string }) => option.id === writtenAccount?.credential_id)) {
      options.push({ id: writtenAccount.credential_id, label: writtenAccount.label });
    }
    return options;
  });
  /** The saved connection still points at the vault whose collections are shown. */
  const sameVault = $derived(
    connection !== null
    && server === connection.server
    && (needsBaseUrl ? baseUrl.trim() : null) === connection.base_url
    && accountChoice === connection.credential_id
  );
  // Replaced details can sign in to another account, whose collections nobody has listed yet.
  const choosesCollection = $derived(open && !readOnly && sameVault && !replaceAccount);
  const collectionOptions = $derived.by(() => {
    const options = (collections ?? [])
      .filter((collection: CredentialStoreCollection) => collection.writable)
      .map((collection: CredentialStoreCollection) => ({ id: collection.collection_id, label: collection.name ?? 'Unnamed collection' }));
    if (newItemsCollection && !options.some((option: { id: string }) => option.id === newItemsCollection)) {
      options.push({ id: newItemsCollection, label: collections ? 'Collection not available' : 'Current collection' });
    }
    return options;
  });
  const writingAccount = $derived(accountChoice === NEW_ACCOUNT || (editing && replaceAccount));
  /** New details would overwrite the account the live connection signs in with; only Save may do that. */
  const replacingLiveAccount = $derived(editing && replaceAccount);

  $effect(() => {
    if (open && !wasOpen) reset();
    // Typed account details never outlive the form.
    if (!open && wasOpen) clearAccount();
    wasOpen = open;
  });

  $effect(() => {
    if (choosesCollection && connection && collections === null && !collectionsError) void loadCollections(connection.connection_id);
  });

  async function loadCollections(connectionId: string): Promise<void> {
    try {
      const listing = await api.credentialStores.items(connectionId);
      if (connection?.connection_id !== connectionId) return;
      if (listing.state === 'ok') collections = listing.collections;
      else collectionsError = 'The vault is not answering. Open this form again to list its collections.';
    } catch (caught) {
      collectionsError = requestErrorMessage(caught, 'list the collections');
    }
  }

  /** Drop typed account details the person no longer uses (another account was chosen, the form closed). */
  function clearAccount(): void {
    account = { email: '', client_id: '', client_secret: '', master_password: '' };
  }

  function reset(): void {
    name = connection?.name ?? '';
    server = connection?.server ?? 'bitwarden_us';
    baseUrl = connection?.base_url ?? '';
    accountChoice = connection?.credential_id ?? (accountOptions[0]?.id ?? NEW_ACCOUNT);
    replaceAccount = false;
    account = { email: '', client_id: '', client_secret: '', master_password: '' };
    writtenAccount = null;
    operatorIds = connection ? connection.operators.map((operator: CredentialStoreOperator) => operator.agent_id) : [];
    readOnly = connection?.read_only ?? true;
    newItemsCollection = connection?.new_items_collection_id ?? '';
    collections = null;
    collectionsError = '';
    error = '';
    busy = false;
    testing = false;
    testResult = null;
  }

  interface AccountSecrets { email: string; client_id: string; client_secret: string; master_password: string }

  /**
   * Everything one submit uses besides the account secrets, read once at the click so a later
   * edit cannot change it. The secrets travel separately and end at the account write.
   */
  interface Draft {
    name: string;
    server: CredentialStoreServer;
    baseUrl: string | null;
    needsName: boolean;
    accountChoice: string;
    writing: boolean;
    replacing: boolean;
    operatorIds: string[];
    readOnly: boolean;
    /** Absent when the vault changes: its collections are not known yet. */
    newItemsCollection?: string | null;
  }

  function snapshot(needsName: boolean): { draft: Draft; secrets: AccountSecrets } {
    const draft: Draft = {
      name: name.trim(),
      server,
      baseUrl: needsBaseUrl ? baseUrl.trim() : null,
      needsName,
      accountChoice,
      writing: writingAccount,
      replacing: editing && replaceAccount,
      operatorIds: [...operatorIds],
      readOnly,
      ...(choosesCollection ? { newItemsCollection: newItemsCollection || null } : {})
    };
    // Only a submit that writes the account carries its details.
    const secrets = writingAccount
      ? { ...account }
      : { email: '', client_id: '', client_secret: '', master_password: '' };
    return { draft, secrets };
  }

  /** The credential ID of the account to use; writes the account first when the draft carries new details. */
  async function resolveAccount(draft: Draft, secrets: AccountSecrets): Promise<string> {
    if (!draft.writing) return draft.accountChoice;
    const replacing = draft.replacing && connection;
    const credentialId = replacing
      ? connection.credential_id
      : newAccountCredentialId([
        ...credentials,
        ...(writtenAccount ? [{ credential_id: writtenAccount.credential_id }] : [])
      ] as CredentialMetadata[]);
    const label = replacing
      ? (connection.credential_label ?? `${draft.name || 'Vault'} account`)
      : `${draft.name || 'Vault'} account`;
    try {
      await api.credentials.upsert({
        credential_id: credentialId,
        kind: 'bitwarden_account',
        label,
        payload: { ...secrets },
        metadata: {},
        scope: 'user'
      });
    } finally {
      // Written or refused, the copy of the secrets ends here; the visible fields keep what was typed.
      secrets.email = secrets.client_id = secrets.client_secret = secrets.master_password = '';
    }
    // The secrets leave the form as soon as they are saved; the account is chosen like any other.
    account = { email: '', client_id: '', client_secret: '', master_password: '' };
    writtenAccount = { credential_id: credentialId, label };
    accountChoice = credentialId;
    replaceAccount = false;
    await onCredentialsChanged();
    return credentialId;
  }

  function problem(draft: Draft, secrets: AccountSecrets): string {
    if (draft.needsName && !draft.name) return 'Give the connection a name.';
    if (draft.baseUrl !== null && !draft.baseUrl.toLowerCase().startsWith('https://')) {
      return 'Enter the server address, starting with https://.';
    }
    if (draft.writing && Object.values(secrets).some((value) => value.trim() === '')) {
      return 'Enter the email, client ID, client secret and master password of the vault account.';
    }
    return '';
  }

  async function run(
    needsName: boolean,
    operation: string,
    action: (draft: Draft, credentialId: string) => Promise<void>
  ): Promise<void> {
    if (busy) return;
    const origin = document.activeElement;
    const { draft, secrets } = snapshot(needsName);
    error = problem(draft, secrets);
    if (error) return;
    busy = true;
    try {
      await action(draft, await resolveAccount(draft, secrets));
    } catch (caught) {
      error = requestErrorMessage(caught, operation);
    } finally {
      busy = false;
      testing = false;
      await tick();
      restoreFocus(origin, sheetRoot());
    }
  }

  async function test(): Promise<void> {
    if (busy || replacingLiveAccount) return;
    testResult = null;
    testing = true;
    await run(false, 'test the connection', async (draft, credentialId) => {
      testResult = await api.credentialStores.testDraft({
        server: draft.server,
        base_url: draft.baseUrl,
        credential_id: credentialId
      });
    });
    testing = false;
  }

  async function save(): Promise<void> {
    await run(true, editing ? 'save the connection' : 'connect the vault', async (draft, credentialId) => {
      const saved = connection
        ? await api.credentialStores.update(connection.connection_id, {
          name: draft.name,
          credential_id: credentialId,
          server: draft.server,
          base_url: draft.baseUrl,
          read_only: draft.readOnly,
          ...(draft.newItemsCollection === undefined ? {} : { new_items_collection_id: draft.newItemsCollection })
        })
        : await api.credentialStores.create({
          name: draft.name,
          credential_id: credentialId,
          server: draft.server,
          base_url: draft.baseUrl,
          enabled: true,
          read_only: draft.readOnly,
          operators: draft.operatorIds.map((agent_id) => ({ agent_id, mode: 'read' as const }))
        });
      await onSaved(saved);
    });
  }

  async function toggleOperator(agentId: string, input: HTMLInputElement): Promise<void> {
    const on = input.checked;
    if (busy) {
      input.checked = !on;
      return;
    }
    if (!connection) {
      operatorIds = on ? [...operatorIds, agentId] : operatorIds.filter((id) => id !== agentId);
      return;
    }
    error = '';
    const origin = document.activeElement;
    busy = true;
    try {
      const operators = on
        ? await api.credentialStores.setOperator(connection.connection_id, agentId)
        : await api.credentialStores.removeOperator(connection.connection_id, agentId);
      operatorIds = operators.map((operator: CredentialStoreOperator) => operator.agent_id);
      onOperatorsChanged(connection.connection_id, operators);
    } catch (caught) {
      input.checked = !on;
      error = requestErrorMessage(caught, 'change the operators');
    } finally {
      busy = false;
      await tick();
      restoreFocus(origin, sheetRoot());
    }
  }

  let pendingEl = $state<HTMLElement | null>(null);
  const sheetRoot = () => pendingEl?.closest('[role="dialog"]') ?? null;

  // A pending submit disables every control; focus stays in the sheet, on this element.
  $effect(() => {
    if (busy) pendingEl?.focus();
  });

  function holdTab(event: KeyboardEvent): void {
    if (busy && event.key === 'Tab') event.preventDefault();
  }

  const fieldClass = 'w-full rounded-xl border border-control-border bg-inset px-3 py-2 text-base text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent min-h-[44px] md:min-h-[36px] md:text-sm';
  const title = $derived(editing ? 'Edit vault connection' : 'Connect a vault');
</script>

<Sheet {open} {onClose} side="center" label={title} dismissible={!busy} bodyClass="space-y-4">
  {#snippet header()}
    <h2 class="text-lg font-semibold text-strong">{title}</h2>
  {/snippet}

  <!-- svelte-ignore a11y_no_noninteractive_element_interactions -- Tab is held here only while an action is pending -->
  <div bind:this={pendingEl} tabindex="-1" role="status" class="sr-only" onkeydown={holdTab}>{busy ? 'Working…' : ''}</div>

  <label class="block space-y-1 text-sm">
    <span class="font-medium text-strong">Name</span>
    <Input bind:value={name} placeholder="Personal vault" autocomplete="off" disabled={busy} />
  </label>

  <div class="space-y-1 text-sm">
    <label class="block space-y-1">
      <span class="font-medium text-strong">Server</span>
      <select bind:value={server} class={fieldClass} disabled={busy}>
        {#each servers as option (option.id)}
          <option value={option.id}>{option.label}{option.verified ? '' : ' (Unverified)'}</option>
        {/each}
      </select>
    </label>
    {#if selectedServer && !selectedServer.verified}
      <p class="text-xs text-muted">Unverified: this server has not been tested with Cognis yet.</p>
    {/if}
  </div>

  {#if needsBaseUrl}
    <label class="block space-y-1 text-sm">
      <span class="font-medium text-strong">Server address</span>
      <Input bind:value={baseUrl} placeholder="https://vault.example.org" autocomplete="off" disabled={busy} />
    </label>
  {/if}

  <div class="space-y-3 rounded-2xl border border-separator bg-canvas/60 p-4">
    <label class="block space-y-1 text-sm">
      <span class="font-medium text-strong">Account</span>
      <select bind:value={accountChoice} class={fieldClass} disabled={busy} onchange={() => { replaceAccount = false; if (accountChoice !== NEW_ACCOUNT) clearAccount(); }}>
        {#each accountOptions as option (option.id)}
          <option value={option.id}>{option.label}</option>
        {/each}
        <option value={NEW_ACCOUNT}>New account…</option>
      </select>
    </label>
    {#if editing && connection && accountChoice === connection.credential_id}
      <label class="flex items-center gap-2 text-sm text-secondary">
        <input type="checkbox" bind:checked={replaceAccount} disabled={busy} onchange={() => { if (!replaceAccount) clearAccount(); }} />
        <span>Replace the account details</span>
      </label>
    {/if}
    {#if writingAccount}
      <p class="text-xs text-muted">Saved in Cognis and used only to open this vault. Agents cannot read it, and it is never shown again.</p>
      <label class="block space-y-1 text-sm">
        <span class="font-medium text-strong">Email</span>
        <Input bind:value={account.email} autocomplete="off" disabled={busy} />
      </label>
      <label class="block space-y-1 text-sm">
        <span class="font-medium text-strong">Client ID</span>
        <Input type="password" bind:value={account.client_id} autocomplete="new-password" disabled={busy} />
      </label>
      <label class="block space-y-1 text-sm">
        <span class="font-medium text-strong">Client secret</span>
        <Input type="password" bind:value={account.client_secret} autocomplete="new-password" disabled={busy} />
      </label>
      <label class="block space-y-1 text-sm">
        <span class="font-medium text-strong">Master password</span>
        <Input type="password" bind:value={account.master_password} autocomplete="new-password" disabled={busy} />
      </label>
    {/if}
  </div>

  <div class="space-y-2 text-sm">
    <label class="flex min-h-[44px] items-center justify-between gap-3 md:min-h-0">
      <span class="font-medium text-strong">Read-only</span>
      <input type="checkbox" role="switch" bind:checked={readOnly} disabled={busy} aria-describedby="vault-read-only-hint" />
    </label>
    <p id="vault-read-only-hint" class="text-xs text-muted">
      {readOnly
        ? 'Cognis never changes this vault.'
        : 'Values you enter for your agents can be saved here, and agents can move linked items to the trash. The vault account decides what it may change.'}
    </p>
    {#if choosesCollection}
      <label class="block space-y-1">
        <span class="font-medium text-strong">New items go to</span>
        <select bind:value={newItemsCollection} class={fieldClass} disabled={busy}>
          <option value="">The account's own items</option>
          {#each collectionOptions as option (option.id)}
            <option value={option.id}>{option.label}</option>
          {/each}
        </select>
      </label>
      {#if collectionsError}
        <p class="text-xs text-danger" role="alert">{collectionsError}</p>
      {:else if collections === null}
        <p class="text-xs text-muted" role="status">Loading collections…</p>
      {:else if newItemsCollection === ''}
        <p class="text-xs text-muted">Only the vault account sees them.</p>
      {/if}
    {:else if !readOnly}
      <p class="text-xs text-muted">
        {sameVault && newItemsCollection
          ? 'New items keep going to the current collection. Check it after saving.'
          : "New items go among the account's own items. After saving you can choose a collection."}
      </p>
    {/if}
  </div>

  {#if agents.length > 0}
    <fieldset class="space-y-2 text-sm">
      <legend class="font-medium text-strong">Agents that can link items</legend>
      <p class="text-xs text-muted">These agents link vault items without asking you first.</p>
      {#each agents as agent (agent.agent_id)}
        <label class="flex min-h-[44px] items-center gap-2 md:min-h-0">
          <input
            type="checkbox"
            checked={operatorIds.includes(agent.agent_id)}
            disabled={busy}
            onchange={(event) => toggleOperator(agent.agent_id, event.currentTarget)}
          />
          <span>{agent.name}</span>
        </label>
      {/each}
    </fieldset>
  {/if}

  {#if testResult}
    <p class={testResult.ok ? 'text-sm text-success' : 'text-sm text-danger'} role="status" data-testid="vault-test-result">{testResultText(testResult)}</p>
  {/if}
  {#if error}<p class="text-sm text-danger" role="alert">{error}</p>{/if}

  {#snippet footer()}
    <div class="flex flex-wrap justify-end gap-3">
      {#if replacingLiveAccount}<p class="mr-auto self-center text-xs text-muted">Save first to test new account details</p>{/if}
      <Button variant="ghost" onclick={onClose} disabled={busy}>Cancel</Button>
      <Button variant="secondary" onclick={test} disabled={busy || replacingLiveAccount}>{testing ? 'Testing…' : 'Test'}</Button>
      <Button onclick={save} disabled={busy}>{editing ? 'Save' : 'Connect'}</Button>
    </div>
  {/snippet}
</Sheet>
