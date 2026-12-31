<script lang="ts">
  import { goto } from '$app/navigation';
  import { onMount } from 'svelte';

  import { api, asApiError } from '$lib/api/client';
  import CognisLogo from '$lib/components/CognisLogo.svelte';
  import LoadingState from '$lib/components/LoadingState.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import { isCancellation } from '$lib/document-coordination';
  import { auth } from '$lib/stores/auth';
  import type { LoginConsent } from '$lib/types/api';

  /** Another instance asks who the person in this browser is (docs/specs/08-federation.md, section 16.2). */
  let consent = $state<LoginConsent | null>(null);
  let error = $state('');
  let busy = $state(false);
  // Inside another page, that page could place these buttons under something else.
  let framed = $state(false);

  async function load(): Promise<void> {
    error = '';
    try {
      await auth.bootstrap();
      if (auth.getSnapshot().status === 'authenticated') consent = await api.auth.loginConsent();
    } catch (caught) {
      if (!isCancellation(caught)) error = asApiError(caught).message;
    }
    // Nobody is signed in here yet. The question waits.
    if (auth.getSnapshot().status === 'anonymous') await signIn();
  }

  async function signIn(): Promise<void> {
    await goto('/login?returnTo=%2Fhome-login', { replaceState: true });
  }

  async function answer(approved: boolean): Promise<void> {
    if (busy || !consent) return;
    busy = true;
    error = '';
    try {
      const { request_id, account, handle } = consent;
      const { redirect_to } = await api.auth.answerLoginConsent({ request_id, account, handle, approved });
      // The address holds the code for the other instance, and this page has nothing to come back to.
      window.location.replace(redirect_to);
    } catch (caught) {
      busy = false;
      if (isCancellation(caught)) return;
      consent = null;
      error = asApiError(caught).message;
    }
  }

  async function changeAccount(): Promise<void> {
    busy = true;
    await auth.logout();
    await signIn();
  }

  onMount(() => {
    framed = window.top !== window;
    if (!framed) void load();
  });
</script>

<svelte:head>
  <title>Sign in to another Cognis · Cognis</title>
</svelte:head>

<div class="app-fullscreen-safe app-fullscreen-safe--compact flex items-center justify-center overflow-y-auto">
  {#if framed}
    <p class="p-6 text-sm text-secondary">Open this page in a window of its own.</p>
  {:else if consent}
    <Card class="w-full max-w-sm p-8 sm:p-10">
      <div class="space-y-6">
        <div class="space-y-3 text-center">
          <CognisLogo class="mx-auto h-16 w-16" />
          <h1 class="text-2xl font-semibold text-strong">Sign in to <bdi class="[overflow-wrap:anywhere]">{consent.instance}</bdi>?</h1>
        </div>
        <div class="space-y-3 text-sm text-secondary">
          {#if consent.handle}
            <p>That Cognis gets to know that you are <bdi class="font-medium text-foreground [overflow-wrap:anywhere]">{consent.handle}</bdi>.</p>
          {:else}
            <p>That Cognis gets to know your username here. You get one now, and it can no longer change.</p>
          {/if}
          <p>Continue only if you just chose to sign in there.</p>
        </div>
        <div class="space-y-2">
          <Button class="w-full justify-center" disabled={busy} onclick={() => answer(true)}>Continue</Button>
          <Button class="w-full justify-center" variant="secondary" disabled={busy} onclick={() => answer(false)}>Cancel</Button>
        </div>
        <p class="text-center text-xs text-muted">
          Signed in here as <span class="[overflow-wrap:anywhere]">{consent.account}</span>.
          <Button variant="link" size="inline" class="text-xs" disabled={busy} onclick={changeAccount}>Use another account</Button>
        </p>
      </div>
    </Card>
  {:else if error}
    <Card class="w-full max-w-sm p-8 sm:p-10">
      <div class="space-y-6 text-center">
        <CognisLogo class="mx-auto h-16 w-16" />
        <p role="alert" class="text-sm text-foreground [overflow-wrap:anywhere]">{error}</p>
        <Button class="w-full justify-center" variant="secondary" onclick={() => goto('/', { replaceState: true })}>Open your workspace</Button>
      </div>
    </Card>
  {:else}
    <LoadingState label="Signing in" description="Checking which Cognis asks." />
  {/if}
</div>
