<script lang="ts">
  import Check from 'lucide-svelte/icons/check';
  import Globe from 'lucide-svelte/icons/globe';

  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import type { Agent } from '$lib/types/api';

  /** The agent list of the quick composer and of Spotlight's new-conversation row: one list, one look. */
  let { chosen = null, suggested, others, onPick, testId = undefined, class: className = '' }: {
    /** The agent the chat goes to now: listed first and marked. */
    chosen?: Agent | null;
    suggested: Agent[];
    others: Agent[];
    onPick: (agent: Agent) => void;
    testId?: string;
    class?: string;
  } = $props();

  const nameOf = (item: Agent) => item.display_name ?? item.name;
  const items = $derived(chosen ? [chosen, ...suggested, ...others] : [...suggested, ...others]);
</script>

<ul class={`overflow-y-auto ${className}`} role="listbox" aria-label="Agent" data-testid={testId}>
  {#each items as item (item.agent_id)}
    <li role="option" aria-selected={item === chosen}>
      <!-- A button centres its text; the name has to start next to the avatar. -->
      <Button variant="ghost" class="w-full justify-start gap-2 px-2 text-left font-normal text-foreground"
        data-agent-id={item.agent_id} onclick={() => onPick(item)}>
        <AgentAvatar name={nameOf(item)} avatarUrl={item.avatar_url} draggable={false} class="h-6 w-6 shrink-0 rounded-full text-xs" />
        {#if item.remote_agent}
          <!-- Always with the instance: the name is what somebody there calls it. -->
          <span class="min-w-0 flex-1 text-left">
            <span class="block truncate"><bdi>{nameOf(item)}</bdi></span>
            <span class="flex min-w-0 items-center gap-1 text-xs text-secondary">
              <Globe size={12} class="shrink-0" aria-hidden="true" />
              <span class="min-w-0 truncate">{item.remote_agent.instance} · {#if item.remote_agent.is_external}external{:else}<bdi>{item.remote_agent.owner_name}</bdi>{/if}</span>
            </span>
          </span>
        {:else}
          <span class="min-w-0 flex-1 truncate text-left">{nameOf(item)}</span>
        {/if}
        {#if item === chosen}
          <Check size={16} class="shrink-0 text-accent" aria-hidden="true" />
        {:else if suggested.includes(item)}
          <span class="text-xs text-muted">also fits</span>
        {/if}
      </Button>
    </li>
  {/each}
  {#if suggested.length + others.length === 0}
    <li class="px-2 py-1.5 text-sm text-muted">No other agents.</li>
  {/if}
</ul>
