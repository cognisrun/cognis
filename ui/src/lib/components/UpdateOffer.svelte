<script lang="ts">
  /**
   * "Update ready · Reload": a small capsule over windows and sheets once a new build has waited for a while
   * (stores/pwa.ts). It stays just above the dock and the composer, so it covers content that scrolls and no
   * control. Reload applies the update at once and comes back to the same page, windows and drafts; × puts
   * it away for a few hours. Text that only this page has is named first and goes only when the person says so.
   */
  import X from 'lucide-svelte/icons/x';
  import Button from '$lib/components/ui/Button.svelte';
  import { applyUpdateNow, snoozeUpdateOffer, updateOffered } from '$lib/stores/pwa';
  import { toastStore } from '$lib/stores/toasts';

  let phase = $state<'ready' | 'unsaved' | 'updating' | 'failed'>('ready');
  $effect(() => { if (!$updateOffered && phase !== 'updating') phase = 'ready'; });
  const TEXT = { ready: 'Update ready', unsaved: 'Unsaved text would be lost', updating: 'Updating…', failed: 'Update did not finish' };
  const ACTION = { ready: 'Reload', unsaved: 'Reload anyway', updating: 'Reload', failed: 'Try again' };
  // A toast says something new; the offer has time.
  const covered = $derived($toastStore.some((toast) => toast.bar));
  const shown = $derived(($updateOffered || phase === 'updating') && !covered);

  let capsule = $state<HTMLElement>();
  let bottom = $state<number | null>(null);
  /** The space the controls at the screen's bottom edge take below the capsule. */
  function clearControls() {
    if (!capsule) return;
    const own = capsule.getBoundingClientRect();
    let top = innerHeight;
    for (const control of document.querySelectorAll('[data-testid="phone-dock-bar"], [data-testid="workspace-dock"], .chat-composer-input')) {
      const box = control.getBoundingClientRect();
      if (box.width && box.bottom > innerHeight - 200 && box.top < innerHeight && box.left < own.right && box.right > own.left) top = Math.min(top, box.top);
    }
    bottom = top < innerHeight ? innerHeight - top + 14 : null;
  }
  // Pages, sheets and the keyboard move those controls without telling anyone.
  $effect(() => {
    if (!shown || !capsule) return;
    clearControls();
    const timer = window.setInterval(clearControls, 500);
    return () => window.clearInterval(timer);
  });

  async function reload() {
    const anyway = phase === 'unsaved';
    phase = 'updating';
    const outcome = await applyUpdateNow(anyway);
    if (outcome !== 'leaving') phase = outcome;
  }
</script>

{#if shown}
  <div class="app-floating-bottom-overlay update-offer" data-testid="update-offer" style:bottom={bottom === null ? null : `${bottom}px`}>
    <!-- A press here is not a press outside an open panel: closing it would drop what was typed there. -->
    <!-- svelte-ignore a11y_no_static_element_interactions -->
    <div bind:this={capsule} class="capsule" onpointerdown={(event) => event.stopPropagation()}>
      <p role="status">{TEXT[phase]}</p>
      <Button variant="ghost" size="sm" class="update-offer-action" disabled={phase === 'updating'} onclick={() => void reload()}>{ACTION[phase]}</Button>
      <Button variant="ghost" size="icon" class="update-offer-close" aria-label="Not now" title="Not now" disabled={phase === 'updating'}
        onclick={snoozeUpdateOffer}><X size={15} aria-hidden="true" /></Button>
    </div>
  </div>
{/if}

<style>
  .update-offer { z-index: 2147483200; display: flex; justify-content: center; pointer-events: none; }
  .capsule {
    display: flex; align-items: center; gap: .125rem; max-width: 100%; padding-left: 1rem; border-radius: 999px; pointer-events: auto;
    background: rgb(var(--color-elevated)); color: rgb(var(--color-foreground)); box-shadow: var(--shadow-overlay); font-size: .875rem;
    animation: update-offer-in 180ms ease-out;
  }
  p { margin: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .capsule :global(.update-offer-action) { flex: none; min-height: 36px; color: rgb(var(--color-accent)); font-weight: 600; }
  .capsule :global(.update-offer-close) { flex: none; width: 36px; height: 36px; border-radius: 999px; color: rgb(var(--color-secondary)); }
  @media (min-width: 640px) { .update-offer { justify-content: flex-end; } }
  @media (pointer: coarse) {
    .capsule :global(.update-offer-action) { min-height: 44px; }
    .capsule :global(.update-offer-close) { width: 44px; height: 44px; }
  }
  @keyframes update-offer-in { from { opacity: 0; transform: translateY(.375rem); } }
  @media (prefers-reduced-motion: reduce) { .capsule { animation: none; } }
</style>
