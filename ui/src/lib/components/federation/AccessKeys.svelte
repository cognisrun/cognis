<script lang="ts">
  import { onMount } from 'svelte';
  import Plus from 'lucide-svelte/icons/plus';

  import { api, asApiError } from '$lib/api/client';
  import AccessKeySheet from '$lib/components/federation/AccessKeySheet.svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import { confirmAction } from '$lib/stores/confirm';
  import { formatAbsoluteTime, formatRelativeTime } from '$lib/time';
  import type { AccessKey, AccessKeyRefusal } from '$lib/types/api';

  /** Keys with which programs outside Cognis use an agent. For its owner; independent of federation. */
  let { agentId, agentName }: { agentId: string; agentName: string } = $props();

  let keys = $state.raw<AccessKey[] | null>(null);
  // Why no key works here at the moment.
  let refusal = $state.raw<AccessKeyRefusal | null>(null);
  let error = $state('');
  let open = $state.raw<{ issued: AccessKey | null } | null>(null);
  let revoking = $state('');
  const titleId = $props.id();
  const DATE: Intl.DateTimeFormatOptions = { dateStyle: 'medium' };

  async function load(): Promise<void> {
    error = '';
    try {
      const page = await api.agents.accessKeys(agentId);
      keys = page.keys;
      refusal = page.unavailable_reason ?? null;
    } catch (caught) {
      error = asApiError(caught).message;
    }
  }

  onMount(() => void load());

  async function revoke(key: AccessKey): Promise<void> {
    const sure = await confirmAction({
      title: `Revoke the key of ${key.name}?`,
      message: 'The program loses access at once, and what it has running is stopped. This cannot be undone.',
      confirmLabel: 'Revoke'
    });
    if (!sure) return;
    revoking = key.access_key_id;
    try {
      await api.agents.revokeAccessKey(agentId, key.access_key_id);
      await load();
    } catch (caught) {
      error = asApiError(caught).message;
    } finally {
      revoking = '';
    }
  }

  function describe(key: AccessKey): string {
    const parts = [key.last_used_at ? `Used ${formatRelativeTime(key.last_used_at)}` : 'Not used yet'];
    if (key.expires_at) parts.push(`${key.status === 'expired' ? 'Expired' : 'Expires'} ${formatAbsoluteTime(key.expires_at, DATE)}`);
    if (key.origin) parts.push(new URL(key.origin).host);
    return parts.join(' · ');
  }

  const WHY: Record<AccessKeyRefusal, string> = {
    access_keys_disabled: 'Access keys are turned off on this Cognis. An administrator can turn them on in the settings.',
    no_public_address: 'This Cognis has no public HTTPS address, so no program can reach it.',
    origin_blocked: 'The address of this program is on the list of blocked instances.'
  };

  const STATUS: Record<AccessKey['status'], string> = {
    active: '', not_shown: 'Not seen yet', expired: 'Expired', unavailable: 'Unavailable'
  };
</script>

<section aria-labelledby={titleId} data-testid="access-keys">
  <Card class="p-4 sm:p-5">
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div class="min-w-0 flex-1 basis-56">
        <h2 id={titleId} class="text-lg font-semibold text-strong">Programs outside Cognis (A2A)</h2>
        <p class="mt-1 text-sm text-muted">Give a program that speaks A2A a key to use this agent. Your agent then works for whoever has the key. People on another Cognis need no key: share the agent with them instead.</p>
      </div>
      {#if !refusal}
        <Button variant="secondary" size="sm" onclick={() => { open = { issued: null }; }}>
          <Plus class="mr-1.5 h-4 w-4" aria-hidden="true" />New key
        </Button>
      {/if}
    </div>
    {#if refusal}
      <p role="status" class="mt-4 rounded-xl border border-warning-border bg-warning-subtle px-4 py-3 text-sm text-warning" data-testid="access-keys-unavailable">{WHY[refusal]}</p>
    {/if}
    {#if error}
      <p role="alert" class="mt-4 flex flex-wrap items-center gap-3 text-sm text-danger">{error} <Button variant="secondary" size="sm" onclick={() => void load()}>Retry</Button></p>
    {/if}
    {#if keys?.length}
      <ul class="mt-4 divide-y divide-separator" aria-label="Access keys">
        {#each keys as key (key.access_key_id)}
          <li class="flex flex-wrap items-center gap-x-3 gap-y-2 py-3" data-access-key={key.access_key_id}>
            <div class="min-w-0 flex-1 basis-48">
              <p class="flex flex-wrap items-center gap-2 text-sm font-medium text-strong [overflow-wrap:anywhere]">
                {key.name}
                {#if STATUS[key.status]}<Badge class="border-warning-border bg-warning-subtle text-warning">{STATUS[key.status]}</Badge>{/if}
              </p>
              <p class="mt-0.5 text-xs text-muted [overflow-wrap:anywhere]">{describe(key)}</p>
              {#if key.status === 'unavailable' && key.unavailable_reason && key.unavailable_reason !== refusal}<p class="mt-0.5 text-xs text-muted">{WHY[key.unavailable_reason]}</p>{/if}
            </div>
            <div class="flex shrink-0 gap-2">
              {#if key.status === 'not_shown' && !refusal}
                <Button size="sm" aria-label={`Show the key of ${key.name}`} onclick={() => { open = { issued: key }; }}>Show key</Button>
              {/if}
              <Button size="sm" variant="danger" aria-label={`Revoke the key of ${key.name}`} disabled={revoking === key.access_key_id} onclick={() => void revoke(key)}>Revoke</Button>
            </div>
          </li>
        {/each}
      </ul>
    {:else if keys}
      <p class="mt-4 rounded-2xl border border-dashed border-separator px-4 py-3 text-sm text-quiet">No program has a key for this agent.</p>
    {/if}
  </Card>
</section>

{#if open}
  <AccessKeySheet {agentId} {agentName} issued={open.issued} onClose={() => { open = null; }} onChanged={() => void load()} />
{/if}
