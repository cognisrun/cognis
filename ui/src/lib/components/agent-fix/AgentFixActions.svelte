<script lang="ts">
  /**
   * The agent's part of a failure's detail: "Ask ‹agent› to fix it" sends the prefilled request in one
   * tap, "Discuss with ‹agent›" opens its conversation as a mini chat. Once sent, a line says how far it
   * got. Someone who only comments (not the owner) gets "Comment" and then "Awaiting owner review".
   */
  import Button from '$lib/components/ui/Button.svelte';
  import { agentFixLine, type AgentFixState } from '$lib/agent-fix';

  let {
    agent, state, canSend, czech = false, busy = false, error = '', onFix, onDiscuss,
  }: {
    agent: string;
    state: AgentFixState;
    canSend: boolean;
    czech?: boolean;
    busy?: boolean;
    error?: string;
    onFix: () => void;
    /** Absent when there is no conversation to open (the agent has no chat yet, or this person may not read it). */
    onDiscuss?: () => void;
  } = $props();

  const line = $derived(agentFixLine(state, agent, czech));
  const ask = $derived(state === 'none' || state === 'failed');
</script>

<div class="flex flex-wrap items-center gap-2" data-testid="agent-fix" data-state={state}>
  {#if ask && canSend}
    <Button size="sm" disabled={busy} onclick={onFix} data-testid="agent-fix-send">
      {czech ? `Nechat ${agent} opravit` : `Ask ${agent} to fix it`}
    </Button>
  {:else if ask}
    <Button size="sm" variant="secondary" disabled={busy} onclick={onFix} data-testid="agent-fix-comment">
      {czech ? 'Okomentovat' : 'Comment'}
    </Button>
  {/if}
  {#if canSend && onDiscuss}
    <Button size="sm" variant="secondary" onclick={onDiscuss} data-testid="agent-fix-discuss">
      {czech ? `Probrat s ${agent}` : `Discuss with ${agent}`}
    </Button>
  {/if}
  {#if line}<p class="w-full text-sm text-secondary" role="status" data-testid="agent-fix-status">{line}</p>{/if}
  {#if error}<p class="w-full text-sm text-danger" role="alert">{error}</p>{/if}
</div>
