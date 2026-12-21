<script lang="ts">
  import type { Snippet } from 'svelte';
  import { isCancellation } from '$lib/document-coordination';
  import { reportError } from '$lib/errors';
  import { auth, type AuthState } from '$lib/stores/auth';
  import AppRenderFailure from './AppRenderFailure.svelte';

  let { children }: { children: Snippet } = $props();

  // The account state a cancelled screen was last recreated for.
  let recreatedFor: AuthState | null = null;

  /**
   * A cancelled screen was made for an account, server or login that is no longer the verified
   * one. It is recreated for the current account state. Cancelled again under that same state, it
   * waits until the state changes instead of recreating itself in a loop.
   */
  function recreate(reset: () => void): void {
    const cancelledUnder = auth.getSnapshot();
    if (cancelledUnder !== recreatedFor) {
      recreatedFor = cancelledUnder;
      queueMicrotask(reset);
      return;
    }
    const stop = auth.subscribe((state) => {
      if (state === cancelledUnder) return;
      queueMicrotask(() => { stop(); reset(); });
    });
  }

  function screenError(error: unknown, reset: () => void): void {
    if (isCancellation(error)) recreate(reset);
    else reportError('Screen render failed', error);
  }
</script>

<!-- A screen that throws while it is created or updated is replaced by a recovery screen. Without
     the boundary, Svelte keeps whatever the failed update had not replaced: a frozen or empty app.
     A cancellation is not a failure: it shows nothing while the screen is recreated. -->
<svelte:boundary onerror={screenError}>
  {@render children()}
  {#snippet failed(error, reset)}
    {#if !isCancellation(error)}<AppRenderFailure {error} onRetry={reset} />{/if}
  {/snippet}
</svelte:boundary>
