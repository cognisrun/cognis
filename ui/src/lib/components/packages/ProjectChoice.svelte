<script lang="ts" module>
  export type ProjectState = {
    projectId: string | null;
    /** The person's agents that work in the project; known once `status` is ready. */
    agents: ReadonlySet<string> | null;
    status: 'ready' | 'loading' | 'failed';
  };
</script>

<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import { canSetUpInProject } from '$lib/packages';
  import type { Project } from '$lib/types/api';

  /**
   * Where an app lives: just for the person, or in a project they can work in. Fixed when the setup started
   * from a project, or when the app exists already. It reports every change at once, while the project's agents
   * are still being read, so the form never holds a project that differs from the one shown.
   */
  let { value = null, locked = false, disabled = false, onchange }: {
    value?: string | null;
    locked?: boolean;
    /** The setup is being planned: the project cannot change under the request in flight. */
    disabled?: boolean;
    onchange: (state: ProjectState) => void;
  } = $props();

  let projects = $state<Project[] | null>(null);
  let selected = $state<string>(untrack(() => value ?? ''));
  let name = $state('');
  let notice = $state('');
  let failed = $state(false);
  let generation = 0;

  /** Reads the project for its name and for the person's agents that are assigned to it. */
  async function open(projectId: string): Promise<void> {
    const mine = ++generation;
    notice = ''; failed = false;
    onchange({ projectId, agents: null, status: 'loading' });
    try {
      const project = await api.projects.detail(projectId);
      if (mine !== generation) return;
      name = project.name;
      onchange({
        projectId, status: 'ready',
        agents: new Set((project.agents ?? []).filter((agent) => agent.is_owned_by_caller).map((agent) => agent.agent_id)),
      });
    } catch {
      if (mine !== generation) return;
      failed = true;
      notice = locked ? 'This project is no longer available to you.' : 'The agents of this project could not be checked.';
      onchange({ projectId, agents: null, status: 'failed' });
    }
  }

  function choose(projectId: string): void {
    selected = projectId;
    if (projectId) void open(projectId);
    else { generation += 1; notice = ''; failed = false; onchange({ projectId: null, agents: null, status: 'ready' }); }
  }

  onMount(() => {
    let alive = true;
    if (value) void open(value);
    if (!locked) {
      api.projects.list({ status: 'active' })
        .then((all) => { if (alive) projects = all.filter(canSetUpInProject); })
        .catch(() => { if (alive) notice = 'Your projects could not be loaded, so the app will be set up just for you.'; });
    }
    return () => { alive = false; generation += 1; };
  });
</script>

{#if locked && value}
  <div class="min-w-0 space-y-1" data-testid="project-choice">
    <p class="text-sm font-medium text-foreground">Project</p>
    <p class="text-sm text-secondary [overflow-wrap:anywhere]">{name || (notice ? '' : 'Loading…')}</p>
    <p class="text-xs text-muted">People in the project can see this app. Only you can change it.</p>
    {#if notice}<p class="text-xs text-danger" role="alert">{notice}</p>{/if}
    {#if failed}<Button variant="secondary" size="sm" {disabled} onclick={() => void open(value)}>Try again</Button>{/if}
  </div>
{:else if locked}
  <!-- A personal app has no project to show. -->
{:else if projects?.length || selected}
  <div class="min-w-0 space-y-1" data-testid="project-choice">
    <label for="app-project" class="text-sm font-medium text-foreground">Project</label>
    <select id="app-project" value={selected} {disabled} onchange={(event) => choose(event.currentTarget.value)}
      class="w-full rounded-xl border border-control-border bg-canvas/80 px-3 py-2 text-sm text-foreground">
      <option value="">Just for me</option>
      {#each projects ?? [] as project (project.project_id)}<option value={project.project_id}>{project.name}</option>{/each}
    </select>
    <p class="text-xs text-muted">In a project, the people in it can see this app. Only you can change it.</p>
    {#if notice && selected}<p class="text-xs text-danger" role="alert">{notice}</p>{/if}
    {#if failed}<Button variant="secondary" size="sm" {disabled} onclick={() => void open(selected)}>Try again</Button>{/if}
  </div>
{:else if notice}
  <p class="text-xs text-warning" role="status">{notice}</p>
{/if}
