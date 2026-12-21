<script lang="ts">
  import type { Component, Snippet } from 'svelte';
  import { Icon, type IconNode } from 'lucide-svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import ProjectAvatar from './ProjectAvatar.svelte';

  /** One pickable icon: a component, or a Lucide node rendered through lucide's `Icon`. */
  type PickerIcon = { id: string; label: string; component?: Component<{ class?: string; strokeWidth?: number }>; node?: IconNode };
  type PickerCatalog = { filter: (query: string) => PickerIcon[] };

  const projectCatalog = (): Promise<PickerCatalog> => import('$lib/projects/icon-catalog')
    .then(({ filterProjectIcons }) => ({ filter: filterProjectIcons as (query: string) => PickerIcon[] }));

  type Props = {
    value?: string; color?: string; disabled?: boolean;
    /** A narrower set (for example the conversation icon allowlist) with its own wording. */
    source?: () => Promise<PickerCatalog>;
    legend?: string; hint?: string; defaultLabel?: string; searchLabel?: string; sourceLabel?: string;
    /** Replaces the project avatar preview of the selected icon. */
    preview?: Snippet;
    /** Called on every explicit choice, including re-choosing the current value. */
    onPick?: (id: string) => void;
  };
  let {
    value = $bindable(''), color, disabled = false,
    source = projectCatalog,
    legend = 'Project icon',
    hint = 'Used without an avatar and for monochrome display. Save project settings to apply.',
    defaultLabel = 'Use default',
    searchLabel = 'Search project icons',
    sourceLabel = 'Lucide + Cognis',
    preview,
    onPick,
  }: Props = $props();

  function pick(id: string): void {
    value = id;
    onPick?.(id);
  }
  // svelte-ignore state_referenced_locally
  let catalog = $state(source());
  let query = $state('');
  let limit = $state(60);
  $effect(() => { query; limit = 60; });
</script>

<fieldset {disabled} class="mt-4 min-w-0">
  <legend class="mb-2 text-sm font-medium text-secondary">{legend}</legend>
  {#if hint}<p class="mb-3 text-xs text-quiet">{hint}</p>{/if}
  <div class="mb-3 flex items-center gap-3">
    {#if preview}{@render preview()}{:else}
      <ProjectAvatar name="Selected project icon" icon={value || 'briefcase'} {color} class="h-10 w-10" />
    {/if}
    <Button variant="secondary" aria-pressed={!value} onclick={() => pick('')}>{defaultLabel}</Button>
  </div>
  <Input type="search" aria-label={searchLabel} placeholder="Search icons, e.g. coffee, tree, music" bind:value={query} {disabled} />
  {#await catalog}
    <p class="mt-3 text-sm text-muted" role="status">Loading icons…</p>
  {:then catalog}
    {@const matches = catalog.filter(query)}
    <p class="my-3 text-xs text-muted" role="status">{matches.length} {matches.length === 1 ? 'icon' : 'icons'} · {sourceLabel}</p>
    <div class="grid grid-cols-3 gap-2 sm:grid-cols-6 lg:grid-cols-8">
      {#each matches.slice(0, limit) as option (option.id)}
        <Button variant="secondary"
          class={`h-full min-w-0 flex-col gap-2 px-2 py-3 ${value === option.id ? 'ring-2 ring-accent' : ''}`}
          aria-label={`Use ${option.label} icon`} aria-pressed={value === option.id}
          onclick={() => pick(option.id)}>
          {#if option.node}
            <Icon iconNode={option.node} class="h-6 w-6 shrink-0" strokeWidth={1.8} />
          {:else if option.component}
            <option.component class="h-6 w-6 shrink-0" strokeWidth={1.8} />
          {/if}
          <span class="w-full break-words text-center text-xs">{option.label}</span>
        </Button>
      {/each}
    </div>
    {#if matches.length === 0}
      <p class="mt-3 text-sm text-muted">No icons match “{query}”. Try another name.</p>
    {:else if matches.length > limit}
      <Button variant="secondary" class="mt-3" onclick={() => { limit += 60; }}>Show more icons</Button>
    {/if}
  {:catch}
    <p class="mt-3 text-sm text-danger" role="alert">Could not load the icon library.</p>
    <Button variant="secondary" onclick={() => { catalog = source(); }}>Retry</Button>
  {/await}
</fieldset>
