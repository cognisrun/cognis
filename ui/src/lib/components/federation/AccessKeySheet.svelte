<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import Check from 'lucide-svelte/icons/check';
  import Copy from 'lucide-svelte/icons/copy';

  import { api, asApiError } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import Select from '$lib/components/ui/Select.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import { describeProfileTools, FEDERATION_PROFILE_ID, federationProfileChoices } from '$lib/federation';
  import type { AccessKey, AccessKeySecret, StepProfileDefinition } from '$lib/types/api';

  /**
   * Issues an access key and shows it, or shows one that an agent issued. The key is in the answer to one
   * request and in this sheet, and nowhere else.
   */
  let { agentId, agentName, issued = null, onClose, onChanged }: {
    agentId: string;
    agentName: string;
    /** A key that nobody has seen yet. */
    issued?: AccessKey | null;
    onClose: () => void;
    onChanged: () => void;
  } = $props();

  const uid = $props.id();
  const DAY = 24 * 60 * 60 * 1000;
  let waiting = $state.raw(untrack(() => issued));
  let shown = $state.raw<AccessKeySecret | null>(null);
  let profiles = $state.raw<StepProfileDefinition[]>([]);
  let form = $state({ name: '', days: '90', documents: false, profile: '', origin: '' });
  let busy = $state(false);
  let error = $state('');
  let copied = $state('');
  // Why the key does not start with the agent's own profile, when it does not.
  let profileNote = $state('');
  // A key is issued only with a profile chosen here, never one the server would have to inherit.
  let loaded = $state(false);

  onMount(async () => {
    // What people on other instances get from this agent is where the choice starts.
    const [defaults, all] = await Promise.allSettled([waiting ? null : api.agents.federation(agentId), api.workflows.stepProfiles()]);
    if (defaults.status === 'fulfilled' && defaults.value) {
      form.documents = defaults.value.returns_documents;
      form.profile = defaults.value.step_profile_id;
    }
    if (all.status === 'fulfilled') {
      profiles = all.value;
      if (form.profile && !federationProfileChoices(profiles).some((choice) => choice.value === form.profile)) {
        const name = profiles.find((one) => one.profile_id === form.profile)?.name ?? form.profile;
        profileNote = `This agent uses “${name}” for people on other instances. A new key cannot get that profile, so choose one here.`;
        form.profile = FEDERATION_PROFILE_ID;
      }
    } else if (form.profile !== FEDERATION_PROFILE_ID) {
      profileNote = `Cognis could not read the tool profiles, so this key gets the profile ${FEDERATION_PROFILE_ID}.`;
      form.profile = FEDERATION_PROFILE_ID;
    }
    form.profile ||= FEDERATION_PROFILE_ID;
    loaded = true;
  });

  // A new key gets only a profile that the server accepts.
  const choices = $derived(federationProfileChoices(profiles));

  async function run(action: () => Promise<void>): Promise<void> {
    if (busy) return;
    busy = true;
    error = '';
    try {
      await action();
    } catch (caught) {
      error = asApiError(caught).message;
    } finally {
      busy = false;
    }
  }

  /** An agent may have made the choices, so the person reads them before the key works. */
  function describe(key: AccessKey): string {
    const profile = federationProfileChoices(profiles, key.step_profile_id)
      .find((one) => one.value === key.step_profile_id)?.label ?? key.step_profile_id;
    return `It can ask for the tools of “${profile}” and ${key.returns_documents ? 'gets' : 'never gets'} documents and files with results.`;
  }

  const show = () => run(async () => {
    try {
      await issueAndShow();
    } finally {
      // Once, so that no older list replaces a newer one. A key exists also when showing it failed.
      onChanged();
    }
  });

  async function issueAndShow(): Promise<void> {
    if (!waiting) {
      waiting = await api.agents.issueAccessKey(agentId, {
        name: form.name,
        expires_at: form.days ? new Date(Date.now() + Number(form.days) * DAY).toISOString() : null,
        step_profile_id: form.profile,
        returns_documents: form.documents,
        origin: form.origin.trim() || null
      });
    }
    shown = await api.agents.showAccessKey(agentId, waiting.access_key_id);
  }

  async function copy(what: string, value: string): Promise<void> {
    try {
      await navigator.clipboard.writeText(value);
      copied = what;
    } catch {
      error = 'Your browser refused to copy. Select the text instead.';
    }
  }
</script>

