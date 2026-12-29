<script lang="ts">
  import { onDestroy } from 'svelte';
  import Check from 'lucide-svelte/icons/check';
  import Copy from 'lucide-svelte/icons/copy';
  import Share from 'lucide-svelte/icons/share';
  import { isRichPhoneViewport } from '$lib/stores/viewport';
  import Button from '../ui/Button.svelte';

  /** Copy plain text; a phone hands it to the system share sheet when it has one. */
  interface Props { text: string; cs?: boolean }
  let { text, cs = false }: Props = $props();

  const words = $derived(cs
    ? { copy: 'Kopírovat', share: 'Sdílet', copied: 'Zkopírováno', failed: 'Kopírování se nepodařilo. Označte text a zkopírujte ho ručně.' }
    : { copy: 'Copy', share: 'Share', copied: 'Copied', failed: 'Copying did not work. Select the text and copy it yourself.' });
  const shares = $derived($isRichPhoneViewport && typeof navigator.share === 'function');
  let phase = $state<'idle' | 'copied' | 'failed'>('idle');
  let timer: ReturnType<typeof setTimeout> | undefined;
  onDestroy(() => clearTimeout(timer));

  async function press() {
    clearTimeout(timer);
    phase = 'idle';
    if (shares) {
      try { await navigator.share({ text }); return; } catch (error) {
        // Closing the sheet is a choice; a share the device refuses falls back to copying.
        if (error instanceof DOMException && error.name === 'AbortError') return;
      }
    }
    try {
      await navigator.clipboard.writeText(text);
      phase = 'copied';
      timer = setTimeout(() => { phase = 'idle'; }, 2000);
    } catch { phase = 'failed'; }
  }
</script>

<span class="copy-text">
  <Button variant="secondary" size="sm" disabled={!text} onclick={press}>
    {#if phase === 'copied'}<Check size={16} aria-hidden="true" />{:else if shares}<Share size={16} aria-hidden="true" />{:else}<Copy size={16} aria-hidden="true" />{/if}
    <span class="word">{phase === 'copied' ? words.copied : shares ? words.share : words.copy}</span>
  </Button>
  <span class="sr-only" role="status">{phase === 'copied' ? words.copied : ''}</span>
  {#if phase === 'failed'}<span class="text-xs text-secondary" role="alert">{words.failed}</span>{/if}
</span>

<style>
  .copy-text { display: inline-flex; flex-wrap: wrap; align-items: center; gap: .5rem; }
  .word { margin-inline-start: .375rem; }
  @media (max-width: 639.98px), (pointer: coarse) { .copy-text :global(button) { min-height: 44px; } }
</style>
