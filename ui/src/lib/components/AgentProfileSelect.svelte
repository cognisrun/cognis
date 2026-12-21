<script lang="ts">
  import ChevronDown from 'lucide-svelte/icons/chevron-down';

  import type { Agent } from '$lib/types/api';
  import { autoProfileSelectionForAgent, profileOptionsForAgent } from '$lib/agents';

  export let agents: Agent[] = [];
  export let agentId = '';
  export let value = '';
  export let allowAuto = false;
  export let mode: 'auto' | 'default' | null = null;
  export let label = 'Agent profile';
  export let help = 'Leave empty to use the selected agent default profile.';
  export let disabled = false;
  /**
   * A text chip for a composer, with the native select laid over it so the platform picker stays: the label
   * stays for assistive technology and the help text is left out.
   */
  export let compact = false;

  $: selectedAgent = agents.find((agent) => agent.agent_id === agentId) ?? null;
  $: profileOptions = profileOptionsForAgent(selectedAgent);
  $: autoEnabled = autoProfileSelectionForAgent(selectedAgent).enabled;
  $: effectiveMode = autoEnabled && mode !== 'default' ? 'auto' : 'default';
  // UI policy values must not collide with real profile IDs such as "auto".
  $: selection = allowAuto
    ? value ? `profile:${value}` : `mode:${effectiveMode}`
    : value;

  $: chipLabel = selection === 'mode:auto' ? 'Auto'
    : selection === 'mode:default' || selection === '' ? 'Default'
    : profileOptions.find((profile) => profile.profileId === value)?.label ?? value;

  function changeSelection(event: Event): void {
    const next = (event.currentTarget as HTMLSelectElement).value;
    if (!allowAuto) {
      value = next;
    } else if (next.startsWith('profile:')) {
      value = next.slice('profile:'.length);
      mode = null;
    } else {
      value = '';
      mode = next === 'mode:auto' ? 'auto' : 'default';
    }
  }
</script>

<label class={compact
  ? 'relative inline-flex h-9 max-w-[10rem] items-center gap-1 rounded-xl bg-raised px-3 text-sm font-medium text-foreground transition focus-within:ring-2 focus-within:ring-accent hover:bg-surface-hover'
  : 'block space-y-2 text-sm font-medium text-foreground'}>
  <span class:sr-only={compact}>{label}</span>
  {#if compact}
    <span class="truncate" aria-hidden="true">{chipLabel}</span>
    <ChevronDown class="h-3 w-3 shrink-0 text-muted" aria-hidden="true" />
  {/if}
  <select
    value={selection}
    on:change={changeSelection}
    disabled={disabled || !selectedAgent || (!allowAuto && profileOptions.length === 0)}
    class={compact
      ? 'absolute inset-0 h-full w-full cursor-pointer opacity-0 disabled:cursor-default'
      : 'w-full rounded-xl border border-control-border bg-surface px-3 py-2 text-sm text-foreground focus:border-accent disabled:opacity-50'}
  >
    {#if allowAuto && autoEnabled}
      <option value="mode:auto">{compact ? 'Auto' : 'Auto · select once from the first request'}</option>
    {/if}
    <option value={allowAuto ? 'mode:default' : ''}>Default profile</option>
    {#if value && !profileOptions.some((profile) => profile.profileId === value)}
      <option value={allowAuto ? `profile:${value}` : value}>{value}</option>
    {/if}
    {#each profileOptions as profile}
      <option value={allowAuto ? `profile:${profile.profileId}` : profile.profileId}>{profile.label}</option>
    {/each}
  </select>
  {#if help && !compact}
    <small class="block text-xs font-normal text-quiet">{help}</small>
  {/if}
</label>
