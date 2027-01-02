<script lang="ts">
  import { api, asApiError } from '$lib/api/client';
  import AuthorizationLink from '$lib/components/oauth/AuthorizationLink.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import { addToast } from '$lib/stores/toasts';
  import type { LLMProviderOAuthStatus } from '$lib/types/api';

  /**
   * Sign in with Claude for a Claude Code provider. Cognis creates a one-year token like
   * `claude setup-token`, which may also read the account's usage, and stores it as the
   * provider's credential.
   */
  let { providerId, readOnly = false, onchange }: {
    /** Empty until the provider is saved. */
    providerId: string;
    readOnly?: boolean;
    /** The provider's token changed. */
    onchange?: () => void;
  } = $props();

  let status = $state<LLMProviderOAuthStatus | null>(null);
  let code = $state('');
  let busy = $state(false);
  let readGeneration = 0;

  const phase = $derived(
    !providerId ? 'unsaved'
      : status === null ? 'loading'
      : status.status === 'pending' && status.authorization_url ? 'waiting_for_code'
      : status.status === 'authorized' ? 'signed_in'
      : status.status === 'token_expired' ? 'token_expired'
      : 'signed_out'
  );
  const expiry = $derived(
    status?.token_expires_at
      ? new Date(status.token_expires_at * 1000).toLocaleDateString(undefined, { dateStyle: 'long' })
      : null
  );

  /**
   * Run a request for the current provider. Its answer is dropped when the provider changed or a
   * newer request started meanwhile, so one provider's sign-in never shows on another.
   */
  async function request(
    send: (id: string) => Promise<LLMProviderOAuthStatus>,
    failure: string,
    after?: () => void
  ): Promise<void> {
    const id = providerId;
    const generation = ++readGeneration;
    busy = true;
    try {
      const next = await send(id);
      if (generation !== readGeneration) return;
      status = next;
      code = '';
      after?.();
    } catch (caught) {
      if (generation === readGeneration) addToast(asApiError(caught).message, 'error', 6_000, failure);
    } finally {
      if (generation === readGeneration) busy = false;
    }
  }

  $effect(() => {
    const id = providerId;
    readGeneration += 1;
    status = null;
    code = '';
    busy = false;
    if (id) void request((current) => api.llmProviders.anthropicOAuthStatus(current), 'Unable to read the Claude sign-in');
  });

  function start(): Promise<void> {
    return request((id) => api.llmProviders.startAnthropicOAuth(id), 'Unable to start the Claude sign-in');
  }

  function finish(): Promise<void> {
    const entered = code.trim();
    return request(
      (id) => api.llmProviders.completeAnthropicOAuth(id, entered),
      'Unable to finish the Claude sign-in',
      () => onchange?.()
    );
  }

  async function signOut(): Promise<void> {
    const id = providerId;
    const generation = ++readGeneration;
    busy = true;
    try {
      await api.llmProviders.clearAnthropicOAuth(id);
    } catch (caught) {
      if (generation === readGeneration) {
        addToast(asApiError(caught).message, 'error', 6_000, 'Unable to sign out');
        busy = false;
      }
      return;
    }
    onchange?.();
    if (generation !== readGeneration) return;
    // The token is gone; a failed status read must not leave "Signed in" on screen.
    if (status) status = { ...status, status: 'not_started', authorization_url: null, token_expires_at: null };
    await request((current) => api.llmProviders.anthropicOAuthStatus(current), 'Unable to read the Claude sign-in');
  }
</script>

<div class="space-y-3 text-sm" data-testid="claude-code-sign-in" aria-live="polite">
  {#if phase === 'unsaved'}
    <p class="text-secondary">Save the provider, then sign in with Claude.</p>
  {:else if phase === 'loading'}
    <p class="text-muted">Checking the sign-in…</p>
  {:else if phase === 'waiting_for_code'}
    <p class="text-secondary">Sign in on the Claude page, then paste the code it shows.</p>
    <AuthorizationLink url={status?.authorization_url ?? ''} label="Open Claude sign-in" />
    <label class="block space-y-2 font-medium text-foreground">
      <span>Code from Claude</span>
      <Input bind:value={code} placeholder="code#state" autocomplete="off" disabled={readOnly} />
    </label>
    <div class="flex flex-wrap gap-2">
      <Button variant="secondary" size="sm" onclick={() => void finish()} disabled={busy || readOnly || !code.trim()}>Finish sign-in</Button>
      <Button variant="ghost" size="sm" onclick={() => void start()} disabled={busy || readOnly}>Start over</Button>
    </div>
  {:else if phase === 'signed_in' || phase === 'token_expired'}
    {#if phase === 'signed_in'}
      <p class="text-foreground">Signed in with Claude.{expiry ? ` The token works until ${expiry}.` : ''}</p>
    {:else}
      <p class="text-danger" role="alert">The token {expiry ? `expired on ${expiry}` : 'expired'}. Sign in again.</p>
    {/if}
    <div class="flex flex-wrap gap-2">
      <Button variant="secondary" size="sm" onclick={() => void start()} disabled={busy || readOnly}>Sign in again</Button>
      <Button variant="danger" size="sm" onclick={() => void signOut()} disabled={busy || readOnly}>Sign out</Button>
    </div>
  {:else}
    <div>
      <Button variant="secondary" size="sm" onclick={() => void start()} disabled={busy || readOnly}>Sign in with Claude</Button>
    </div>
  {/if}
</div>
