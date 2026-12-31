<script lang="ts">
  import CognisLogo from '$lib/components/CognisLogo.svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/stores';
  import { onMount } from 'svelte';
  import QRCode from 'qrcode';

  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import LoadingState from '$lib/components/LoadingState.svelte';
  import { api } from '$lib/api/client';
  import {
    loadSsoProviders,
    nativeSsoSignIn,
    ssoOutcomeMessage,
    ssoRunsNatively,
    ssoStartUrl,
    takeSsoOutcome,
    type SsoOutcome
  } from '$lib/auth/sso';
  import { ensureFederationState } from '$lib/federation';
  import { homeLoginAvailable, takeHomeOutcome, type HomeOutcome } from '$lib/home-login';
  import { auth } from '$lib/stores/auth';
  import { isCancellation } from '$lib/document-coordination';
  import type { MfaChallengeResponse, SsoProvider } from '$lib/types/api';

  let bootstrapping = true;
  let email = '';
  let password = '';
  let error = '';
  let submitting = false;
  let challengeToken = '';
  let setupRequired = false;
  let setupSecret = '';
  let qrDataUrl = '';
  let code = '';
  let recoveryCodes: string[] = [];
  // The form for the home Cognis takes the place of the password form.
  let withHome = false;
  let home = '';
  let returning = false;
  // Identity providers people can sign in with here.
  let providers: SsoProvider[] = [];

  function returnTarget(): string {
    const target = $page.url.searchParams.get('returnTo');
    return target && target.startsWith('/') ? target : '/';
  }

  onMount(() => {
    ensureFederationState();
    const outcome = takeHomeOutcome();
    const ssoOutcome = takeSsoOutcome();
    returning = outcome === 'return' || ssoOutcome?.outcome === 'return';
    const providersLoaded = loadSsoProviders().then((list) => { providers = list; });
    void (async () => {
      try {
        await auth.bootstrap();
        if (auth.getSnapshot().status === 'authenticated') {
          await goto(returnTarget(), { replaceState: true });
        } else if (outcome) {
          await comeBackFromHome(outcome);
        } else if (ssoOutcome) {
          await providersLoaded;
          await comeBackFromProvider(ssoOutcome);
        }
      } catch (caughtError) {
        if (!isCancellation(caughtError)) error = caughtError instanceof Error ? caughtError.message : 'Unable to verify your session.';
      } finally {
        bootstrapping = false;
      }
    })();
  });

  async function handleSubmit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    await signIn(() => auth.login(email, password));
  }

  /** Open the workspace, or ask for the second factor first. */
  async function signIn(firstFactor: () => Promise<MfaChallengeResponse | null>): Promise<void> {
    error = '';
    submitting = true;

    try {
      const challenge = await firstFactor();
      if (!challenge) {
        await goto(returnTarget(), { replaceState: true });
        return;
      }
      challengeToken = challenge.challenge_token;
      setupRequired = challenge.status === 'mfa_setup_required';
      if (setupRequired) {
        const setup = await auth.startMfaSetup(challengeToken);
        setupSecret = setup.secret;
        qrDataUrl = await QRCode.toDataURL(setup.provisioning_uri, {
          width: 220,
          margin: 1,
          color: { dark: '#0f172a', light: '#ffffff' }
        });
      }
    } catch (caughtError) {
      // Another window changed the sign-in meanwhile: nothing failed here.
      if (!isCancellation(caughtError)) error = caughtError instanceof Error ? caughtError.message : 'Unable to log in.';
    } finally {
      submitting = false;
    }
  }

  async function openHome(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    error = '';
    submitting = true;
    try {
      const { authorization_url } = await api.auth.startHomeLogin({ home, return_to: returnTarget() });
      window.location.assign(authorization_url);
    } catch (caughtError) {
      error = caughtError instanceof Error ? caughtError.message : 'Unable to open your home Cognis.';
    } finally {
      submitting = false;
    }
  }

  async function comeBackFromHome(outcome: HomeOutcome): Promise<void> {
    withHome = true;
    if (outcome === 'return') {
      await signIn(() => auth.finishHomeLogin());
    } else {
      error = outcome === 'cancelled'
        ? 'You cancelled the sign-in on your home Cognis.'
        : 'This sign-in has ended, or it began in another browser. Start again.';
    }
  }

  async function comeBackFromProvider(outcome: SsoOutcome): Promise<void> {
    if (outcome.outcome === 'return') {
      await signIn(() => auth.finishSso());
      return;
    }
    const provider = providers.find((item) => item.id === outcome.provider);
    error = ssoOutcomeMessage(outcome, provider?.name ?? null);
  }

  /** Sign in with an identity provider: the browser leaves for it, the Mac app opens its own session. */
  async function continueWith(provider: SsoProvider): Promise<void> {
    if (ssoRunsNatively()) {
      await signIn(async () => auth.finishSso(await nativeSsoSignIn(provider.id)));
      return;
    }
    error = '';
    submitting = true;
    window.location.assign(ssoStartUrl(provider.id, returnTarget()));
  }

  function choose(way: 'password' | 'home'): void {
    withHome = way === 'home';
    error = '';
  }

  async function handleMfaSubmit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    error = '';
    submitting = true;
    try {
      const completed = await auth.completeMfa(challengeToken, code, setupRequired);
      recoveryCodes = completed.recovery_codes ?? [];
      if (recoveryCodes.length === 0) {
        await goto(returnTarget(), { replaceState: true });
      }
    } catch (caughtError) {
      if (!isCancellation(caughtError)) error = caughtError instanceof Error ? caughtError.message : 'Unable to verify the code.';
    } finally {
      submitting = false;
    }
  }

  async function finishRecoveryAcknowledgement(): Promise<void> {
    recoveryCodes = [];
    await goto(returnTarget(), { replaceState: true });
  }
