<script lang="ts">
  /**
   * A conversation embedded in an app: a side panel on desktop and a
   * full-height sheet on a phone. With an `anchor` it is the mini chat: a
   * popover pointing at what it was opened from, a sheet on a phone. All chat
   * behaviour comes from ChatSurface; the host owns only placement, the title and
   * closing.
   */
  import X from 'lucide-svelte/icons/x';
  import AppWindow from 'lucide-svelte/icons/app-window';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import AnchoredPanel from '$lib/components/ui/AnchoredPanel.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { provideChatHeaderSlot } from '$lib/components/chat/chat-header-slot';
  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import { holdConversation } from '$lib/chat-v2/conversation-controller.svelte';
  import type { MiniChatAnchor } from '$lib/chat/mini-chat';
  import { isMobile } from '$lib/stores/viewport';
  import ChatSurface from './ChatSurface.svelte';

  let {
    conversationId,
    sessionId = undefined,
    title,
    open = true,
    onClose,
    width = '28rem',
    anchor = undefined,
    context = '',
    sideThreadId = null,
    workItemId = null,
    onOpenAsWindow = undefined,
  }: {
    conversationId: string;
    sessionId?: string;
    title: string;
    open?: boolean;
    onClose: () => void;
    /** Desktop panel width; a phone always uses the full sheet. */
    width?: string;
    /** The mini chat: where it was opened from. */
    anchor?: MiniChatAnchor;
    /** Mini: one line under the title. */
    context?: string;
    /** Mini: shows this side thread of the conversation. */
    sideThreadId?: string | null;
    /** The work item that controls the conversation: the composer writes to it. */
    workItemId?: string | null;
    /** Mini: opens the conversation as a window (its page on a phone); offered when set. */
    onOpenAsWindow?: () => void;
  } = $props();
  const mini = $derived(!!anchor);

  // The chat's header actions sit in this header row.
  const headerSlot = provideChatHeaderSlot();
  // The surface below holds the same controller: one per conversation.
  const held = holdConversation(() => conversationId);
  const agent = $derived(held.controller.agent);
</script>

{#snippet header()}
  <header class="flex min-w-0 flex-1 items-center gap-1">
    {#if mini && agent}
      <AgentAvatar name={agent.display_name ?? agent.name} avatarUrl={agent.avatar_url} draggable={false}
        class="mr-1 h-6 w-6 shrink-0 rounded-full text-xs" />
    {/if}
    <div class="min-w-0 flex-1">
      <h2 class="truncate text-sm font-semibold text-strong">{title}</h2>
      {#if mini && context}<p class="truncate text-xs text-muted" title={context} data-testid="mini-chat-context">{context}</p>{/if}
    </div>
    <div bind:this={$headerSlot} class="contents"></div>
    {#if mini && onOpenAsWindow}
      <Button variant="ghost" size="icon" aria-label="Open as window" title="Open as window" onclick={onOpenAsWindow}
        data-testid="mini-chat-open-window">
        <AppWindow class="h-4 w-4" />
      </Button>
    {/if}
    <Button variant="ghost" size="icon" aria-label="Close conversation" title="Close" onclick={onClose}>
      <X class="h-4 w-4" />
    </Button>
  </header>
{/snippet}

{#snippet body()}
  {#key `${conversationId}:${sideThreadId ?? ''}`}
    <ChatSurface variant={mini ? 'mini' : 'panel'} {conversationId} {sessionId} {sideThreadId} {workItemId}
      inspectorOpen={false} {onOpenAsWindow} />
  {/key}
{/snippet}

{#if anchor}
  <!-- The timeline scrolls itself: the popover gives the chat a fixed height, the sheet its own. -->
  <AnchoredPanel {open} label={title} anchor={anchor.rects} {onClose} {header} width={400}
    returnFocus={anchor.focus} portalTarget={anchor.layer?.() ?? undefined} testId="mini-chat" initialFocus="textarea"
    bodyClass="flex flex-col overflow-hidden p-0 min-[720px]:h-[min(33.75rem,calc(100dvh-6rem))]"
    sheetMaxHeight="62dvh" sheetClass="h-full" sheetExpandable>
    {@render body()}
  </AnchoredPanel>
{:else if $isMobile}
  <Sheet {open} {onClose} label={title} side="bottom" maxHeight="100dvh" {header} class="h-full" panelId="chat-panel"
    bodyClass="flex flex-col overflow-hidden p-0">
    <!-- The timeline scrolls itself; the sheet body only bounds the chat so the composer stays in view. -->
    {@render body()}
  </Sheet>
{:else if open}
  <aside id="chat-panel" data-testid="chat-panel" aria-label={title}
    class="flex h-full min-h-0 shrink-0 flex-col border-l border-separator/80 bg-elevated"
    style:width={width}>
    <div class="flex shrink-0 items-center border-b border-separator/80 px-3 py-2">{@render header()}</div>
    <div class="flex min-h-0 flex-1 flex-col">{@render body()}</div>
  </aside>
{/if}
