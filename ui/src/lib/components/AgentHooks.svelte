<script lang="ts">
  import { onMount } from 'svelte';
  import { api, asApiError } from '$lib/api/client';
  import { hookSourceLabel, hookTriggerSummary, type AgentHook, type HookAssignment } from '$lib/hooks';
  import Button from '$lib/components/ui/Button.svelte';
  import Switch from '$lib/components/ui/Switch.svelte';
  import { auth } from '$lib/stores/auth';
  import { addToast } from '$lib/stores/toasts';

  type Section = { title: string; note?: string; hooks: AgentHook[] };

  let { agentId } = $props<{ agentId: string }>();
  let hooks = $state<AgentHook[]>([]);
  let assignments = $state<HookAssignment[]>([]);
  let loading = $state(true);
  let busy = $state(false);
  let error = $state('');
  let open = $state<string | null>(null);
  let parameters = $state('{}');
  const readonly = $derived($auth.user?.role === 'viewer');
  const sections = $derived<Section[]>([
    {
      title: 'When a chat goes quiet',
      note: 'Hooks you turn on here run together in one background pass over the chat, unless one is set to run on its own.',
      hooks: hooks.filter(hook => hook.trigger === 'conversation_idle')
    },
    { title: 'After each reply', hooks: hooks.filter(hook => hook.trigger === 'turn_completed') },
    {
      title: 'While the agent works',
      hooks: hooks.filter(hook => !['conversation_idle', 'turn_completed'].includes(hook.trigger))
    }
  ].filter(section => section.hooks.length > 0));
  // An app that brought a hook was removed: its assignment stays until removed here.
  const unavailable = $derived(assignments.filter(a => !hooks.some(hook => hook.hook_id === a.hook_id)));

  function assignmentOf(hookId: string): HookAssignment | undefined {
    return assignments.find(a => a.hook_id === hookId);
  }
  function switchId(hookId: string, suffix = ''): string {
    return `hook-${hookId.replace(/[^a-zA-Z0-9_-]/g, '-')}${suffix}`;
  }
  async function load() {
    loading = true;
    try {
      const [registry, current] = await Promise.all([api.hooks.list(), api.hooks.assignments(agentId)]);
      hooks = registry.items; assignments = current.items; error = '';
    } catch (cause) { error = asApiError(cause).message; }
    finally { loading = false; }
  }
  async function save(assignment: HookAssignment, message?: string) {
    if (busy || readonly) return;
    busy = true; error = '';
    try {
      const result = await api.hooks.assign(agentId, assignment);
      assignments = [...assignments.filter(a => a.hook_id !== result.hook_id), result];
      addToast(message ?? (result.enabled ? 'Hook turned on.' : 'Hook turned off.'), 'success');
    } catch (cause) { error = asApiError(cause).message; }
    finally { busy = false; }
  }
  function setEnabled(hook: AgentHook, enabled: boolean) {
    const current = assignmentOf(hook.hook_id);
    void save({
      hook_id: hook.hook_id, enabled,
      parameters: current?.parameters ?? {}, run_separately: current?.run_separately ?? false
    });
  }
  async function saveParameters(assignment: HookAssignment) {
    try {
      const parsed = JSON.parse(parameters);
      if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') throw new Error('Parameters must be a JSON object.');
      await save({ ...assignment, parameters: parsed }, 'Hook parameters saved.');
    } catch (cause) { error = cause instanceof Error ? cause.message : String(cause); }
  }
  async function remove(hookId: string) {
    if (busy || readonly) return;
    busy = true; error = '';
    try {
      await api.hooks.unassign(agentId, hookId);
      assignments = assignments.filter(a => a.hook_id !== hookId);
      open = null;
      addToast('Hook removed.', 'success');
    } catch (cause) { error = asApiError(cause).message; }
    finally { busy = false; }
  }
  function toggleOptions(assignment: HookAssignment) {
    open = open === assignment.hook_id ? null : assignment.hook_id;
    parameters = JSON.stringify(assignment.parameters, null, 2);
  }
  onMount(load);
</script>

