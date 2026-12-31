<script lang="ts">
  import { untrack } from 'svelte';
  import RefreshCw from 'lucide-svelte/icons/refresh-cw';

  import { api, asApiError } from '$lib/api/client';
  import ExternalCardDetails from '$lib/components/federation/ExternalCardDetails.svelte';
  import ExternalWayInField from '$lib/components/federation/ExternalWayInField.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import { confirmAction } from '$lib/stores/confirm';
  import type { ExternalAgent, ExternalAgentCard } from '$lib/types/api';

  /**
   * Adds an external agent, or shows one that was added. What the person confirms is exactly what the sheet
   * shows: the server refuses when the agent asks for something else by then.
   */
  let { agent = null, onClose, onChanged }: {
    agent?: ExternalAgent | null;
    onClose: () => void;
    /** Null when the agent was removed. */
    onChanged: (agent: ExternalAgent | null) => void;
  } = $props();

  const uid = $props.id();
  const added = untrack(() => agent);
  let current = $state.raw(added);
  let card = $state.raw<ExternalAgentCard | null>(added?.card ?? null);
  let url = $state('');
  let name = $state(added?.own_name ?? '');
  let choice = $state(startingChoice(added));
  let busy = $state('');
  let error = $state('');

  /** What was confirmed before, where the card still offers it. */
  function startingChoice(from: ExternalAgent | null) {
    const same = from?.card.ways_in.findIndex((way) => JSON.stringify(way) === JSON.stringify(from.way_in)) ?? 0;
    return { way_in: Math.max(same, 0), credential: from?.credential ?? '', client_id: from?.client_id ?? '' };
  }

  const way = $derived(card?.ways_in[choice.way_in] ?? card?.ways_in[0]);
  const complete = $derived(way?.kind === 'none' || Boolean(choice.credential));
  const changed = $derived(Boolean(current) && (
    current?.review === 'way_in' || current?.review === 'credential'
    || JSON.stringify(choice) !== JSON.stringify(startingChoice(current))));

  async function run(what: string, action: () => Promise<void>): Promise<void> {
    if (busy) return;
    busy = what;
    error = '';
    try {
      await action();
    } catch (caught) {
      const refused = asApiError(caught);
      error = refused.message;
      if (refused.code === 'card_changed') await showCurrentCard();
    } finally {
      busy = '';
    }
  }

  /** Show what the agent asks for now, and let the person decide again. */
  async function showCurrentCard(): Promise<void> {
    try {
      if (current) take(await api.externalAgents.refresh(current.external_agent_id));
      else card = await api.externalAgents.preview(url);
      choice = { ...choice, way_in: 0 };
    } catch (caught) {
      error = asApiError(caught).message;
    }
  }

  const lookUp = () => run('look', async () => {
    card = await api.externalAgents.preview(url);
    choice = { way_in: 0, credential: '', client_id: '' };
  });

  function take(next: ExternalAgent): void {
    current = next;
    card = next.card;
    choice = startingChoice(next);
    onChanged(next);
  }

  const save = () => run('save', async () => {
    if (!card) return;
    if (!current) {
      onChanged(await api.externalAgents.add({ url: card.card_url, name, terms: card.terms, ...choice }));
      onClose();
      return;
    }
    let next = current;
    if (name.trim() !== (current.own_name ?? '')) next = await api.externalAgents.rename(current.external_agent_id, name);
    if (changed) next = await api.externalAgents.confirm(current.external_agent_id, { terms: card.terms, ...choice });
    take(next);
    onClose();
  });

  const refresh = () => run('refresh', async () => {
    if (current) take(await api.externalAgents.refresh(current.external_agent_id));
  });

  async function remove(): Promise<void> {
    if (!current) return;
    const sure = await confirmAction({
      title: `Remove ${current.name}?`,
      message: 'Work that it does for you now ends. Your conversations with it stay readable.',
      confirmLabel: 'Remove'
    });
    if (sure) await run('remove', async () => {
      if (current) await api.externalAgents.remove(current.external_agent_id);
      onChanged(null);
      onClose();
    });
  }
</script>

<Sheet open {onClose} side="center" label={current ? current.name : 'Add an external agent'} dismissible={!busy} bodyClass="space-y-5">
  {#snippet header()}
    <h2 class="text-lg font-semibold text-strong [overflow-wrap:anywhere]">
      {#if current}<bdi>{current.name}</bdi>{:else}Add an external agent{/if}
    </h2>
  {/snippet}

  {#if !card}
    <form id={`${uid}-form`} class="space-y-2" onsubmit={(event) => { event.preventDefault(); void lookUp(); }}>
      <label class="block space-y-1 text-sm text-foreground" for={`${uid}-url`}>
        <span>Address of its Agent Card</span>
        <!-- Not of the type "url": a host alone is enough, and the browser would refuse it. -->
        <Input id={`${uid}-url`} bind:value={url} inputmode="url" autocomplete="off" autocapitalize="none" spellcheck="false"
          placeholder="https://agent.example.com" />
      </label>
      <p class="text-xs text-muted">Whoever runs the agent can tell you the address. It has to speak A2A 1.0.</p>
    </form>
  {:else}
    {#if current?.problem}
      <p role="status" class="rounded-xl border border-warning-border bg-warning-subtle px-4 py-3 text-sm text-warning" data-testid="external-agent-problem">{current.problem}</p>
    {/if}
    <ExternalCardDetails {card} />
    <ExternalWayInField {card} bind:choice />
    <label class="block space-y-1 text-sm text-foreground" for={`${uid}-name`}>
      <span>Your name for it</span>
      <Input id={`${uid}-name`} bind:value={name} autocomplete="off" maxlength={200} placeholder={card.name} />
    </label>
    {#if !current}
      <p class="text-xs text-muted">Everything that you or your agents send to it leaves this Cognis and goes to {card.host}.</p>
    {/if}
  {/if}
  {#if error}<p role="alert" class="text-sm text-danger [overflow-wrap:anywhere]">{error}</p>{/if}

  {#snippet footer()}
    <div class="flex flex-wrap items-center justify-end gap-2">
      {#if current}
        <Button variant="danger" size="sm" class="mr-auto" disabled={Boolean(busy)} onclick={() => void remove()}>Remove</Button>
        <Button variant="secondary" size="sm" disabled={Boolean(busy)} onclick={() => void refresh()}>
          <RefreshCw class="mr-1.5 h-4 w-4 {busy === 'refresh' ? 'animate-spin' : ''}" aria-hidden="true" />Refresh
        </Button>
        <Button size="sm" disabled={Boolean(busy) || !complete || (current.review === 'card')} onclick={() => void save()}>{busy === 'save' ? 'Saving…' : 'Save'}</Button>
      {:else if card}
        <Button variant="secondary" size="sm" disabled={Boolean(busy)} onclick={() => { card = null; error = ''; }}>Back</Button>
        <Button size="sm" disabled={Boolean(busy) || !complete} onclick={() => void save()}>{busy === 'save' ? 'Adding…' : 'Add agent'}</Button>
      {:else}
        <Button variant="secondary" size="sm" disabled={Boolean(busy)} onclick={onClose}>Cancel</Button>
        <Button size="sm" type="submit" form={`${uid}-form`} disabled={Boolean(busy) || !url.trim()}>{busy === 'look' ? 'Looking…' : 'Continue'}</Button>
      {/if}
    </div>
  {/snippet}
</Sheet>
