<script lang="ts">
  import { onMount } from 'svelte';

  import { api, asApiError } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import type { ShortHandleCheck } from '$lib/types/api';

  /** Whether the saved short handle leads to the person, and what its domain must serve if not. */
  let { handle }: { handle: string } = $props();

  let check = $state<ShortHandleCheck | null>(null);
  let error = $state('');
  let busy = $state(false);

  const domain = $derived(handle.slice(handle.lastIndexOf('@') + 1));
  const message = $derived.by((): string => {
    switch (check?.state) {
      case 'works':
        return 'Works. People on other servers find you by this name.';
      case 'hidden':
        return 'Let people on other servers find you first. Then this name can be checked.';
      case 'not_found':
        return `Point ${domain} to you to use this name.`;
      case 'elsewhere':
        return `${domain} points to ${check.points_to}, not to you.`;
      case 'unreachable':
        return `${domain} did not answer.`;
      case 'not_allowed':
        return `This server may not connect to ${domain}. Your administrator can allow it.`;
      default:
        return '';
    }
  });
  const needsSetup = $derived(check?.state === 'not_found' || check?.state === 'elsewhere' || check?.state === 'unreachable');

  async function run(): Promise<void> {
    busy = true;
    error = '';
    try {
      check = await api.auth.checkShortHandle();
    } catch (caught) {
      error = asApiError(caught).message;
    } finally {
      busy = false;
    }
  }

  onMount(run);
</script>

<div class="space-y-2 text-sm" data-testid="short-handle-status">
  <p role="status" class="[overflow-wrap:anywhere] {!busy && check?.state === 'works' ? 'text-success' : 'text-secondary'}">
    {busy ? `Checking ${domain}…` : message}
  </p>
  {#if error}<p role="alert" class="text-danger">Could not check {domain}: {error}</p>{/if}
  {#if check && needsSetup}
    <details>
      <summary class="flex min-h-11 cursor-pointer items-center text-accent">What {domain} must serve</summary>
      <div class="space-y-2 rounded-xl border border-separator p-3 text-secondary">
        <p>Answer requests to this address with the text below, without a redirect:</p>
        <code class="block text-xs text-foreground [overflow-wrap:anywhere]">{check.url}</code>
        <pre class="whitespace-pre-wrap rounded-lg bg-inset p-3 text-xs text-foreground [overflow-wrap:anywhere]">{JSON.stringify(check.answer, null, 2)}</pre>
        {#if check.forward_to}
          <p>Or forward them to:</p>
          <code class="block text-xs text-foreground [overflow-wrap:anywhere]">{check.forward_to}</code>
        {/if}
      </div>
    </details>
  {/if}
  {#if error || (check && check.state !== 'works')}
    <Button variant="secondary" size="sm" disabled={busy} onclick={() => void run()}>Check again</Button>
  {/if}
</div>
