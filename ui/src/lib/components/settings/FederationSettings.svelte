<script lang="ts">
  import { onMount } from 'svelte';
  import Check from 'lucide-svelte/icons/check';
  import X from 'lucide-svelte/icons/x';

  import { api, asApiError } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import Switch from '$lib/components/ui/Switch.svelte';
  import { confirmAction, type ConfirmOptions } from '$lib/stores/confirm';
  import { workspaceHealth } from '$lib/system';
  import type { FederationMode, FederationStatus, FederationUnavailableReason } from '$lib/types/api';

  type InstanceList = 'trusted_instances' | 'blocked_instances';

  const INACTIVE: Record<FederationUnavailableReason, { title: string; action: string; broken?: boolean }> = {
    federation_disabled: {
      title: 'Federation is turned off',
      action: 'To turn it on, choose who may connect.'
    },
    no_public_https_origin: {
      title: 'Not active: no public HTTPS address',
      action: 'Set COGNIS_PUBLIC_BASE_URL to the https:// address at which other instances can reach this one, then restart Cognis.'
    },
    federation_key_missing: {
      title: 'Not active: no federation key',
      action: 'Provide a key file at COGNIS_FEDERATION_KEYS_PATH, then restart Cognis. The deployment guide shows how to make one.'
    },
    federation_key_invalid: {
      title: 'Not active: the key file can’t be used',
      action: 'Restore the original key file, then restart Cognis. The server log says what is wrong with it.',
      broken: true
    },
    federation_ca_invalid: {
      title: 'Not active: the certificate file can’t be used',
      action: 'Fix or remove the file named in COGNIS_FEDERATION_CA_FILE, then restart Cognis.',
      broken: true
    }
  };

  const MODES: { value: FederationMode; label: string; help: string }[] = [
    { value: 'open', label: 'Everyone', help: 'Any Cognis instance except the blocked ones.' },
    { value: 'allowlist', label: 'Trusted only', help: 'Only the instances on the trusted list.' },
    { value: 'off', label: 'Nobody', help: 'Federation is turned off.' }
  ];

  const LISTS: { key: InstanceList; title: string; add: string; help: string }[] = [
    {
      key: 'trusted_instances',
      title: 'Trusted instances',
      add: 'Add trusted instance',
      help: 'What a trusted instance shares arrives right away, without the recipient accepting it first. Instances that trust each other also find each other’s people who chose to be listed. A trusted instance can sign in its people to the accounts here that they linked to it.'
    },
    {
      key: 'blocked_instances',
      title: 'Blocked instances',
      add: 'Add blocked instance',
      help: 'Nothing is exchanged with a blocked instance, even if it is also trusted. Shares with it pause until you unblock it.'
    }
  ];

  let status = $state<FederationStatus | null>(null);
  let loadError = $state('');
  let busy = $state(false);
  let chosenMode = $state<FederationMode | null>(null);
  let modeError = $state('');
  let drafts = $state<Record<InstanceList, string>>({ trusted_instances: '', blocked_instances: '' });
  let errors = $state<Record<InstanceList, string>>({ trusted_instances: '', blocked_instances: '' });

  const selectedMode = $derived(chosenMode ?? status?.mode);

  async function load(): Promise<void> {
    loadError = '';
    try {
      status = await api.system.federation();
    } catch (caught) {
      loadError = asApiError(caught).message;
    }
  }

  // Switching to a narrower mode pauses shares, so it is confirmed first.
  function pauseWarning(current: FederationStatus, mode: FederationMode): ConfirmOptions | null {
    if (mode === 'off') {
      return {
        title: 'Turn federation off?',
        message: 'Shares with other instances pause. They come back when you turn federation on again.',
        confirmLabel: 'Turn off',
        variant: 'primary'
      };
    }
    if (mode === 'allowlist' && current.mode === 'open') {
      return {
        title: 'Allow only trusted instances?',
        message: `${current.trusted_instances.length ? 'Shares with instances that are not on the trusted list pause.' : 'The trusted list is empty, so all shares pause.'} They come back when you trust the instance or allow everyone again.`,
        confirmLabel: 'Allow trusted only',
        variant: 'primary'
      };
    }
    return null;
  }

  async function chooseMode(mode: FederationMode): Promise<void> {
    if (!status || busy) return;
    chosenMode = mode;
    modeError = '';
    const warning = pauseWarning(status, mode);
    if (warning && !(await confirmAction(warning))) {
      chosenMode = null;
      return;
    }
    busy = true;
    try {
      await api.settings.update('federation.mode', mode);
      await load();
      void workspaceHealth.refresh();
    } catch (caught) {
      modeError = asApiError(caught).message;
    } finally {
      chosenMode = null;
      busy = false;
    }
  }

  let keysError = $state('');

  async function setAccessKeys(enabled: boolean): Promise<void> {
    if (busy) return;
    if (!enabled && !(await confirmAction({
      title: 'Turn access keys off?',
      message: 'Programs outside Cognis can no longer use agents, and what runs for them stops. Their keys work again when you turn this on.',
      confirmLabel: 'Turn off',
      variant: 'primary'
    }))) return;
    busy = true;
    keysError = '';
    try {
      await api.settings.update('a2a.access_keys_enabled', enabled);
      await load();
    } catch (caught) {
      keysError = asApiError(caught).message;
    } finally {
      busy = false;
    }
  }

  async function changeList(list: InstanceList, change: (current: string[]) => string[]): Promise<boolean> {
    busy = true;
    errors[list] = '';
    try {
      // Read again first: an agent may have changed the list since this page loaded.
      const current = (await api.system.federation())[list];
      await api.settings.update(`federation.${list}`, change(current));
      await load();
      return true;
    } catch (caught) {
      errors[list] = asApiError(caught).message;
      return false;
    } finally {
      busy = false;
    }
  }

  async function add(list: InstanceList): Promise<void> {
    const address = drafts[list].trim();
    if (!address || busy) return;
    // People type a bare host name. The server validates whatever is sent.
    const origin = address.includes('://') ? address : `https://${address}`;
    if (await changeList(list, (current) => [...current, origin])) drafts[list] = '';
  }

  onMount(load);
