<script lang="ts">
  import Pin from 'lucide-svelte/icons/pin';
  import PinOff from 'lucide-svelte/icons/pin-off';
  import Button from '$lib/components/ui/Button.svelte';
  import type { Conversation } from '$lib/types/api';
  import { userPreferences } from '$lib/stores/userPreferences';
  import { isChatKeptInDock, setChatKeptInDock } from '$lib/dashboard/dock-chat-pin';

  /** Keep in Dock / Remove from Dock for the open chat (icon button in a header). */
  let { conversation }: { conversation: Conversation | null } = $props();
  const kept = $derived(!!conversation && isChatKeptInDock($userPreferences.display.dock_pins, conversation.conversation_id));
  const label = $derived(kept ? 'Remove from Dock' : 'Keep in Dock');
  let busy = $state(false);
  async function toggle(): Promise<void> {
    if (!conversation || busy) return;
    busy = true;
    try { await setChatKeptInDock(conversation.conversation_id, !kept, conversation.title); } finally { busy = false; }
  }
</script>

{#if conversation}
  <Button variant="secondary" size="icon" class="shrink-0 text-muted hover:text-accent"
    aria-label={label} aria-pressed={kept} title={label} data-testid="keep-chat-in-dock" onclick={toggle} disabled={busy}>
    {#if kept}<PinOff class="h-4 w-4" aria-hidden="true" />{:else}<Pin class="h-4 w-4" aria-hidden="true" />{/if}
  </Button>
{/if}
