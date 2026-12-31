<script lang="ts">
  import { untrack } from 'svelte';
  import { api } from '$lib/api/client';
  import Badge from '$lib/components/ui/Badge.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Panel from '$lib/components/ui/Panel.svelte';
  import SegmentedControl from '$lib/components/ui/SegmentedControl.svelte';
  import { canSetUpInProject } from '$lib/packages';
  import { lifecycleFailure, visibilityLabels } from '$lib/store-lifecycle';
  import { usernameHandle } from '$lib/user-identity';
  import type { Project, StoreProduct, StoreVisibility } from '$lib/types/api';

  /** For the person who published the app: who can see it. */
  let { product, onChanged }: {
    product: StoreProduct;
    /** The change was saved, or what was shown is out of date: the page reads the product again and says `notice`. */
    onChanged: (notice: string) => void;
  } = $props();

  const current = $derived(product.publisher_visibility);
  const options = (Object.keys(visibilityLabels) as StoreVisibility[]).map((value) => ({ value, label: visibilityLabels[value] }));

  let choice = $state<StoreVisibility>(untrack(() => product.publisher_visibility?.visibility ?? 'private'));
  let chosenProjects = $state<string[]>(untrack(() => (product.publisher_visibility?.visibility === 'projects' ? [...product.publisher_visibility.targets] : [])));
  let people = $state<string[]>(untrack(() => (product.publisher_visibility?.visibility === 'people' ? [...product.publisher_visibility.targets] : [])));
  let typed = $state('');
  let projects = $state<Project[] | null>(null);
  let busy = $state(false);
  let error = $state('');
  let generation = 0;

  // A saved change replaces the product: the form starts again from what is saved.
  let saved = untrack(() => JSON.stringify(product.publisher_visibility));
  $effect(() => {
    const now = JSON.stringify(current);
    if (now === saved) return;
    saved = now;
    untrack(() => {
      choice = current?.visibility ?? 'private';
      chosenProjects = current?.visibility === 'projects' ? [...current.targets] : [];
      people = current?.visibility === 'people' ? [...current.targets] : [];
      typed = '';
    });
  });

  $effect(() => {
    const mine = ++generation;
    api.projects.list({ status: 'active' })
      .then((all) => { if (mine === generation) projects = all.filter(canSetUpInProject); })
      .catch(() => { if (mine === generation) projects = []; });
    return () => { generation += 1; };
  });

  // A saved project the person can no longer choose (left it, or it is archived) stays until they untick it.
  const unlisted = $derived(projects ? chosenProjects.filter((id) => !projects!.some((project) => project.project_id === id)) : []);
  const ready = $derived(choice === 'projects' ? chosenProjects.length > 0 : choice === 'people' ? people.length > 0 : true);
  const addable = $derived(/^(@?[^\s@]+|[^\s@]+@[^\s@]+\.[^\s@]+)$/.test(typed.trim()));

  function addPerson(): void {
    const next = typed.trim();
    if (!addable || people.includes(next)) { typed = ''; return; }
    people = [...people, next];
    typed = '';
  }

  function toggleProject(projectId: string, on: boolean): void {
    chosenProjects = on ? [...chosenProjects, projectId] : chosenProjects.filter((id) => id !== projectId);
  }

  async function save(): Promise<void> {
    if (busy || !ready) return;
    busy = true; error = '';
    try {
      await api.store.setVisibility(product.package_id, {
        visibility: choice,
        targets: choice === 'projects' ? chosenProjects : choice === 'people' ? people : [],
      });
      onChanged(`Who can see this app is now: ${visibilityLabels[choice]}.`);
    } catch (caught) {
      const failure = lifecycleFailure(caught, 'visibility');
      error = failure.message;
      if (failure.refetch) onChanged('');
    } finally {
      busy = false;
    }
  }
</script>

<Panel title="Who can see this app">
  <form class="space-y-4 text-sm" onsubmit={(event) => { event.preventDefault(); void save(); }} data-testid="publisher-controls" aria-label="Who can see this app">
    <SegmentedControl label="Who can see this app" options={options} value={choice} disabled={busy} onchange={(next) => { choice = next; error = ''; }} />

    {#if choice === 'private'}
      <p class="m-0 text-muted">Only you can see it. People who already have it keep it.</p>
    {:else if choice === 'everyone'}
      <p class="m-0 text-muted">Everyone in this Cognis can find it. People who already have it keep it.</p>
    {:else if choice === 'projects'}
      {#if projects === null}
        <p class="m-0 text-muted" role="status">Loading your projects…</p>
      {:else if projects.length === 0 && unlisted.length === 0}
        <p class="m-0 text-muted">No projects to choose from yet.</p>
      {:else}
        <fieldset class="m-0 min-w-0 space-y-2 border-0 p-0">
          <legend class="mb-1 text-secondary">Projects that can see it</legend>
          {#each projects as project (project.project_id)}
            <label class="flex min-h-10 items-center gap-2 text-foreground">
              <input type="checkbox" checked={chosenProjects.includes(project.project_id)} disabled={busy}
                onchange={(event) => toggleProject(project.project_id, event.currentTarget.checked)} />
              <span class="min-w-0 [overflow-wrap:anywhere]">{project.name}</span>
            </label>
          {/each}
          {#each unlisted as projectId (projectId)}
            <label class="flex min-h-10 items-center gap-2 text-foreground">
              <input type="checkbox" checked disabled={busy} onchange={() => toggleProject(projectId, false)} />
              <span class="min-w-0">A project you can no longer choose</span>
            </label>
          {/each}
        </fieldset>
      {/if}
    {:else}
      <div class="space-y-2">
        <label class="block space-y-1 text-secondary">Email or username
          <span class="flex gap-2">
            <input type="text" autocomplete="off" autocapitalize="none" spellcheck="false" bind:value={typed} disabled={busy} placeholder="name@example.org"
              onkeydown={(event) => { if (event.key === 'Enter') { event.preventDefault(); addPerson(); } }}
              class="min-h-11 min-w-0 flex-1 rounded-lg border border-control-border bg-surface px-3 text-foreground" />
            <Button type="button" variant="secondary" onclick={addPerson} disabled={busy || !addable}>Add</Button>
          </span>
        </label>
        {#if people.length}
          <ul class="m-0 flex list-none flex-wrap gap-2 p-0" aria-label="People that can see it">
            {#each people as person (person)}
              {@const username = current?.target_usernames?.[person]}
              <li class="inline-flex min-w-0 items-center gap-1">
                <Badge class="[overflow-wrap:anywhere]">{person}{username ? ` (${usernameHandle(username)})` : ''}</Badge>
                <Button type="button" variant="ghost" size="sm" aria-label={`Remove ${person}`} disabled={busy}
                  onclick={() => { people = people.filter((item) => item !== person); }}>Remove</Button>
              </li>
            {/each}
          </ul>
        {/if}
      </div>
    {/if}

    {#if error}<p class="m-0 text-danger" role="alert">{error}</p>{/if}
    <Button type="submit" disabled={!ready} aria-busy={busy}>{busy ? 'Saving…' : 'Save'}</Button>
  </form>
</Panel>