</script>

<div class="max-w-2xl space-y-6" data-testid="federation-settings">
  <div>
    <h2 class="text-xl font-semibold text-strong">Federation</h2>
    <p class="mt-1 text-sm text-muted">Sharing between people here and people on other Cognis instances.</p>
  </div>

  {#if loadError}
    <div class="flex flex-wrap items-center gap-3">
      <p role="alert" class="text-sm text-danger">Unable to read the federation status: {loadError}</p>
      <Button variant="secondary" onclick={load}>Try again</Button>
    </div>
  {/if}

  {#if status}
    {@const inactive = status.reason ? INACTIVE[status.reason] : null}
    <Card class="p-4 sm:p-5">
      <div class="flex gap-3" role="status">
        <span aria-hidden="true" class={['mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full', status.active ? 'bg-success' : inactive?.broken ? 'bg-warning' : 'bg-muted']}></span>
        <div class="min-w-0">
          <h3 class="text-base font-semibold text-strong">{inactive?.title ?? 'Federation is active'}</h3>
          <p class="mt-1 break-words text-sm text-secondary">
            {#if inactive}
              {inactive.action}
            {:else if status.mode === 'allowlist' && status.trusted_instances.length === 0}
              No instance is trusted yet, so nobody can connect.
            {:else}
              Other instances reach this one at {status.origin}.
            {/if}
          </p>
        </div>
      </div>
    </Card>

    <fieldset disabled={busy}>
      <legend class="px-4 text-sm font-semibold text-foreground sm:px-5">Who may connect</legend>
      <Card class="mt-2 overflow-hidden">
        {#each MODES as option (option.value)}
          <label class="flex min-h-11 cursor-pointer items-center gap-3 border-b border-separator px-4 py-3 last:border-b-0 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-inset has-[:focus-visible]:ring-accent sm:px-5">
            <input type="radio" name="federation-mode" class="sr-only" value={option.value} aria-label={option.label} aria-describedby={`federation-mode-${option.value}`}
              checked={selectedMode === option.value} onchange={() => void chooseMode(option.value)} />
            <span class="min-w-0 flex-1">
              <span class="block text-sm font-medium text-foreground">{option.label}</span>
              <span id={`federation-mode-${option.value}`} class="block text-sm text-muted">{option.help}</span>
            </span>
            <Check class={['h-5 w-5 shrink-0 text-accent', selectedMode !== option.value && 'invisible'].filter(Boolean).join(' ')} aria-hidden="true" />
          </label>
        {/each}
      </Card>
      {#if modeError}<p role="alert" class="mt-2 px-4 text-sm text-danger sm:px-5">{modeError}</p>{/if}
      {#if inactive && status.reason !== 'federation_disabled'}
        <p class="mt-2 px-4 text-xs text-muted sm:px-5">Your choice takes effect once federation is active.</p>
      {/if}
    </fieldset>

    {#each LISTS as list (list.key)}
      <section aria-labelledby={`federation-${list.key}`}>
        <h3 id={`federation-${list.key}`} class="px-4 text-sm font-semibold text-foreground sm:px-5">{list.title}</h3>
        <Card class="mt-2 overflow-hidden">
          {#if status[list.key].length}
            <ul>
              {#each status[list.key] as origin (origin)}
                <li class="flex items-center gap-2 border-b border-separator py-1 pl-4 pr-1 sm:pl-5 sm:pr-2">
                  <span class="min-w-0 flex-1 break-all text-sm text-foreground">{origin}</span>
                  {#if list.key === 'trusted_instances' && status.blocked_instances.includes(origin)}
                    <span class="shrink-0 text-xs text-muted">Blocked</span>
                  {/if}
                  <Button variant="ghost" size="icon-mobile" aria-label={`Remove ${origin}`} title="Remove" disabled={busy}
                    onclick={() => void changeList(list.key, (current) => current.filter((item) => item !== origin))}>
                    <X class="h-4 w-4" aria-hidden="true" />
                  </Button>
                </li>
              {/each}
            </ul>
          {/if}
          <form class="p-3 sm:px-4" aria-label={list.add} onsubmit={(event) => { event.preventDefault(); void add(list.key); }}>
            <div class="flex items-center gap-2">
              <Input bind:value={drafts[list.key]} disabled={busy} inputmode="url" autocapitalize="none" autocorrect="off" autocomplete="off" spellcheck="false"
                aria-label={`Address for ${list.title.toLowerCase()}`} placeholder="https://cognis.example.org"
                aria-invalid={errors[list.key] ? 'true' : undefined} aria-describedby={errors[list.key] ? `federation-${list.key}-error` : undefined}
                oninput={() => { errors[list.key] = ''; }} />
              <Button type="submit" variant="secondary" class="min-h-11 shrink-0 md:min-h-[36px]" aria-label={list.add} disabled={busy || !drafts[list.key].trim()}>Add</Button>
            </div>
            {#if errors[list.key]}
              <p id={`federation-${list.key}-error`} role="alert" class="mt-2 break-words text-sm text-danger">{errors[list.key]}</p>
            {/if}
          </form>
        </Card>
        <p class="mt-2 px-4 text-xs text-muted sm:px-5">{list.help}</p>
      </section>
    {/each}

    <section aria-labelledby="federation-access-keys">
      <h3 id="federation-access-keys" class="px-4 text-sm font-semibold text-foreground sm:px-5">Programs outside Cognis</h3>
      <Card class="mt-2 flex min-h-11 items-center gap-3 px-4 py-3 sm:px-5">
        <label for="federation-access-keys-switch" class="min-w-0 flex-1 text-sm font-medium text-foreground">Allow access keys</label>
        <Switch id="federation-access-keys-switch" checked={status.access_keys_enabled} disabled={busy}
          describedby="federation-access-keys-help" onchange={(next) => void setAccessKeys(next)} />
      </Card>
      {#if keysError}<p role="alert" class="mt-2 px-4 text-sm text-danger sm:px-5">{keysError}</p>{/if}
      <p id="federation-access-keys-help" class="mt-2 px-4 text-xs text-muted sm:px-5">Owners can give a program that speaks A2A a key to use one of their agents. This does not depend on who may connect above. A program whose address is blocked cannot use its key.</p>
    </section>
  {:else if !loadError}
    <p role="status" class="text-sm text-muted">Loading federation status…</p>
  {/if}
</div>
