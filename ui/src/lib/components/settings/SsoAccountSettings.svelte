<script lang="ts">
  import { goto } from '$app/navigation';
  import { onMount, tick } from 'svelte';

  import { api, asApiError } from '$lib/api/client';
  import { loadSsoProviders, ssoOutcomeMessage, ssoRunsNatively, takeSsoOutcome } from '$lib/auth/sso';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import { auth } from '$lib/stores/auth';
  import { confirmAction } from '$lib/stores/confirm';
  import type { SsoIdentity, SsoProvider } from '$lib/types/api';

  /**
   * The accounts at identity providers that the person signs in with
   * (docs/specs/07-security-identity.md, Single sign-on). An account with a password links one here,
   * after the password and second factor; an account without one is linked by its verified email.
   */
  let { hasPassword = $bindable(true) }: { hasPassword?: boolean } = $props();

  let providers = $state<SsoProvider[]>([]);
  let identities = $state<SsoIdentity[]>([]);
  let loaded = $state(false);
  let form = $state<{ provider: SsoProvider; password: string; code: string } | null>(null);
  let busy = $state(false);
  let error = $state('');
  let notice = $state('');
  let section = $state<HTMLElement | null>(null);

  const linkable = $derived(providers.filter((provider) => !identities.some((item) => item.provider === provider.id)));
  const visible = $derived(identities.length > 0 || !!error || !!notice || (loaded && providers.length > 0));
  // The server keeps the only way into an account without a password.
  const usable = $derived(identities.filter((item) => item.available).length);

  async function run(action: () => Promise<void>): Promise<void> {
    busy = true;
    error = '';
    notice = '';
    try {
      await action();
    } catch (caught) {
      notice = '';
      error = asApiError(caught).message;
    } finally {
      busy = false;
    }
  }

  async function reveal(): Promise<void> {
    await tick();
    section?.scrollIntoView({ block: 'center' });
  }

  function start(): Promise<void> {
    return run(async () => {
      if (!form) return;
      const { authorization_url } = await api.auth.startSsoLink(form.provider.id, {
        current_password: form.password, code: form.code.trim() || null
      });
      form = null;
      window.location.assign(authorization_url);
    });
  }

  async function unlink(identity: SsoIdentity): Promise<void> {
    const confirmed = await confirmAction({
      title: `Unlink ${identity.provider_name}?`,
      message: `You will no longer sign in with ${identity.provider_name}. This signs you out everywhere, here too.`,
      confirmLabel: 'Unlink'
    });
    if (!confirmed) return;
    await run(async () => {
      await api.auth.unlinkSso(identity.provider);
      await auth.logout();
      await goto('/login');
    });
  }

  function providerName(id: string | null): string | null {
    return providers.find((provider) => provider.id === id)?.name ?? null;
  }

  onMount(() => {
    const outcome = takeSsoOutcome();
    // Without the profile the page keeps offering the password; the server decides anyway.
    void api.auth.me().then((profile) => { hasPassword = profile.has_password; }, () => {});
    void run(async () => {
      providers = await loadSsoProviders();
      if (outcome?.outcome !== 'return') {
        identities = await api.auth.ssoIdentities();
        loaded = true;
        if (outcome) {
          error = ssoOutcomeMessage(outcome, providerName(outcome.provider));
          void reveal();
        }
        return;
      }
      notice = `Asking ${providerName(outcome.provider) ?? 'the provider'} who you are.`;
      void reveal();
      try {
        identities = await api.auth.finishSsoLink();
      } catch (reason) {
        // Another window may have linked one meanwhile. The reason matters more than that.
        identities = await api.auth.ssoIdentities().catch(() => identities);
        throw reason;
      } finally {
        loaded = true;
      }
      notice = `Linked. You can sign in with ${providerName(outcome.provider) ?? 'it'} from now on.`;
    });
  });
</script>

<section bind:this={section} aria-labelledby="sso-title" hidden={!visible} class="space-y-4 border-t border-separator pt-5">
  <div>
    <h3 id="sso-title" class="font-semibold text-strong">Single sign-on</h3>
    <p class="mt-1 text-sm text-muted">
      {#if !hasPassword}
        Your account has no password. You sign in with these accounts.
      {:else if identities.length > 0}
        You can sign in with these accounts instead of your password.
      {:else}
        Link an account you have elsewhere and sign in with it instead of your password.
      {/if}
    </p>
  </div>

  {#if identities.length > 0}
    <ul class="divide-y divide-separator">
      {#each identities as identity (identity.provider)}
        <li class="flex flex-wrap items-center justify-between gap-3 py-2">
          <div class="min-w-0">
            <p class="font-medium text-foreground">{identity.provider_name}</p>
            <p class="text-sm text-muted [overflow-wrap:anywhere]">
              {#if identity.provider_email}<bdi>{identity.provider_email}</bdi>{/if}
              {#if !identity.available} · No longer offered here{/if}
            </p>
          </div>
          {#if hasPassword || usable > 1 || !identity.available}
            <Button variant="danger" disabled={busy} onclick={() => unlink(identity)}>Unlink</Button>
          {/if}
        </li>
      {/each}
    </ul>
  {/if}

  {#if form}
    <form class="max-w-xl space-y-4" aria-label={`Link ${form.provider.name}`} onsubmit={(event) => { event.preventDefault(); void start(); }}>
      <label class="block space-y-2 text-sm font-medium text-foreground">
        <span>Your current password</span>
        <Input bind:value={form.password} disabled={busy} type="password" autocomplete="current-password" />
      </label>
      <label class="block space-y-2 text-sm font-medium text-foreground">
        <span>Authentication or recovery code, if you use one</span>
        <Input bind:value={form.code} disabled={busy} autocomplete="one-time-code" />
      </label>
      <div class="flex flex-wrap gap-2">
        <Button type="submit" disabled={busy || !form.password}>Continue to {form.provider.name}</Button>
        <Button variant="secondary" disabled={busy} onclick={() => { form = null; error = ''; }}>Cancel</Button>
      </div>
    </form>
  {:else if loaded && hasPassword && linkable.length > 0}
    {#if ssoRunsNatively()}
      <p class="text-sm text-muted">To link another account, open Cognis in your browser.</p>
    {:else}
      <div class="flex flex-wrap gap-2">
        {#each linkable as provider (provider.id)}
          <Button variant="secondary" disabled={busy} onclick={() => { form = { provider, password: '', code: '' }; error = ''; }}>Link {provider.name}</Button>
        {/each}
      </div>
    {/if}
  {/if}

  {#if error}<p role="alert" class="text-sm text-danger">{error}</p>{/if}
  {#if notice}<p role="status" class="text-sm text-secondary">{notice}</p>{/if}
</section>
