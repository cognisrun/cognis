<script lang="ts">
  import { untrack } from 'svelte';

  import { api, asApiError } from '$lib/api/client';
  import StoredValueField from '$lib/components/settings/StoredValueField.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import Select from '$lib/components/ui/Select.svelte';
  import type { StoredValueCatalog } from '$lib/stored-values';
  import type { ExternalAgentCard, ExternalWayIn } from '$lib/types/api';

  /** How this Cognis proves to an external agent who asks: one of the ways of its card, and a stored credential. */
  let { card, choice = $bindable() }: {
    card: ExternalAgentCard;
    choice: { way_in: number; credential: string; client_id: string };
  } = $props();

  const uid = $props.id();
  let catalog = $state.raw<StoredValueCatalog>({
    credentials: [], connections: [], secrets: [],
    update: (change) => { catalog = { ...catalog, ...change }; }
  });
  let loaded = false;
  let loadError = $state('');
  const way = $derived(card.ways_in[choice.way_in] ?? card.ways_in[0]);

  function describe(option: ExternalWayIn): string {
    if (option.kind === 'none') return 'No credential';
    if (option.kind === 'bearer') return 'Token';
    return option.kind === 'api_key' ? `API key (${option.header})` : 'OAuth client credentials';
  }

  async function load(): Promise<void> {
    loadError = '';
    try {
      const [credentials, connections] = await Promise.all([api.credentials.list(), api.credentialStores.list()]);
      catalog = { ...catalog, credentials, connections };
      loaded = true;
    } catch (caught) {
      loadError = asApiError(caught).message;
    }
  }

  $effect(() => {
    if (way.kind !== 'none' && !loaded) untrack(() => void load());
  });

  const tokenHost = $derived(way.token_url ? new URL(way.token_url).host : '');
</script>

<fieldset class="space-y-3" data-testid="external-way-in">
  <legend class="text-sm font-medium text-foreground">Sign-in</legend>
  {#if card.ways_in.length > 1}
    <Select label="How to sign in" class="w-full" value={String(choice.way_in)}
      options={card.ways_in.map((option, index) => ({ value: String(index), label: describe(option) }))}
      onchange={(value) => { choice = { ...choice, way_in: Number(value) }; }} />
  {:else}
    <p class="text-sm text-secondary">{way.kind === 'none' ? 'The agent asks for no credential.' : describe(way)}</p>
  {/if}
  {#if way.kind !== 'none'}
    <StoredValueField value={choice.credential} secrets="none" {catalog} suggestedName={card.host}
      label={way.kind === 'oauth2' ? 'client secret' : way.kind === 'api_key' ? 'API key' : 'token'}
      onchange={(credential) => { choice = { ...choice, credential }; }} />
    {#if way.kind === 'oauth2'}
      <label class="block space-y-1 text-sm text-foreground" for={`${uid}-client`}>
        <span>Client ID</span>
        <Input id={`${uid}-client`} value={choice.client_id} autocomplete="off" placeholder="The username of the chosen value"
          oninput={(event: Event) => { choice = { ...choice, client_id: (event.currentTarget as HTMLInputElement).value }; }} />
      </label>
    {/if}
    <p class="text-xs text-muted [overflow-wrap:anywhere]">
      {#if way.kind === 'oauth2'}
        Sent to {tokenHost} only, which gives out the tokens for {card.host}.
        {#if way.scopes.length}Asks for: <bdi>{way.scopes.join(', ')}</bdi>.{/if}
      {:else}
        Sent to {card.host} only.
      {/if}
    </p>
    {#if loadError}<p role="alert" class="text-sm text-danger">Your stored values could not be loaded. {loadError}</p>{/if}
  {/if}
</fieldset>