</script>

<svelte:head>
  <title>Sign In · Cognis</title>
</svelte:head>

<div class="app-fullscreen-safe app-fullscreen-safe--compact flex items-center justify-center overflow-y-auto">
  {#if bootstrapping}
    {#if returning}
      <LoadingState label="Signing in" description="Confirming who you are." />
    {:else}
      <LoadingState label="Loading workspace" description="Restoring your Cognis session and preparing the UI shell." />
    {/if}
  {:else}
  <Card class="w-full max-w-sm p-8 sm:p-10">
    <div class="space-y-6">
      <div class="space-y-3 text-center">
        <CognisLogo class="mx-auto h-16 w-16" />
        <h1 class="text-2xl font-semibold text-strong">Cognis</h1>
        <p class="text-sm text-muted">User sign-in</p>
      </div>

      {#if recoveryCodes.length > 0}
        <div class="space-y-4">
          <div>
            <h2 class="font-semibold text-strong">Save your recovery codes</h2>
            <p class="mt-1 text-sm text-muted">Each code works once. Store them securely.</p>
          </div>
          <pre class="rounded-2xl border border-control-border bg-canvas p-4 text-sm text-foreground">{recoveryCodes.join('\n')}</pre>
          <Button class="w-full justify-center" onclick={finishRecoveryAcknowledgement}>I saved these codes</Button>
        </div>
      {:else if challengeToken}
        <form class="space-y-5" onsubmit={handleMfaSubmit} novalidate>
          {#if setupRequired}
            <div class="space-y-3 text-center">
              <p class="text-sm text-secondary">Scan this code with your authenticator app.</p>
              {#if qrDataUrl}<img class="mx-auto rounded-xl bg-white p-2" src={qrDataUrl} alt="TOTP setup QR code" />{/if}
              <p class="break-all font-mono text-xs text-muted">{setupSecret}</p>
            </div>
          {:else}
            <p class="text-sm text-secondary">Enter your authenticator code or a recovery code.</p>
          {/if}
          <label class="block space-y-2 text-sm font-medium text-foreground">
            <span>Authentication code</span>
            <Input bind:value={code} name="code" autocomplete="one-time-code" inputmode="numeric" placeholder="123456" />
          </label>
          {#if error}
            <p class="rounded-2xl border border-danger-border bg-danger-subtle px-4 py-3 text-sm text-danger">{error}</p>
          {/if}
          <Button class="w-full justify-center" type="submit" disabled={submitting}>
            {submitting ? 'Verifying…' : setupRequired ? 'Enable and sign in' : 'Verify'}
          </Button>
        </form>
      {:else if withHome}
        <form class="space-y-5" onsubmit={openHome} novalidate>
          <div class="space-y-2">
            <label class="block text-sm font-medium text-foreground" for="home-cognis">Your home Cognis</label>
            <Input id="home-cognis" name="home-cognis" bind:value={home} disabled={submitting} maxlength={400} placeholder="@name@cognis.example.org"
              autocapitalize="none" autocorrect="off" spellcheck="false" inputmode="email" aria-describedby="home-cognis-help" />
            <p id="home-cognis-help" class="text-xs text-muted">Your handle there, or its address.</p>
          </div>
          {#if error}
            <p role="alert" class="rounded-2xl border border-danger-border bg-danger-subtle px-4 py-3 text-sm text-danger">{error}</p>
          {/if}
          <div class="space-y-2">
            <Button class="w-full justify-center" type="submit" disabled={submitting || !home.trim()}>Continue</Button>
            <Button class="w-full justify-center" variant="secondary" onclick={() => choose('password')}>Use your password</Button>
          </div>
        </form>
      {:else}
      <form class="space-y-5" onsubmit={handleSubmit} novalidate>
        <label class="block space-y-2 text-sm font-medium text-foreground">
          <span>Email</span>
          <Input bind:value={email} name="email" type="email" autocomplete="username" placeholder="admin@example.com" />
        </label>

        <label class="block space-y-2 text-sm font-medium text-foreground">
          <span>Password</span>
          <Input bind:value={password} name="password" type="password" autocomplete="current-password" placeholder="••••••••" />
        </label>

        {#if error}
          <p class="rounded-2xl border border-danger-border bg-danger-subtle px-4 py-3 text-sm text-danger">
            {error}
          </p>
        {/if}

        <div class="space-y-2">
          <Button class="w-full justify-center" type="submit" disabled={submitting}>
            {submitting ? 'Signing in…' : 'Sign in'}
          </Button>
          {#each providers as provider (provider.id)}
            <Button class="w-full justify-center" variant="secondary" disabled={submitting} onclick={() => continueWith(provider)}>Continue with {provider.name}</Button>
          {/each}
          {#if $homeLoginAvailable}
            <Button class="w-full justify-center" variant="secondary" disabled={submitting} onclick={() => choose('home')}>Sign in with your home Cognis</Button>
          {/if}
        </div>
      </form>
      {/if}
    </div>
  </Card>
  {/if}
</div>
