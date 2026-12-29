<script lang="ts">
  import DeferredView from '../DeferredView.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { headerMenu, type ChatHeaderMenuItem } from './header-menu-definition';
  import type { DockPinnableChat } from '$lib/dashboard/dock';
  let { items, conversation, label = 'Conversation options' }: { items: ChatHeaderMenuItem[];
    /** The menu's accessible name; its button reads "More <label>". */
    label?: string;
    conversation?: DockPinnableChat & { title?: string | null } | null } = $props();
  let opened = $state(false), trigger = $state<HTMLButtonElement | null>(null);
</script>
<div class="relative shrink-0">
  <Button bind:ref={trigger} variant="ghost" size="glyph" aria-label={`More ${label.toLowerCase()}`} title="More" aria-haspopup="menu" aria-expanded={opened} onclick={() => opened = !opened}>
    <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.8" /><circle cx="12" cy="12" r="1.8" /><circle cx="19" cy="12" r="1.8" /></svg>
  </Button>
  {#if opened}
    <div class="absolute right-0 top-full z-50 mt-1 min-w-52">
      <DeferredView load={headerMenu.load} label="Loading conversation actions…">
        {#snippet children(Menu)}<Menu {items} {conversation} {label} trigger={trigger ?? undefined} onClose={() => opened = false} />{/snippet}
      </DeferredView>
    </div>
  {/if}
</div>
