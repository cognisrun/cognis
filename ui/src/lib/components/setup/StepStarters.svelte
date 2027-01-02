<script lang="ts">
  /** What to start with. The assistant installs and connects it with the person in the first chat. */
  import { onMount } from 'svelte';
  import Sun from 'lucide-svelte/icons/sun';
  import NotebookPen from 'lucide-svelte/icons/notebook-pen';
  import Code from 'lucide-svelte/icons/code';
  import Search from 'lucide-svelte/icons/search';

  import { api, asApiError } from '$lib/api/client';
  import type { SetupView, StarterOption } from '$lib/types/api';
  import ChoiceList, { type Choice } from './ChoiceList.svelte';
  import CheckRow from './CheckRow.svelte';
  import Group from './Group.svelte';
  import StepFooter from './StepFooter.svelte';

  let { view, onStarted, onBack }: {
    view: SetupView;
    onStarted: (conversationId: string) => Promise<void>;
    onBack: () => void;
  } = $props();

  const ICONS = { 'daily-brief': Sun, journal: NotebookPen, coding: Code, research: Search } as const;
  let selected = $state<string[]>([]);
  let installed = $state<string[]>([]);
  let busy = $state(false);
  let error = $state('');

  const names = (items: StarterOption['apps']) => items.map((item) => item.name).join(', ');
  const choices = $derived<Choice[]>(view.starters.map((starter) => ({
    id: starter.starter_id,
    title: starter.title,
    detail: [
      starter.summary,
      starter.integrations.length ? `Optional: ${names(starter.integrations)}.` : '',
    ].filter(Boolean).join(' '),
    icon: ICONS[starter.starter_id as keyof typeof ICONS],
  })));
  const apps = $derived([...new Map(view.starters.filter((starter) => selected.includes(starter.starter_id))
    .flatMap((starter) => starter.apps).map((app) => [app.package_id, app])).values()]);

  async function start(): Promise<void> {
    busy = true; error = '';
    try {
      await api.setup.update({ action: 'step', step: 'chat', starters: selected });
      await onStarted((await api.setup.startChat()).conversation_id);
    } catch (caught) { error = asApiError(caught).message; }
    finally { busy = false; }
  }

  onMount(() => {
    selected = view.state.starters ?? view.starters.filter((starter) => starter.default).map((starter) => starter.starter_id);
    void api.packages.list()
      .then((packages) => { installed = packages.filter((item) => item.configuration_count > 0).map((item) => item.id); })
      .catch((caught) => { error = asApiError(caught).message; });
  });
</script>

<p class="text-xs text-muted">Step 4 of 5</p>
<h1 class="mt-1 text-2xl font-semibold text-strong" tabindex="-1">What do you want to start with?</h1>
<p class="mt-2 text-sm text-secondary">Your assistant installs the apps and connects what they need with you in the first chat. Every connection is optional.</p>

<div class="mt-6 space-y-6">
  <ChoiceList label="Starters" {choices} {selected} multiple disabled={busy} onchange={(next) => { selected = next; }} />
  {#if apps.length}
    <Group heading="Apps">
      {#each apps as app (app.package_id)}
        <CheckRow title={app.name} tone={installed.includes(app.package_id) ? 'success' : 'neutral'}
          status={installed.includes(app.package_id) ? 'Installed' : 'Installed in the first chat'} />
      {/each}
    </Group>
  {/if}
  {#if error}<p role="alert" class="text-sm text-danger">{error}</p>{/if}
</div>

<StepFooter label={busy ? 'Opening the chat…' : 'Start chat'} disabled={busy} onprimary={() => void start()} secondary="Back" onsecondary={onBack} />
