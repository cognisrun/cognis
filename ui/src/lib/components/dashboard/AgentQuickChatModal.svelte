<script lang="ts">
  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import DashboardModalShell from '$lib/components/dashboard/DashboardModalShell.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import ChatSurface from '$lib/components/chat-surface/ChatSurface.svelte';
  import { goto } from '$app/navigation';
  import { api, asApiError } from '$lib/api/client';
  import type { Agent } from '$lib/types/api';

  /**
   * Quick chat modal opened from an agent avatar in the Control Center
   * strip. Resolves (or creates) the agent-direct conversation for the
   * clicked agent, then reuses the same compact conversation chat as the
   * entity modal.
   */

  let {
    agent,
    onClose,
    embedded = false,
    onResolved,
    onConversationInitialLoaded,
    inspectorOpen = false,
    inspectorControlInHeader = false,
    inspectorDocked,
    onInspectorStateChange,
    onInspectorWidthChange,
  } = $props<{
    agent: Agent;
    onClose: () => void;
    embedded?: boolean;
    onResolved?: (conversationId: string) => void;
    onConversationInitialLoaded?: (conversationId: string) => void | Promise<void>;
    inspectorOpen?: boolean;
    inspectorControlInHeader?: boolean;
    /** Set by a workspace window: whether the inspector sits beside the chat or over it. */
    inspectorDocked?: boolean;
    onInspectorStateChange?: (open: boolean) => void;
    onInspectorWidthChange?: (width: number) => void;
  }>();

  let loading = $state(true);
  let error = $state<string | null>(null);
  let conversationId = $state<string | null>(null);
  let boundAgentId = '';
  let modalInspectorOpen = $state(false);
  // Like a topic chat's modal: one header row holds the title, the inspector toggle, open-as-page and close.
  const headerInspector = $derived(inspectorControlInHeader || !embedded);

  $effect(() => {
    modalInspectorOpen = inspectorOpen;
  });

  function handleInspectorStateChange(open: boolean): void {
    modalInspectorOpen = open;
    onInspectorStateChange?.(open);
  }

  function openCanonical(event: MouseEvent): void {
    event.stopPropagation();
    if (!conversationId) return;
    const href = `/chat/${encodeURIComponent(conversationId)}`;
    onClose();
    void goto(href);
  }
  let conversationWorkspace = $state<{
    handleEscape(): boolean;
    toggleInspector(open?: boolean): Promise<void>;
    sidebarWidth(): number | null;
  } | null>(null);

  export function handleEscape(): boolean {
    return conversationWorkspace?.handleEscape() ?? false;
  }

  export function toggleInspector(open = !modalInspectorOpen): Promise<void> | undefined {
    return conversationWorkspace?.toggleInspector(open);
  }

  /** The width the conversation inspector takes beside the chat. */
  export function sidebarWidth(): number | null {
    return conversationWorkspace?.sidebarWidth() ?? null;
  }

  async function resolve(): Promise<void> {
    loading = true;
    error = null;
    try {
      const conversation = await api.conversations.resolve({
        agent_id: agent.agent_id,
        scope: 'agent_direct'
      });
      conversationId = conversation.conversation_id;
      onResolved?.(conversation.conversation_id);
    } catch (caught) {
      error = asApiError(caught).message || 'Could not open this agent.';
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    if (agent.agent_id === boundAgentId) return;
    boundAgentId = agent.agent_id;
    conversationId = null;
    void resolve();
  });
</script>

<DashboardModalShell
  title={agent.display_name ?? agent.name}
  {onClose}
  testId="agent-quick-chat-modal"
  {embedded}
  onEscape={handleEscape}
  onExternal={conversationId ? openCanonical : undefined}
  inspectorOpen={modalInspectorOpen}
  inspectorControlsId={conversationId ? `dashboard-conversation-inspector-${conversationId}` : undefined}
  onToggleInspector={conversationId ? () => { void toggleInspector(); } : undefined}
>
    <div class="flex min-h-0 flex-1 flex-col overflow-hidden" data-testid="agent-quick-chat-modal-body">
      {#if loading}
        <div class="flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center text-sm text-muted">
          <AgentAvatar name={agent.display_name ?? agent.name} avatarUrl={agent.avatar_url} class="h-10 w-10" />
          <p>Opening…</p>
        </div>
      {:else if error}
        <div class="m-4 rounded-xl border border-danger-border bg-danger-subtle p-4 text-sm text-danger" role="alert">
          <p>{error}</p>
          <Button class="mt-3" size="sm" variant="secondary" onclick={() => void resolve()}>Try again</Button>
        </div>
      {:else if conversationId}
        <ChatSurface
          bind:this={conversationWorkspace}
          variant="window"
          {conversationId}
          agents={[agent]}
          onInitialLoaded={onConversationInitialLoaded}
          inspectorOpen={modalInspectorOpen}
          inspectorControlInHeader={headerInspector}
          {inspectorDocked}
          onInspectorStateChange={handleInspectorStateChange}
          {onInspectorWidthChange}
        />
      {/if}
    </div>
</DashboardModalShell>