<section class="rounded-2xl border border-separator p-4 text-foreground sm:p-5" aria-label="Agent hooks">
  <div class="flex flex-wrap items-center justify-between gap-3">
    <h2 class="text-lg font-semibold">Hooks</h2>
    <a class="text-sm text-accent hover:text-accent-hover underline" href="/tools?tab=hooks">Manage hook definitions</a>
  </div>
  <p class="mt-1 text-sm text-muted">Turn on what this agent does by itself: reminders while it works, and what it keeps from a chat once the chat goes quiet.</p>
  {#if error}<p role="alert" class="mt-3 text-danger">{error} <button class="underline" onclick={load}>Retry loading</button></p>{/if}
  {#if loading}<p class="mt-3 text-sm text-muted">Loading hooks…</p>
  {:else}
    {#each sections as section (section.title)}
      <h3 class="mt-5 text-sm font-semibold text-secondary">{section.title}</h3>
      {#if section.note}<p class="mt-1 text-xs text-quiet">{section.note}</p>{/if}
      <ul class="mt-1 divide-y divide-separator">
        {#each section.hooks as hook (hook.hook_id)}
          {@const assignment = assignmentOf(hook.hook_id)}
          <li class="py-3">
            <div class="flex items-start gap-3">
              <div class="min-w-0 flex-1">
                <label for={switchId(hook.hook_id)} class="font-medium">{hook.name}</label>
                {#if hook.description}<p class="text-sm text-muted">{hook.description}</p>{/if}
                <p class="mt-0.5 text-xs text-quiet">
                  {hookSourceLabel(hook)} · {hookTriggerSummary(hook)}{assignment?.enabled && assignment.run_separately ? ' · Runs on its own' : ''}
                </p>
              </div>
              {#if assignment && !readonly}
                <Button variant="ghost" size="sm" disabled={busy} aria-expanded={open === hook.hook_id}
                  aria-label={`Options for ${hook.name}`} onclick={() => toggleOptions(assignment)}>Options</Button>
              {/if}
              <Switch id={switchId(hook.hook_id)} checked={assignment?.enabled ?? false} disabled={readonly || busy}
                onchange={enabled => setEnabled(hook, enabled)} />
            </div>
            {#if assignment && open === hook.hook_id}
              <div class="mt-3 space-y-3 rounded-xl bg-inset p-3">
                {#if hook.combinable}
                  <div class="flex items-center justify-between gap-3">
                    <label for={switchId(hook.hook_id, '-alone')} class="text-sm">Run on its own
                      <span class="block text-xs text-quiet">Its own background pass instead of one shared with the other hooks above.</span>
                    </label>
                    <Switch id={switchId(hook.hook_id, '-alone')} checked={assignment.run_separately ?? false} disabled={busy}
                      onchange={alone => void save({ ...assignment, run_separately: alone }, alone ? 'The hook runs on its own.' : 'The hook runs with the others.')} />
                  </div>
                {/if}
                <label class="block text-sm">Parameter overrides (JSON object)
                  <textarea class="mt-1 w-full rounded-lg border border-control-border bg-surface p-2 font-mono text-foreground focus:border-accent" rows="4" bind:value={parameters}></textarea>
                </label>
                <div class="flex flex-wrap gap-2">
                  <Button size="sm" variant="secondary" disabled={busy} onclick={() => saveParameters(assignment)}>Save parameters</Button>
                  <Button size="sm" variant="danger" disabled={busy} onclick={() => remove(hook.hook_id)}>Remove</Button>
                </div>
              </div>
            {/if}
          </li>
        {/each}
      </ul>
    {/each}
    {#if hooks.length === 0}<p class="my-3 text-sm text-muted">No hooks yet. Create your own under Manage hook definitions.</p>{/if}
    {#if unavailable.length > 0}
      <h3 class="mt-5 text-sm font-semibold text-secondary">No longer available</h3>
      <ul class="mt-1 divide-y divide-separator">
        {#each unavailable as assignment (assignment.hook_id)}
          <li class="flex items-center justify-between gap-3 py-3">
            <div class="min-w-0"><p class="break-all font-mono text-sm">{assignment.hook_id}</p>
              <p class="text-xs text-quiet">Its app or hook was removed. Remove it here.</p></div>
            {#if !readonly}<Button size="sm" variant="ghost" disabled={busy} onclick={() => remove(assignment.hook_id)}>Remove</Button>{/if}
          </li>
        {/each}
      </ul>
    {/if}
  {/if}
</section>
