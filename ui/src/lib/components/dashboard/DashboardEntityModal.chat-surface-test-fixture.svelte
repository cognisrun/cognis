<script lang="ts">
  import { onDestroy } from 'svelte';
  import { portal } from '$lib/actions/portal';
  import { takeChatHeaderSlot } from '$lib/components/chat/chat-header-slot';
  import { mountConversationWorkspaceFixture, realSurface, type SurfaceExports } from './conversation-workspace-fixture-state';

  // Session logs render the real surface; conversation windows use this stateful stand-in.
  let { ...props }: Record<string, unknown> = $props();
  const conversationId = $derived(String(props.conversationId ?? ''));
  const RealSurface = realSurface.component;
  let real: SurfaceExports | undefined = $state();
  const fixture = mountConversationWorkspaceFixture();
  const mountId = fixture.mountId;
  let draft = $state('');
  let inspectorTab = $state('overview');
  let scrollPosition = $state('640');
  let inspectorVisible = $state(true);

  $effect(() => {
    inspectorVisible = props.inspectorOpen !== false;
  });

  onDestroy(fixture.destroy);
  // Like the real surface, the stand-in puts its inspector toggle in the host's header row.
  const headerSlot = takeChatHeaderSlot();

  export async function toggleInspector(open = !inspectorVisible): Promise<void> {
    if (real) return real.toggleInspector(open);
    inspectorVisible = open;
    (props.onInspectorStateChange as ((open: boolean) => void) | undefined)?.(open);
  }
  export function handleEscape(): boolean { return real?.handleEscape() ?? false; }
  export function getInspectorState(): { open: boolean; controlsId: string } {
    return real?.getInspectorState() ?? { open: inspectorVisible, controlsId: `fixture-inspector-${conversationId}` };
  }
</script>

{#if props.variant === 'logs' && RealSurface}
  <RealSurface bind:this={real} {...props} />
{:else}
<div
  data-testid="conversation-modal-workspace"
  data-mount-id={mountId}
  data-conversation-id={conversationId}
  data-inspector-open={inspectorVisible}
>
  {#if $headerSlot}<button use:portal={$headerSlot} type="button" data-testid="chat-header-info" aria-expanded={inspectorVisible} onclick={() => { void toggleInspector(); }}>Details</button>{/if}
  <textarea data-testid="workspace-draft" bind:value={draft}></textarea>
  <input data-testid="workspace-scroll" bind:value={scrollPosition} />
  <select data-testid="workspace-inspector-tab" bind:value={inspectorTab}>
    <option value="overview">Overview</option>
    <option value="work">Work</option>
    <option value="session">Session</option>
  </select>
  <span data-testid="workspace-autotail">paused</span>
  <span data-testid="workspace-queue">queued:2</span>
  <span data-testid="workspace-outbox">pending:1</span>
</div>
{/if}
