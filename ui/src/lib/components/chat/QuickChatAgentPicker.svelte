<script lang="ts">
  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import type { Agent } from '$lib/types/api';

  /** The agent list of the quick composer and of Spotlight's new-conversation row: one list, one look. */
  let { suggested, others, onPick, testId = undefined, class: className = '' }: {
    suggested: Agent[];
    others: Agent[];
    onPick: (agent: Agent) => void;
    testId?: string;
    class?: string;
  } = $props();

  const nameOf = (item: Agent) => item.display_name ?? item.name;
</script>

<ul class={`overflow-y-auto ${className}`} role="listbox" aria-label="Agent" data-testid={testId}>
  {#each [...suggested, ...others] as item (item.agent_id)}
    <li role="option" aria-selected="false">
      <!-- A button centres its text; the name has to start next to the avatar. -->
      <Button variant="ghost" class="w-full justify-start gap-2 px-2 text-left font-normal text-foreground"
        data-agent-id={item.agent_id} onclick={() => onPick(item)}>
        <AgentAvatar name={nameOf(item)} avatarUrl={item.avatar_url} draggable={false} class="h-6 w-6 shrink-0 rounded-full text-xs" />
        <span class="min-w-0 flex-1 truncate text-left">{nameOf(item)}</span>
        {#if suggested.includes(item)}<span class="text-xs text-muted">suggested</span>{/if}
      </Button>
    </li>
  {/each}
  {#if suggested.length + others.length === 0}
    <li class="px-2 py-1.5 text-sm text-muted">No other agents.</li>
  {/if}
</ul>