{#snippet value(label: string, text: string)}
  <div class="space-y-1">
    <p class="text-sm font-medium text-foreground" id={`${uid}-${label}`}>{label}</p>
    <div class="flex items-start gap-2">
      <code class="min-w-0 flex-1 select-all rounded-xl border border-separator bg-canvas px-3 py-2 text-xs text-strong [overflow-wrap:anywhere]" aria-labelledby={`${uid}-${label}`} data-testid={`access-key-${label === 'Key' ? 'secret' : 'card'}`}>{text}</code>
      <Button variant="secondary" size="sm" aria-label={`Copy ${label.toLowerCase()}`} onclick={() => void copy(label, text)}>
        {#if copied === label}<Check class="mr-1.5 h-4 w-4" aria-hidden="true" />Copied{:else}<Copy class="mr-1.5 h-4 w-4" aria-hidden="true" />Copy{/if}
      </Button>
    </div>
  </div>
{/snippet}

<!-- The key is gone with the sheet, so a tap beside it must not close it. -->
<Sheet open {onClose} side="center" label={waiting ? `Key for ${waiting.name}` : 'New access key'} dismissible={!busy && !shown} bodyClass="space-y-5">
  {#snippet header()}
    <h2 class="text-lg font-semibold text-strong [overflow-wrap:anywhere]">{waiting ? `Key for ${waiting.name}` : 'New access key'}</h2>
  {/snippet}

  {#if shown}
    <p role="status" class="rounded-xl border border-warning-border bg-warning-subtle px-4 py-3 text-sm text-warning">
      Copy the key now. Cognis shows it only this once and keeps no copy.
    </p>
    {@render value('Key', shown.secret)}
    {@render value('Address of the Agent Card', shown.card_url)}
    <p class="text-xs text-muted">The program sends the key as a bearer token with every request, also for the card. Whoever has the key can use {agentName}.</p>
  {:else if waiting}
    <p class="text-sm text-secondary">The key was issued and nobody has seen it yet. It works once you look at it, and you can do that only once.</p>
    <p class="text-sm text-secondary [overflow-wrap:anywhere]" data-testid="access-key-choices">{describe(waiting)}</p>
  {:else}
    <form id={`${uid}-form`} class="space-y-4" onsubmit={(event) => { event.preventDefault(); void show(); }}>
      <label class="block space-y-1 text-sm text-foreground" for={`${uid}-name`}>
        <span>Program that gets the key</span>
        <Input id={`${uid}-name`} bind:value={form.name} autocomplete="off" maxlength={200} placeholder="Trip planner" />
      </label>
      <div class="space-y-1 text-sm text-foreground">
        <span>Expires</span>
        <Select label="Expires" class="w-full" value={form.days} onchange={(days) => { form.days = days; }}
          options={[{ value: '30', label: 'In 30 days' }, { value: '90', label: 'In 90 days' }, { value: '365', label: 'In a year' }, { value: '', label: 'Never' }]} />
      </div>
      {#if choices.length}
        <div class="space-y-1 text-sm text-foreground">
          <span>Tools it can ask for</span>
          {#if choices.length > 1}
            <Select label="Tools it can ask for" class="w-full" value={form.profile} onchange={(profile) => { form.profile = profile; }}
              options={choices} />
          {/if}
          <span class="block text-xs text-muted" data-testid="access-key-tools">{describeProfileTools(profiles.find((one) => one.profile_id === form.profile))}</span>
        </div>
      {/if}
      {#if profileNote}<p class="text-xs text-muted">{profileNote}</p>{/if}
      <label class="flex min-h-11 items-center gap-3 text-sm text-foreground">
        <input type="checkbox" bind:checked={form.documents} class="h-5 w-5 shrink-0 accent-accent" />
        <span>Send documents and files with results</span>
      </label>
      <label class="block space-y-1 text-sm text-foreground" for={`${uid}-origin`}>
        <span>Address of the program <span class="text-quiet">optional</span></span>
        <Input id={`${uid}-origin`} bind:value={form.origin} type="url" inputmode="url" autocomplete="off" autocapitalize="none" spellcheck="false" placeholder="https://planner.example.com" />
        <span class="block text-xs text-muted">Where the program runs. Cognis sends it a short notice there when its work is done, and refuses the key if your administrator blocks that address. Leave it empty if the program asks for results itself.</span>
      </label>
    </form>
  {/if}
  {#if error}<p role="alert" class="text-sm text-danger [overflow-wrap:anywhere]">{error}</p>{/if}

  {#snippet footer()}
    <div class="flex flex-wrap items-center justify-end gap-2">
      {#if shown}
        <Button size="sm" onclick={onClose}>Done</Button>
      {:else}
        <Button variant="secondary" size="sm" disabled={busy} onclick={onClose}>Cancel</Button>
        {#if waiting}
          <Button size="sm" disabled={busy} onclick={() => void show()}>Show key</Button>
        {:else}
          <Button size="sm" type="submit" form={`${uid}-form`} disabled={busy || !loaded || !form.name.trim()}>{busy ? 'Issuing…' : 'Issue key'}</Button>
        {/if}
      {/if}
    </div>
  {/snippet}
</Sheet>
