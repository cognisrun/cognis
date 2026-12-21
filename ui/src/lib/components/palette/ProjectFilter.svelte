<script lang="ts">
  import { tick } from 'svelte';
  import Check from 'lucide-svelte/icons/check';
  import ChevronDown from 'lucide-svelte/icons/chevron-down';
  import ProjectAvatar from '$lib/components/projects/ProjectAvatar.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import type { Project } from '$lib/types/api';

  let { projects, selected, onchange }: {
    projects: Project[];
    /** The project results are narrowed to; empty for all projects. */
    selected: string;
    onchange: (projectId: string) => void;
  } = $props();
  let open = $state(false);
  let root: HTMLDivElement;
  const current = $derived(projects.find((project) => project.project_id === selected) ?? null);
  const label = $derived(current ? current.name : selected ? 'Project' : 'All projects');

  function close(restore = false) {
    open = false;
    if (restore) root.querySelector<HTMLButtonElement>('.project-trigger')?.focus();
  }
  function choose(projectId: string) {
    onchange(projectId);
    close(true);
  }
  async function onKey(event: KeyboardEvent) {
    if (event.key === 'Escape' && open) {
      event.preventDefault(); event.stopPropagation(); close(true); return;
    }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const wasOpen = open;
    open = true;
    await tick();
    const buttons = [...root.querySelectorAll<HTMLButtonElement>('[role^="menuitem"]')];
    const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
      : !wasOpen || index < 0 ? (event.key === 'ArrowUp' ? buttons.length - 1 : 0)
      : (index + (event.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length;
    buttons[next]?.focus();
  }
  function outside(event: PointerEvent) {
    if (open && event.target instanceof Node && !root.contains(event.target)) close();
  }
  function focusOut(event: FocusEvent) {
    if (!root.contains(event.relatedTarget as Node | null)) close();
  }
</script>

<svelte:window onpointerdown={outside} />
<!-- svelte-ignore a11y_no_static_element_interactions -->
<div bind:this={root} class="project-filter" data-palette-filter data-open={open} onkeydown={onKey} onfocusout={focusOut}>
  <Button variant="ghost" size="sm" class="project-trigger" aria-label="Filter by project"
    aria-haspopup="menu" aria-expanded={open} aria-controls="palette-project-menu" data-testid="palette-project-filter"
    onclick={() => open = !open}>
    {#if current}<ProjectAvatar name={current.name} avatarUrl={current.avatar_url} icon={current.metadata?.icon}
      color={current.color ?? null} class="h-3.5 w-3.5" />{/if}
    <span class="project-label">{label}</span><ChevronDown size={12} />
  </Button>
  {#if open}
    <div class="project-menu" id="palette-project-menu" role="menu" aria-label="Projects">
      <Button variant="ghost" size="sm" role="menuitemradio" aria-checked={!selected} class="all-projects" onclick={() => choose('')}>
        <Check size={13} style={`opacity:${selected ? 0 : 1}`} />All projects
      </Button>
      {#each projects as project (project.project_id)}
        <Button variant="ghost" size="sm" role="menuitemradio" aria-checked={project.project_id === selected} onclick={() => choose(project.project_id)}>
          <ProjectAvatar name={project.name} avatarUrl={project.avatar_url} icon={project.metadata?.icon}
            color={project.color ?? null} class="h-4 w-4" />
          <span class="name">{project.name}</span>
          <Check size={13} style={`opacity:${project.project_id === selected ? 1 : 0}`} />
        </Button>
      {/each}
    </div>
  {/if}
</div>

<style>
  .project-filter{position:relative;text-transform:none;letter-spacing:normal;font-weight:400;flex-shrink:0;}
  .project-filter :global(.project-trigger){display:flex;align-items:center;gap:6px;max-width:170px;min-height:0;padding:6px 0 6px 8px;font-size:11px;color:var(--muted);border-radius:6px;background:none;}
  .project-filter :global(.project-trigger:hover),.project-filter :global(.project-trigger:focus-visible){color:var(--foreground);background:none;}
  .project-label{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
  .project-menu{position:absolute;right:0;top:100%;z-index:4;width:220px;max-height:min(340px,48dvh);overflow:auto;padding:5px;border:1px solid color-mix(in srgb,var(--foreground) 18%,transparent);border-radius:12px;background:var(--elevated);box-shadow:0 12px 32px #0004;}
  .project-menu :global(button){display:flex;align-items:center;justify-content:flex-start;gap:9px;width:100%;min-height:0;padding:8px 10px;border-radius:7px;font-size:12px;font-weight:400;text-align:left;color:var(--muted);}
  .project-menu .name{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
  .project-menu :global(button:hover),.project-menu :global(button:focus-visible){background:color-mix(in srgb,var(--foreground) 6%,transparent);color:var(--foreground);outline:none;}
  .project-menu :global(button[aria-checked="true"]){color:var(--foreground);}
  .project-menu :global(.all-projects){border-bottom:1px solid var(--separator);margin-bottom:4px;border-radius:7px 7px 0 0;}
  @media(hover:none){.project-filter :global(.project-trigger){min-height:36px;}.project-menu :global(button){min-height:40px;}}
</style>
