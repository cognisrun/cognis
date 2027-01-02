<script lang="ts">
  /**
   * `/setup`: the first administrator account (from the one-time link), then Setup for whoever is
   * signed in. Setup is full screen, without the app's navigation.
   */
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';

  import { api } from '$lib/api/client';
  import { auth } from '$lib/stores/auth';
  import BootstrapAdmin from '$lib/components/setup/BootstrapAdmin.svelte';
  import SetupWizard from '$lib/components/setup/SetupWizard.svelte';
  import LoadingState from '$lib/components/LoadingState.svelte';

  let mode = $state<'loading' | 'bootstrap' | 'wizard'>('loading');

  async function signedIn(): Promise<void> {
    await auth.bootstrap();
    const state = auth.getSnapshot();
    if (state.status !== 'authenticated') await goto('/login?returnTo=%2Fsetup', { replaceState: true });
    else if (state.user?.role === 'viewer') await goto('/', { replaceState: true });
    else mode = 'wizard';
  }

  onMount(() => {
    if (page.url.searchParams.has('token')) { mode = 'bootstrap'; return; }
    void api.system.bootstrapStatus()
      .then((status) => status.setup_complete ? signedIn() : void (mode = 'bootstrap'))
      // Without a status the session decides; its own error handling covers an unreachable server.
      .catch(signedIn);
  });
</script>

<svelte:head><title>Setup · Cognis</title></svelte:head>

{#if mode === 'bootstrap'}
  <BootstrapAdmin onCreated={() => { mode = 'wizard'; }} />
{:else if mode === 'wizard'}
  <SetupWizard restart={page.url.searchParams.get('run') === '1'} />
{:else}
  <LoadingState label="Preparing setup" description="Checking your account." />
{/if}
