<script lang="ts">
  import { onMount } from 'svelte';

  import Button from '$lib/components/ui/Button.svelte';
  import type { ProjectSkillList } from '$lib/projects/project-skills.svelte';
  import { auth } from '$lib/stores/auth';
  import { formatRelativeTime } from '$lib/time';
  import type { ProjectSkill } from '$lib/types/api';

  /** The skills shared with a project. Managers and owners can take one back out. The page owns the list. */
  let { list, canManage }: { list: ProjectSkillList; canManage: boolean } = $props();

  const me = $derived($auth.user?.email ?? null);
  const editable = $derived(canManage && $auth.user?.role !== 'viewer');

  function provenance(skill: ProjectSkill): string {
    const when = formatRelativeTime(skill.granted_at);
    return `Owned by ${skill.owner_email === me ? 'you' : (skill.owner_email ?? 'Cognis')} · Shared by ${skill.granted_by === me ? 'you' : skill.granted_by}${when ? ` · ${when}` : ''}`;
  }

  // Each visit reads the list again, so shares made elsewhere show up.
  onMount(() => { void list.load(); });
</script>

<section class="min-w-0 space-y-4" aria-label="Project skills">
  <div>
    <h2 class="text-lg font-semibold text-strong">Skills</h2>
    <p class="text-sm text-muted">Skills shared with this project are available to agents working in it. Only the person who owns a skill can change it.</p>
  </div>

  {#if list.error}
    <p class="m-0 text-sm text-danger" role="alert">{list.error}</p>
    {#if list.items === null}<Button variant="secondary" size="sm" onclick={() => void list.load()}>Retry</Button>{/if}
  {/if}
  {#if list.items === null && !list.error}
    <p class="m-0 text-sm text-muted" role="status">Loading skills…</p>
  {:else if list.items && list.items.length === 0}
    <p class="m-0 text-sm text-muted">No skills are shared with this project yet. Share one from its page in Tools & Skills.</p>
  {:else if list.items}
    <ul class="grid min-w-0 gap-3 lg:grid-cols-2" aria-label="Skills shared with this project">
      {#each list.items as skill (skill.share_id)}
        <li class="flex min-w-0 flex-wrap items-start justify-between gap-3 rounded-xl border border-separator bg-canvas/50 p-4" data-testid="project-skill">
          <div class="min-w-0">
            <p class="m-0 font-medium text-strong [overflow-wrap:anywhere]">{skill.name}</p>
            {#if skill.description}<p class="m-0 mt-1 text-sm text-muted [overflow-wrap:anywhere]">{skill.description}</p>{/if}
            <p class="m-0 mt-2 text-xs text-quiet">{provenance(skill)}</p>
          </div>
          {#if editable}
            <Button size="sm" variant="ghost" aria-label={`Remove ${skill.name} from this project`} disabled={list.removingId !== null} onclick={() => void list.remove(skill)}>
              {list.removingId === skill.share_id ? 'Removing…' : 'Remove from project'}
            </Button>
          {/if}
        </li>
      {/each}
    </ul>
  {/if}
</section>
