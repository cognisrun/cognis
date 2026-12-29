<script lang="ts">
  import ActivityAvatar from '$lib/components/ActivityAvatar.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import HScrollFrame from '$lib/components/ui/HScrollFrame.svelte';
  import { conversationActivityState, type ActivityAvatarState } from '$lib/conversation-activity';
  import { flip } from 'svelte/animate';
  import { hscroll } from '$lib/dashboard/hscroll';
  import { inOrder } from '$lib/dashboard/stable-order';
  import { createStableList, flipOptions } from '$lib/dashboard/stable-list.svelte';
  import type { AgentStripEntry } from '$lib/dashboard/home';
  import { chatWork } from '$lib/stores/chatWork';
  import type { Agent } from '$lib/types/api';

  /**
   * The primary agents, always on the dashboard like the Apps strip, most recently active first. Each
   * avatar reports its direct chat the way the sidebar and the chat list do (`ActivityAvatar`): a ring
   * while a turn or background work runs, a dot when it waits for you, failed or has something unread.
   * A tap opens that chat.
   */
  let { entries = [], openConversationIds = [], class: className = '', onSelectAgent }: {
    entries?: AgentStripEntry[];
    /** Chats open in a window right now: their replies count as read. */
    openConversationIds?: string[];
    class?: string;
    onSelectAgent: (agent: Agent) => void;
  } = $props();

  const backgroundWork = $derived($chatWork);
  // Agents sort by their last message: a read that changes that order moves them only when nobody is looking.
  const list = createStableList(() => entries.map((entry) => entry.agent.agent_id));
  const ordered = $derived(inOrder(entries, (entry) => entry.agent.agent_id, list.keys));

  function stateOf(entry: AgentStripEntry): ActivityAvatarState | null {
    return entry.conversation
      ? conversationActivityState(entry.conversation, {
          backgroundWork,
          open: openConversationIds.includes(entry.conversation.conversation_id),
        })
      : null;
  }

  /** What the avatar says, for the button's name; nothing when the chat is quiet. */
  function statusText(state: ActivityAvatarState | null): string {
    if (!state) return '';
    if (state.error || state.attention) return state.label;
    if (state.active) return 'working';
    if (state.background) return 'background work running';
    return state.unread ? 'unread' : '';
  }
</script>

{#if entries.length}
  <HScrollFrame class={className}>
  <nav class="flex min-w-0 gap-3 px-1 py-1.5" aria-label="Agents" data-testid="dashboard-agent-strip" use:hscroll use:list.attach>
    {#each ordered as entry (entry.agent.agent_id)}
      {@const name = entry.agent.display_name ?? entry.agent.name}
      {@const state = stateOf(entry)}
      {@const status = statusText(state)}
      <div class="flex shrink-0" animate:flip={flipOptions()}>
        <Button variant="ghost" size="inline" data-testid={`dashboard-agent-avatar-${entry.agent.agent_id}`} aria-label={`Chat with ${name}${status ? `, ${status}` : ''}`}
          class="relative w-[4.5rem] shrink-0 flex-col gap-1.5 rounded-xl p-1 text-center hover:bg-raised/60"
          onclick={() => onSelectAgent(entry.agent)}>
          <ActivityAvatar {name} avatarUrl={entry.agent.avatar_url} draggable={false} {state} class="h-12 w-12" />
          <span class="w-full truncate text-xs text-secondary">{name}</span>
        </Button>
      </div>
    {/each}
  </nav>
  </HScrollFrame>
{/if}
