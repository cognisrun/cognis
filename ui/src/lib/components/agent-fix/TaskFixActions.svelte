<script lang="ts">
  /**
   * A failed background task's agent actions in Needs you and notifications: the same two actions as a
   * document button's failure, sent to the conversation where the agent handles the incident (else its
   * main chat). `initial` comes with a schedule issue; a notification row reads it on its own.
   */
  import AgentFixActions from './AgentFixActions.svelte';
  import { fixRequestText, loadTaskFix, sendTaskFix, type TaskAgentFix } from '$lib/agent-fix';
  import { conversationOpener, elementAnchor } from '$lib/feedback/conversation-opener';

  let { taskId, title, initial = null }: { taskId: string; title: string; initial?: TaskAgentFix | null } = $props();

  let fix = $state<TaskAgentFix | null>(null);
  let busy = $state(false);
  let error = $state('');
  let root = $state<HTMLElement>();
  const openConversation = conversationOpener();

  // A newer `initial` (the dashboard refreshed) replaces what this row shows.
  $effect(() => {
    fix = initial;
    if (!initial) loadTaskFix(taskId).then((value) => { fix = value; }).catch(() => { fix = null; });
  });

  // While the agent is on it, the row follows its progress.
  $effect(() => {
    if (fix?.state !== 'working') return;
    const timer = setInterval(() => {
      loadTaskFix(taskId).then((value) => { fix = value; }).catch(() => {});
    }, 5000);
    return () => clearInterval(timer);
  });

  async function ask(): Promise<void> {
    if (busy) return;
    busy = true; error = '';
    try { fix = await sendTaskFix(taskId, fixRequestText(false)); }
    catch (value) { error = value instanceof Error ? value.message : 'Could not send.'; }
    finally { busy = false; }
  }

  function discuss(): void {
    if (!fix?.conversation_id || !openConversation) return;
    openConversation({
      conversationId: fix.conversation_id,
      anchor: elementAnchor(() => root),
      title,
      context: fixRequestText(false),
    });
  }
</script>

{#if fix}
  <div bind:this={root} class="w-full" data-testid={`task-fix-${taskId}`}>
    <AgentFixActions agent={fix.agent_name} state={fix.state} canSend {busy} {error} onFix={() => void ask()}
      onDiscuss={fix.conversation_id && openConversation ? discuss : undefined} />
  </div>
{/if}
