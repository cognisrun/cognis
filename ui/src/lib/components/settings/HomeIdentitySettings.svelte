<script lang="ts">
  import { goto } from '$app/navigation';
  import { onMount, tick } from 'svelte';

  import { api, asApiError } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import { ensureFederationState } from '$lib/federation';
  import { homeLoginAvailable, takeHomeOutcome } from '$lib/home-login';
  import { auth } from '$lib/stores/auth';
  import { confirmAction } from '$lib/stores/confirm';
  import { workspaceHealth } from '$lib/system';

  /**
   * The account on another Cognis that the person may sign in with here
   * (docs/specs/08-federation.md, section 16.2). Once linked it is shown wherever they are.
   */
  let identity = $state<string | null>(null);
  // Until then nobody knows whether there is something to link.
  let loaded = $state(false);
  let form = $state<{ home: string; password: string; code: string } | null>(null);
  let busy = $state(false);
  let error = $state('');
  let notice = $state('');
  let section = $state<HTMLElement | null>(null);

  const accepted = $derived(!!$workspaceHealth.health?.federation?.home_login_origin);
  const visible = $derived(!!identity || !!error || !!notice || (loaded && $homeLoginAvailable));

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
      const { authorization_url } = await api.auth.startHomeLink({
        home: form.home.trim(), current_password: form.password, code: form.code.trim() || null
      });
      form = null;
      window.location.assign(authorization_url);
    });
  }

  async function unlink(): Promise<void> {
    const confirmed = await confirmAction({
      title: 'Unlink your home Cognis?',
      message: `You will sign in with your password instead of ${identity}. This signs you out everywhere, here too.`,
      confirmLabel: 'Unlink'
    });
    if (!confirmed) return;
    await run(async () => {
      await api.auth.updateProfile({ home_identity: null });
      await auth.logout();
      await goto('/login');
    });
  }

  onMount(() => {
    ensureFederationState();
    const outcome = takeHomeOutcome();
    void run(async () => {
      if (outcome === 'return') {
        notice = 'Asking your home Cognis who you are.';
        void reveal();
        try {
          identity = (await api.auth.finishHomeLink()).home_identity;
          notice = 'Linked. You can sign in here with it from now on.';
        } catch (reason) {
          // Another window may have linked one meanwhile. The reason matters more than that.
          identity = await api.auth.me().then(me => me.home_identity, () => null);
          throw reason;
        } finally {
          loaded = true;
        }
        return;
      }
      identity = (await api.auth.me()).home_identity;
      loaded = true;
      if (outcome) error = 'You cancelled on your home Cognis, so nothing was linked.';
    }).then(() => { if (outcome) void reveal(); });
  });
</script>

<section bind:this={section} aria-labelledby="home-identity-title" hidden={!visible} class="space-y-4 border-t border-separator pt-5">
  <div>
    <h3 id="home-identity-title" class="font-semibold text-strong">Home Cognis</h3>
    <p class="mt-1 text-sm text-muted">
      {#if !identity}
        If you have an account on another Cognis too, you can sign in here with it.
      {:else if accepted}
        You can sign in here with this account instead of your password.
      {:else}
        Signing in with this account is turned off here at the moment.
      {/if}
    </p>
  </div>

  {#if identity}
    <div class="flex flex-wrap items-center justify-between gap-3">
      <p class="min-w-0 font-medium text-foreground [overflow-wrap:anywhere]"><bdi>{identity}</bdi></p>
      <Button variant="danger" disabled={busy} onclick={unlink}>Unlink</Button>
    </div>
  {:else if form}
    <form class="max-w-xl space-y-4" aria-label="Link your home Cognis" onsubmit={(event) => { event.preventDefault(); void start(); }}>
      <label class="block space-y-2 text-sm font-medium text-foreground">
        <span>Your handle there</span>
        <Input bind:value={form.home} disabled={busy} maxlength={400} placeholder="@name@cognis.example.org"
          autocomplete="off" autocapitalize="none" autocorrect="off" spellcheck="false" />
      </label>
      <label class="block space-y-2 text-sm font-medium text-foreground">
        <span>Your current password here</span>
        <Input bind:value={form.password} disabled={busy} type="password" autocomplete="current-password" />
      </label>
      <label class="block space-y-2 text-sm font-medium text-foreground">
        <span>Authentication or recovery code, if you use one here</span>
        <Input bind:value={form.code} disabled={busy} autocomplete="one-time-code" />
      </label>
      <div class="flex flex-wrap gap-2">
        <Button type="submit" disabled={busy || !form.home.trim() || !form.password}>Continue</Button>
        <Button variant="secondary" disabled={busy} onclick={() => { form = null; error = ''; }}>Cancel</Button>
      </div>
    </form>
  {:else if loaded && $homeLoginAvailable}
    <Button variant="secondary" disabled={busy} onclick={() => { form = { home: '', password: '', code: '' }; error = ''; }}>Link your home Cognis</Button>
  {/if}

  {#if error}<p role="alert" class="text-sm text-danger">{error}</p>{/if}
  {#if notice}<p role="status" class="text-sm text-secondary">{notice}</p>{/if}
</section>
