<script lang="ts">
  import { onMount } from 'svelte';
  import Search from 'lucide-svelte/icons/search';

  import Button from '$lib/components/ui/Button.svelte';
  import { openPalette } from '$lib/palette/open';

  /**
   * The dashboard's search field: it opens the command palette (⌘K) instead of searching in place.
   * A click, Enter or Space opens it; typed characters become the palette's query, also those typed
   * while the palette is still loading.
   */
  let { class: className = '' } = $props<{ class?: string }>();

  let shortcut = $state('⌘K');
  onMount(() => { shortcut = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘K' : 'Ctrl K'; });

  let typedText = '';
  let opening = false;
  async function typed(event: KeyboardEvent): Promise<void> {
    if (event.isComposing || event.metaKey || event.ctrlKey || event.altKey || event.key.length !== 1 || event.key === ' ') return;
    event.preventDefault();
    typedText += event.key;
    if (opening) return;
    opening = true;
    let sent = '';
    do {
      sent = typedText;
      await openPalette(sent);
    } while (typedText !== sent);
    typedText = '';
    opening = false;
  }
</script>

<Button variant="secondary" data-testid="dashboard-launcher" aria-keyshortcuts="Meta+K Control+K"
  class={`min-h-[44px] w-full min-w-0 justify-start gap-2 bg-inset px-3 text-left text-base font-normal text-quiet md:text-sm ${className}`}
  onclick={() => void openPalette()} onkeydown={typed}>
  <Search class="h-4 w-4 shrink-0" aria-hidden="true" />
  <span class="min-w-0 flex-1 truncate">Search tasks, chats, documents…</span>
  <kbd class="hidden shrink-0 rounded-md border border-control-border px-1.5 py-0.5 font-sans text-xs text-muted md:inline">{shortcut}</kbd>
</Button>
