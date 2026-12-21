<script lang="ts">
  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';

  type ReloadResult = 'leaving' | 'draft' | 'stayed';

  let { error, onRetry }: { error: unknown; onRetry: () => void } = $props();

  let reloading = $state(false);
  let draftUnsaved = $state(false);
  let status = $state('');
  // The script error's own name and message tell what broke; they hold no page or message content.
  const reference = $derived(error instanceof Error
    ? `${error.name}: ${error.message}`.slice(0, 240)
    : 'Unknown error');

  async function reload(): Promise<void> {
    reloading = true;
    status = '';
    if (draftUnsaved) {
      window.location.reload();
      return;
    }
    // app.html defines and owns reloading: it saves composer drafts first and works without app chunks.
    const { __cognisReloadApp: reloadApp } = window as Window & { __cognisReloadApp?: () => Promise<ReloadResult> };
    const result = await reloadApp!();
    if (result === 'leaving') return;
    draftUnsaved = result === 'draft';
    status = draftUnsaved
      ? 'An unsent draft could not be saved. Try again to get back to it, or reload without it.'
      : 'Reload did not complete. Try again.';
    reloading = false;
  }
</script>

<div class="app-fullscreen-safe flex items-center justify-center overflow-y-auto" role="alert" data-testid="app-render-failure">
  <Card class="w-full max-w-md p-6">
    <h1 class="text-lg font-semibold text-strong">Cognis could not show this screen</h1>
    <p class="mt-2 text-sm text-secondary">Reload to continue.</p>
    <p class="mt-3 break-words font-mono text-xs text-muted">{reference}</p>
    <div class="mt-5 flex flex-wrap gap-2">
      <Button onclick={reload} disabled={reloading}>{draftUnsaved ? 'Reload without the draft' : 'Reload'}</Button>
      <Button variant="secondary" onclick={onRetry} disabled={reloading}>Try again</Button>
    </div>
    {#if status}<p class="mt-3 text-sm text-warning" role="status">{status}</p>{/if}
  </Card>
</div>
