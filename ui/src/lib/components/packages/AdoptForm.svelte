<script lang="ts">
  import { untrack } from 'svelte';
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import { adoptCandidates, planFailure } from '$lib/packages';
  import type { PackageAdoptCandidate, PackageAdoptInput, PackagePlan, PackagePlanRequest } from '$lib/types/api';
  import ArtifactPicker from './ArtifactPicker.svelte';
  import ProjectChoice, { type ProjectState } from './ProjectChoice.svelte';

  /** Adopt existing: pick the resources to take over; ambiguous schedules are chosen per slot. */
  let { packageId, inputs, initial = null, projectId = null, projectLocked = false, onPlan }: {
    packageId: string;
    inputs: Record<string, PackageAdoptInput>;
    /** A previous request, to prefill after a plan went stale. */
    initial?: PackagePlanRequest['adopt'] | null;
    /** The project the adopted app joins, or the one the form starts with. */
    projectId?: string | null;
    projectLocked?: boolean;
    onPlan: (plan: PackagePlan, request: PackagePlanRequest) => void;
  } = $props();

  let values = $state<Record<string, string>>(untrack(() => Object.fromEntries(
    Object.entries(initial ?? {}).filter((entry): entry is [string, string] => typeof entry[1] === 'string'))));
  let candidates = $state<Record<string, PackageAdoptCandidate[]> | null>(null);
  let selection = $state<Record<string, string>>({});
  let message = $state('');
  let busy = $state(false);
  let project = $state<string | null>(untrack(() => projectId));
  // Nothing is planned for a project that is still being read or could not be.
  let projectStatus = $state<ProjectState['status']>(untrack(() => (projectId ? 'loading' : 'ready')));
  const missing = $derived(Object.keys(inputs).filter((name) => !values[name]));
  const unresolved = $derived(candidates ? Object.keys(candidates).filter((slot) => !selection[slot]) : []);

  async function submit(event: Event): Promise<void> {
    event.preventDefault();
    if (busy || projectStatus !== 'ready' || missing.length || unresolved.length) return;
    busy = true; message = '';
    try {
      const request: PackagePlanRequest = {
        package_id: packageId,
        action: 'adopt',
        ...(project ? { project_id: project } : {}),
        adopt: { ...values, ...(candidates ? { select: selection } : {}) },
      };
      onPlan(await api.packages.createPlan(request), request);
    } catch (caught) {
      const found = adoptCandidates(caught);
      if (found) {
        candidates = found;
        selection = {};
        message = 'More than one schedule matches. Choose the one to manage for each slot; the others stay untouched.';
      } else {
        const failure = planFailure(caught);
        message = failure.standalone ? failure.message : `Planning failed: ${failure.message}`;
      }
    } finally {
      busy = false;
    }
  }

  const describe = (candidate: PackageAdoptCandidate) => [
    candidate.name ?? candidate.schedule_id, candidate.cron_expr, candidate.enabled === false ? 'disabled' : null,
  ].filter(Boolean).join(' · ');
</script>

<form class="min-w-0 space-y-4" onsubmit={submit} aria-label="Use existing" novalidate>
  <ProjectChoice value={projectId} locked={projectLocked} disabled={busy} onchange={(next) => { project = next.projectId; projectStatus = next.status; candidates = null; }} />
  {#each Object.entries(inputs) as [name, input] (name)}
    <div class="min-w-0 space-y-1">
      <label for={`adopt-${name}`} class="text-sm font-medium text-foreground">{input.title}</label>
      <ArtifactPicker id={`adopt-${name}`} value={values[name] ?? ''} mimeType={input['x-cognis-filter']?.mime_type}
        onchange={(next) => { values = { ...values, [name]: next }; candidates = null; }} />
    </div>
  {/each}

  {#if candidates}
    {#each Object.entries(candidates) as [slot, options] (slot)}
      <fieldset class="min-w-0 space-y-2 rounded-xl border border-separator p-3" data-testid="adopt-slot">
        <legend class="px-1 text-sm font-medium text-foreground">{slot}</legend>
        {#each options as candidate (candidate.schedule_id)}
          <label class="flex items-start gap-2 text-sm text-secondary">
            <input type="radio" name={`slot-${slot}`} value={candidate.schedule_id} checked={selection[slot] === candidate.schedule_id}
              onchange={() => { selection = { ...selection, [slot]: candidate.schedule_id }; }} />
            <span class="min-w-0 [overflow-wrap:anywhere]">{describe(candidate)}<span class="block font-mono text-xs text-muted">{candidate.schedule_id}</span></span>
          </label>
        {/each}
      </fieldset>
    {/each}
  {/if}

  {#if message}<p class="text-sm text-secondary" role="status">{message}</p>{/if}
  <Button type="submit" disabled={busy || projectStatus !== 'ready' || missing.length > 0 || unresolved.length > 0}>{busy ? 'Planning…' : 'Review adoption'}</Button>
</form>
