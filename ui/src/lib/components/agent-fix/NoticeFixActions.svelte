<script lang="ts">
  /**
   * "Ask <assistant> to fix it" for a system notice: one tap sends the notice to the person's main
   * assistant in its main chat, once per occurrence.
   */
  import AgentFixActions from './AgentFixActions.svelte';
  import { api, asApiError } from '$lib/api/client';
  import { fixRequestText, type TaskAgentFix } from '$lib/agent-fix';
  import { conversationOpener, elementAnchor } from '$lib/feedback/conversation-opener';

  let { notificationId, occurrence, title }: { notificationId: string; occurrence: number; title: string } = $props();

  let fix = $state<TaskAgentFix | null>(null);
  let busy = $state(false);
  let error = $state('');
  let root = $state<HTMLElement>();
  const openConversation = conversationOpener();

  function read(): void {
    // 404: nothing to offer (resolved meanwhile, or no assistant yet); the row stays as it is.
    void api.inbox.fixStatus(notificationId, occurrence).then((value) => { fix = value; }).catch(() => { fix = null; });
  }
  $effect(() => { read(); });
  $effect(() => {
    if (fix?.state !== 'working') return;
    const timer = setInterval(read, 5000);
    return () => clearInterval(timer);
  });

  async function ask(): Promise<void> {
    if (busy) return;
    busy = true; error = '';
    try { fix = await api.inbox.requestFix(notificationId, { body: fixRequestText(false), occurrence }); }
    catch (caught) { error = asApiError(caught).message; }
    finally { busy = false; }
  }

  function discuss(): void {
    if (!fix?.conversation_id || !openConversation) return;
    openConversation({ conversationId: fix.conversation_id, anchor: elementAnchor(() => root), title, context: fixRequestText(false) });
  }
</script>

{#if fix}
  <div bind:this={root} class="w-full">
    <AgentFixActions agent={fix.agent_name} state={fix.state} canSend {busy} {error} onFix={() => void ask()}
      onDiscuss={fix.conversation_id && openConversation ? discuss : undefined} />
  </div>
{/if}
