<script lang="ts">
  import { onMount } from 'svelte';
  import Globe from 'lucide-svelte/icons/globe';
  import Plus from 'lucide-svelte/icons/plus';

  import { api, asApiError } from '$lib/api/client';
  import ExternalAgentSheet from '$lib/components/federation/ExternalAgentSheet.svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import { openQuickChat } from '$lib/chat/quick-chat';
  import { auth } from '$lib/stores/auth';
  import type { ExternalAgent } from '$lib/types/api';

  /** The person's agents outside Cognis. Mount only while federation is active. */
  let agents = $state.raw<ExternalAgent[] | null>(null);
  let error = $state('');
  let open = $state.raw<{ agent: ExternalAgent | null } | null>(null);
  const titleId = $props.id();
  const mayChange = $derived($auth.user?.role !== 'viewer');

  async function load(): Promise<void> {
    error = '';
    try {
      agents = await api.externalAgents.list();
    } catch (caught) {
      error = asApiError(caught).message;
    }
  }

  onMount(() => void load());
</script>

<section aria-labelledby={titleId} class="space-y-3" data-testid="external-agents">
  <div class="flex flex-wrap items-center justify-between gap-3">
    <div class="min-w-0">
      <h2 id={titleId} class="text-lg font-semibold text-strong">External agents</h2>
      <p class="text-sm text-muted">Agents outside Cognis that you and your agents can work with.</p>
    </div>
    {#if mayChange}
      <Button variant="secondary" size="sm" onclick={() => { open = { agent: null }; }}>
        <Plus class="mr-1.5 h-4 w-4" aria-hidden="true" />Add external agent
      </Button>
    {/if}
  </div>
  {#if error}
    <p role="alert" class="flex flex-wrap items-center gap-3 text-sm text-danger">
      External agents could not be loaded. {error}
      <Button variant="secondary" size="sm" onclick={() => void load()}>Retry</Button>
    </p>
  {:else if agents?.length}
    <Card class="overflow-hidden">
      <ul class="divide-y divide-separator" aria-label="External agents">
        {#each agents as agent (agent.external_agent_id)}
          <li class="flex flex-wrap items-center gap-x-3 gap-y-2 p-4" data-external-agent={agent.external_agent_id}>
            <div class="min-w-0 flex-1 basis-48 space-y-0.5">
              <p class="line-clamp-2 text-sm font-semibold text-strong [overflow-wrap:anywhere]"><bdi>{agent.name}</bdi></p>
              <p class="flex min-w-0 items-start gap-1 text-xs font-medium text-secondary">
                <Globe size={12} class="mt-0.5 shrink-0" aria-hidden="true" />
                <span class="min-w-0 [overflow-wrap:anywhere]">{agent.card.host}</span>
              </p>
              {#if agent.status !== 'ready'}
                <p class="flex flex-wrap items-center gap-2 pt-1 text-xs text-secondary">
                  <Badge class="border-warning-border bg-warning-subtle text-warning">{agent.status === 'review' ? 'Needs review' : 'Unavailable'}</Badge>
                  <span class="min-w-0 flex-1 basis-40">{agent.status === 'review' ? agent.problem : 'Ask your administrator to allow this host.'}</span>
                </p>
              {/if}
            </div>
            {#if mayChange}
              <div class="flex shrink-0 gap-2">
                {#if agent.status === 'ready'}
                  <Button variant="secondary" size="sm" aria-label={`Start a chat with ${agent.name}`}
                    onclick={() => openQuickChat({ agentId: agent.agent_id, projectId: null })}>Start a chat</Button>
                {/if}
                <Button variant={agent.status === 'review' ? 'secondary' : 'ghost'} size="sm" aria-label={`${agent.status === 'review' ? 'Review' : 'Details of'} ${agent.name}`}
                  onclick={() => { open = { agent }; }}>{agent.status === 'review' ? 'Review' : 'Details'}</Button>
              </div>
            {/if}
          </li>
        {/each}
      </ul>
    </Card>
  {:else if agents}
    <p class="rounded-xl border border-dashed border-separator px-4 py-6 text-center text-sm text-muted">
      No external agents. Add one by the address of its Agent Card.
    </p>
  {/if}
</section>

{#if open}
  <ExternalAgentSheet agent={open.agent} onClose={() => { open = null; }} onChanged={() => void load()} />
{/if}
