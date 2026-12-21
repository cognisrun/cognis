<script lang="ts">
  /**
   * A conversation embedded in an app: a side panel on desktop and a
   * full-height sheet on a phone. All chat behaviour comes from ChatSurface;
   * the host owns only placement, the title and closing.
   */
  import X from 'lucide-svelte/icons/x';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import SessionDetailsButton from '$lib/components/session/SessionDetailsButton.svelte';
  import { isMobile } from '$lib/stores/viewport';
  import ChatSurface from './ChatSurface.svelte';

  let {
    conversationId,
    sessionId = undefined,
    title,
    open = true,
    onClose,
    width = '28rem',
  }: {
    conversationId: string;
    sessionId?: string;
    title: string;
    open?: boolean;
    onClose: () => void;
    /** Desktop panel width; a phone always uses the full sheet. */
    width?: string;
  } = $props();

  let surface: ChatSurface | undefined = $state();
  let inspectorOpen = $state(false);
  const controlsId = $derived(surface ? surface.getInspectorState().controlsId : '');
</script>

{#snippet header()}
  <div class="flex min-w-0 flex-1 items-center gap-1">
    <h2 class="min-w-0 flex-1 truncate text-sm font-semibold text-strong">{title}</h2>
    {#if surface}
      <SessionDetailsButton open={inspectorOpen} ariaControls={controlsId}
        testId="chat-panel-inspector-toggle" onclick={() => { void surface?.toggleInspector(); }} />
    {/if}
    <Button variant="ghost" size="icon" aria-label="Close conversation" title="Close" onclick={onClose}>
      <X class="h-4 w-4" />
    </Button>
  </div>
{/snippet}

{#snippet body()}
  {#key conversationId}
    <ChatSurface bind:this={surface} variant="panel" {conversationId} {sessionId}
      inspectorOpen={false} inspectorControlInHeader
      onInspectorStateChange={(value: boolean) => { inspectorOpen = value; }} />
  {/key}
{/snippet}

{#if $isMobile}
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
