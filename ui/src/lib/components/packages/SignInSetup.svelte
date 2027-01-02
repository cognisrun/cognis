<script lang="ts">
  import CopyTextButton from '$lib/components/rich/CopyTextButton.svelte';
  import type { PackageSignIn } from '$lib/types/api';

  /** What the person's own OAuth client needs for this instance: its type and where sign-in returns. */
  let { signIn }: { signIn: PackageSignIn } = $props();
</script>

<section class="space-y-2 rounded-xl bg-inset px-4 py-3 text-sm" aria-label="Your OAuth client" data-testid="sign-in-setup">
  {#if signIn.client_type === 'web'}
    <p class="text-foreground">Create a <strong>Web application</strong> client and add this address under <strong>Authorized redirect URIs</strong>:</p>
    <div class="flex min-w-0 flex-wrap items-center gap-2">
      <code class="min-w-0 flex-1 rounded-lg bg-canvas px-2 py-1.5 text-xs text-strong [overflow-wrap:anywhere]" data-testid="redirect-uri">{signIn.redirect_uri}</code>
      <CopyTextButton text={signIn.redirect_uri} />
    </div>
  {:else}
    <p class="text-foreground">Create a <strong>Desktop app</strong> client. After you sign in, copy the address of the page your browser lands on back into Cognis, or pick the computer you sign in on below.</p>
  {/if}
  <p class="text-secondary">The setup guide links to the page that creates the client. Save the client secret with <strong>New…</strong> next to its field.</p>
</section>
