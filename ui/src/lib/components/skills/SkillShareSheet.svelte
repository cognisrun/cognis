<script lang="ts">
  import { untrack } from 'svelte';

  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import SegmentedControl from '$lib/components/ui/SegmentedControl.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import { sharableProjects, shareFailure } from '$lib/skill-sharing';
  import { auth } from '$lib/stores/auth';
  import type { Project, SkillShare } from '$lib/types/api';

  type Choice = 'user' | 'project' | 'instance';

  /** Shares one of the person's own skills: with a person, with a project they manage, or with everyone (admins). */
  let { open, skillId, skillName, onClose, onShared }: {
    open: boolean;
    skillId: string;
    skillName: string;
    onClose: () => void;
    onShared: (share: SkillShare) => void;
  } = $props();

  const isAdmin = $derived($auth.user?.role === 'admin');
  const choices = $derived<{ value: Choice; label: string }[]>([
    { value: 'user', label: 'People' },
    { value: 'project', label: 'Project' },
    ...(isAdmin ? [{ value: 'instance' as const, label: 'Everyone' }] : []),
  ]);

  let choice = $state<Choice>('user');
  let person = $state('');
  let projectId = $state('');
  let projects = $state<Project[] | null>(null);
  let projectsFailed = $state(false);
  let busy = $state(false);
  let error = $state('');
  let generation = 0;

  // Every opening starts clean: the last attempt's input and error do not carry over.
  $effect(() => {
    if (!open) return;
    const mine = ++generation;
    untrack(() => {
      choice = 'user'; person = ''; projectId = ''; error = ''; busy = false; projects = null; projectsFailed = false;
      api.projects.list({ status: 'active' })
        .then((all) => { if (mine === generation) projects = sharableProjects(all); })
        .catch(() => { if (mine === generation) projectsFailed = true; });
    });
    return () => { generation += 1; };
  });

  const ready = $derived(choice === 'user' ? person.trim().length > 0 : choice === 'project' ? projectId !== '' : true);

  async function share(): Promise<void> {
    if (busy || !ready) return;
    const mine = generation;
    const audience = choice === 'user' ? { audience_type: 'user' as const, audience_id: person.trim() }
      : choice === 'project' ? { audience_type: 'project' as const, audience_id: projectId }
        : { audience_type: 'instance' as const };
    busy = true; error = '';
    // Enter in a field disables it: focus goes to the one control that stays enabled, so the sheet's focus trap holds.
    document.getElementById('skill-share-submit')?.focus();
    try {
      const created = await api.skills.addShare(skillId, audience);
      // The share exists now, whatever happened to the sheet meanwhile: the list must show it.
      onShared(created);
      if (mine === generation) onClose();
    } catch (caught) {
      if (mine === generation) error = shareFailure(caught, choice);
    } finally {
      if (mine === generation) busy = false;
    }
  }
</script>

<Sheet {open} {onClose} side="center" label={`Share ${skillName}`} dismissible={!busy}>
  {#snippet header()}<h2 class="m-0 text-base font-semibold text-foreground">Share “{skillName}”</h2>{/snippet}
  <form id="skill-share-form" class="space-y-4 text-sm" onsubmit={(event) => { event.preventDefault(); void share(); }}>
    <p class="m-0 text-secondary">People you share with can use this skill with their agents. They cannot change it.</p>
    <SegmentedControl label="Share with" options={choices} value={choice} disabled={busy} onchange={(next) => { choice = next; error = ''; }} />

    {#if choice === 'user'}
      <label class="block space-y-1 text-secondary">Email or username
        <input type="text" autocomplete="off" autocapitalize="none" spellcheck="false" bind:value={person} disabled={busy} placeholder="name@example.org"
          class="min-h-11 w-full rounded-lg border border-control-border bg-surface px-3 text-foreground" />
      </label>
    {:else if choice === 'project'}
      {#if projects === null && !projectsFailed}
        <p class="m-0 text-muted" role="status">Loading your projects…</p>
      {:else if projectsFailed}
        <p class="m-0 text-danger" role="alert">Could not load your projects. Close this and try again.</p>
      {:else if projects?.length === 0}
        <p class="m-0 text-muted">You are not a manager or owner of any project yet. Only a project’s manager or owner can share a skill with it.</p>
      {:else}
        <label class="block space-y-1 text-secondary">Project
          <select bind:value={projectId} disabled={busy} class="min-h-11 w-full rounded-lg border border-control-border bg-surface px-3 text-foreground">
            <option value="">Choose a project</option>
            {#each projects ?? [] as project (project.project_id)}<option value={project.project_id}>{project.name}</option>{/each}
          </select>
        </label>
        <p class="m-0 text-muted">Everyone working in the project can use the skill there.</p>
      {/if}
    {:else}
      <p class="m-0 text-foreground">Everyone in this Cognis can find and use this skill.</p>
    {/if}

    {#if error}<p class="m-0 text-danger" role="alert">{error}</p>{/if}
  </form>
  {#snippet footer()}
    <Button variant="secondary" onclick={onClose} disabled={busy}>Cancel</Button>
    <!-- Stays focusable while sharing, so the focus trap always has a control; a second press does nothing. -->
    <Button id="skill-share-submit" type="submit" form="skill-share-form" disabled={!busy && !ready} aria-busy={busy}>{busy ? 'Sharing…' : choice === 'instance' ? 'Share with everyone' : 'Share'}</Button>
  {/snippet}
</Sheet>
