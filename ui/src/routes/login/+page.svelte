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
  import { auth } from '$lib/stores/auth';
  import { loadSsoMethod, safeReturnPath, ssoErrorMessage, ssoLoginUrl } from '$lib/auth/sso';
  import { isCancellation } from '$lib/document-coordination';
  import type { SsoMethod } from '$lib/types/api';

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
  let sso: SsoMethod | null = null;
  let leaving = false;

  function returnTarget(): string {
    return safeReturnPath($page.url.searchParams.get('returnTo'));
  }

  onMount(() => {
    void (async () => {
      // Asked beside the session check, so the form appears once, with or without the provider's button.
      const ssoMethod = loadSsoMethod();
      try {
        await auth.bootstrap();
        // The server returned here from the provider: the session it created becomes this profile's login.
        if (auth.getSnapshot().status !== 'authenticated' && $page.url.searchParams.get('sso') === 'complete') {
          await auth.completeSso();
        }
        if (auth.getSnapshot().status === 'authenticated') {
          await goto(returnTarget(), { replaceState: true });
        } else {
          error = ssoErrorMessage($page.url.searchParams.get('sso_error')) ?? '';
        }
      } catch (caughtError) {
        if (!isCancellation(caughtError)) error = caughtError instanceof Error ? caughtError.message : 'Unable to verify your session.';
      } finally {
        sso = await ssoMethod;
        bootstrapping = false;
      }
    })();
    // Back from the provider can restore this page as it was left.
    const restored = (event: PageTransitionEvent) => { if (event.persisted) leaving = false; };
    window.addEventListener('pageshow', restored);
    return () => window.removeEventListener('pageshow', restored);
  });

  function startSso(): void {
    if (!sso) return;
    leaving = true;
    window.location.assign(ssoLoginUrl(sso, returnTarget()));
  }

  async function handleSubmit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    error = '';
    submitting = true;

    try {
      const challenge = await auth.login(email, password);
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
    <LoadingState label="Loading workspace" description="Restoring your Cognis session and preparing the UI shell." />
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

        <Button class="w-full justify-center" type="submit" disabled={submitting || leaving}>
          {submitting ? 'Signing in…' : 'Sign in'}
        </Button>
      </form>
      {#if sso}
        <div class="flex items-center gap-3 text-xs text-muted" aria-hidden="true">
          <span class="h-px flex-1 bg-separator/60"></span>
          <span>or</span>
          <span class="h-px flex-1 bg-separator/60"></span>
        </div>
        <Button class="w-full justify-center" variant="secondary" onclick={startSso} disabled={submitting || leaving}>
          {leaving ? 'Opening sign-in…' : `Continue with ${sso.display_name}`}
        </Button>
      {/if}
      {/if}
    </div>
  </Card>
  {/if}
</div>
