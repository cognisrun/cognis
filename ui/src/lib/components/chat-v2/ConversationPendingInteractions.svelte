<script lang="ts">
  import CredentialRequestForm from '$lib/components/CredentialRequestForm.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import EscalationPrompt from '$lib/components/EscalationPrompt.svelte';
  import AuthorizationLink from '$lib/components/oauth/AuthorizationLink.svelte';
  import LoopbackCallbackForm from '$lib/components/oauth/LoopbackCallbackForm.svelte';
  import PendingRequestPanel from '$lib/components/PendingRequestPanel.svelte';
  import AttentionPanel from '$lib/components/task-cockpit/AttentionPanel.svelte';
  import { PendingInteractions } from '$lib/chat-v2/pending-interactions.svelte';
  import type {
    Escalation,
    GateDraft,
    GateDraftResponse,
    Notification,
    QuestionSetAnswer,
    QuestionSetQuestion,
  } from '$lib/types/api';

  /**
   * The requests waiting for the user. A host that owns a model (the
   * conversation controller) passes `pending`; a page without a controller
   * names a task or conversation and gets a model of its own. `belongs`
   * narrows what is shown (a transcript shows its displayed session lineage).
   */
  let {
    pending: shared = null,
    conversationId = null,
    taskId = null,
    notificationTypes = null,
    belongs = null,
    presentation = 'regular',
  } = $props<{
    pending?: PendingInteractions | null;
    conversationId?: string | null;
    taskId?: string | null;
    notificationTypes?: string[] | null;
    belongs?: ((item: Notification) => boolean) | null;
    presentation?: 'regular' | 'floating';
  }>();
  const floating = $derived(presentation === 'floating');
  const passiveClass = $derived(floating
    ? 'pointer-events-auto rounded-2xl border border-control-border bg-elevated px-4 py-3 text-xs text-muted shadow-2xl'
    : 'shrink-0 border-t border-separator px-4 py-3 text-xs text-muted');

  const model: PendingInteractions = $derived(shared ?? new PendingInteractions({ conversationId, taskId }));
  $effect(() => model.watch());
  const loading = $derived(model.loading);
  const error = $derived(model.error);
  let secondsNow = $state(Date.now());

  const SHOWN_TYPES = ['escalation', 'credential_request', 'gate', 'step_question', 'auth_challenge'];
  const createdAt = (item: Notification): number => (item.created_at ? Date.parse(item.created_at) : 0) || 0;
  /** Every request waiting for the user, oldest first; the model lists newest first, so ties keep the older one first. */
  const pending: Notification[] = $derived(
    model.items
      .filter((item: Notification) =>
        item.status === 'pending'
        && SHOWN_TYPES.includes(item.notification_type)
        && (!notificationTypes || notificationTypes.includes(item.notification_type))
        && (!belongs || belongs(item))
      )
      .reverse()
      .sort((a: Notification, b: Notification) => createdAt(a) - createdAt(b))
  );
  const isOAuthAuthorization = (item: Notification): boolean =>
    item.notification_type === 'auth_challenge' && item.payload.kind === 'oauth_authorization';
  function oauthAuthorizationOf(item: Notification) {
    if (!isOAuthAuthorization(item)) return null;
    const metadata = item.payload.metadata;
    if (!metadata || typeof metadata !== 'object' || Array.isArray(metadata)) return null;
    const values = metadata as Record<string, unknown>;
    const rawUrl = values.verification_uri_complete ?? values.verification_uri ?? values.authorization_url;
    if (typeof rawUrl !== 'string') return null;
    let url: URL;
    try {
      url = new URL(rawUrl);
    } catch {
      return null;
    }
    if (!['http:', 'https:'].includes(url.protocol)) return null;
    return {
      url: url.toString(),
      userCode: typeof values.user_code === 'string' ? values.user_code : null,
      callbackMode: typeof values.callback_mode === 'string' ? values.callback_mode : null,
      executorName: typeof values.oauth_executor_name === 'string'
        ? values.oauth_executor_name
        : typeof values.oauth_executor_id === 'string' ? values.oauth_executor_id : null,
      mcpServerId: values.provider === 'mcp' && typeof values.subject_id === 'string' ? values.subject_id : null,
      redirectUri: typeof values.redirect_uri === 'string' ? values.redirect_uri : null,
    };
  }

  function escalationOf(item: Notification): Escalation {
    return {
      call_id: item.notification_id,
      session_id: item.session_id,
      tool_name: typeof item.payload.tool_name === 'string' ? item.payload.tool_name : null,
      arguments_display: item.payload.arguments_display && typeof item.payload.arguments_display === 'object' && !Array.isArray(item.payload.arguments_display)
        ? item.payload.arguments_display as Record<string, unknown>
        : null,
      decision: 'escalate',
      resolved: false,
      reasoning: typeof item.payload.reasoning === 'string' ? item.payload.reasoning : null,
      risk: typeof item.payload.risk === 'string' ? item.payload.risk : null,
      timeout_seconds: typeof item.payload.timeout_seconds === 'number' ? item.payload.timeout_seconds : 300,
      received_at: item.created_at ? Date.parse(item.created_at) : secondsNow,
    };
  }

  function inputPauseOf(item: Notification) {
    const questions = Array.isArray(item.payload.questions)
      ? item.payload.questions as QuestionSetQuestion[]
      : [{
          id: typeof item.payload.question_id === 'string' ? item.payload.question_id : 'response',
          question: typeof item.payload.message === 'string'
            ? item.payload.message
            : typeof item.payload.question === 'string'
              ? item.payload.question
              : 'The assistant needs your response.',
          header: null,
          options: Array.isArray(item.payload.options) ? item.payload.options : [],
          multiple: false,
          allow_custom: true,
          required: true,
        } satisfies QuestionSetQuestion];
    return {
      pause_type: item.notification_type === 'gate' ? 'gate' : 'question',
      step_name: typeof item.payload.step_name === 'string' ? item.payload.step_name : null,
      question: typeof item.payload.question === 'string'
        ? item.payload.question
        : typeof item.payload.message === 'string' ? item.payload.message : null,
      questions,
      options: Array.isArray(item.payload.options) ? item.payload.options : null,
      draft: gateDraftOf(item.payload.draft),
      detail: typeof item.payload.detail === 'string' ? item.payload.detail : null,
    };
  }

  function gateDraftOf(value: unknown): GateDraft | null {
    if (!value || typeof value !== 'object') return null;
    const draft = value as Record<string, unknown>;
    if (typeof draft.text !== 'string') return null;
    if (typeof draft.sha256 !== 'string') return null;
    return {
      text: draft.text, format: draft.format === 'plain' ? 'plain' : 'markdown',
      editable: draft.editable === true, sha256: draft.sha256,
    };
  }

  const hasPendingRequests = $derived(pending.length > 0);

  type DecisionPayload = Parameters<PendingInteractions['resolve']>[1];
  const refresh = () => model.refresh();
  const resolve = (notification: Notification, payload: DecisionPayload) =>
    model.resolve(notification, payload);

  async function answerQuestions(item: Notification, answers: QuestionSetAnswer[]): Promise<boolean> {
    if (item.notification_type === 'auth_challenge') {
      const response = answers[0]?.custom_answer
        ?? answers[0]?.selected_option_ids?.[0]
        ?? '';
      return resolve(item, { decision: 'continue', response });
    }
    return resolve(item, {
      decision: 'continue',
      response_payload: { answers },
    });
  }

  // Only an approval prompt shows a countdown; without one nothing ticks.
  const counting = $derived(pending.some((item) => item.notification_type === 'escalation'));
  $effect(() => {
    if (!counting) return;
    secondsNow = Date.now();
    const clock = setInterval(() => { secondsNow = Date.now(); }, 1000);
    return () => clearInterval(clock);
  });
</script>

{#if loading}
  <div class={passiveClass} data-presentation={presentation} data-testid="pending-interactions-loading">
    Loading pending requests…
  </div>
{:else if error && !hasPendingRequests}
  <div
    class={floating
      ? 'pointer-events-auto rounded-2xl border border-danger-border bg-elevated px-4 py-3 text-xs text-danger shadow-2xl'
      : 'shrink-0 border-t border-danger-border bg-danger-subtle px-4 py-3 text-xs text-danger'}
    data-presentation={presentation}
    role="alert"
  >
    {error}
    <button class="ml-2 underline" type="button" onclick={() => void refresh()}>Retry</button>
  </div>
{:else if hasPendingRequests}
  <section
    class={floating
      ? 'pointer-events-auto max-h-full space-y-3 overflow-y-auto overscroll-contain rounded-2xl border border-control-border bg-elevated p-3 shadow-2xl'
      : 'max-h-[45%] shrink-0 space-y-3 overflow-y-auto border-t border-separator bg-chrome/90 p-3'}
    aria-label={model.query.taskId ? 'Pending task requests' : 'Pending conversation requests'}
    data-presentation={presentation}
    data-testid="pending-conversation-interactions"
  >
    {#if error}<p class="text-xs text-danger" role="alert">{error}</p>{/if}
    {#each pending as item (item.notification_id)}
      {#if item.notification_type === 'escalation'}
        {@const escalation = escalationOf(item)}
        <EscalationPrompt
          item={escalation}
          secondsRemaining={Math.max(0, Math.ceil(((escalation.received_at ?? secondsNow) + (escalation.timeout_seconds ?? 300) * 1000 - secondsNow) / 1000))}
          pending={model.isBusy(item.notification_id)}
          queuedCount={0}
          onApprove={(note?: string) => resolve(item, { decision: 'approve', note })}
          onDeny={(note?: string) => resolve(item, { decision: 'deny', note })}
        />
      {:else if item.notification_type === 'credential_request'}
        <CredentialRequestForm notification={item} compact decide={(body: DecisionPayload) => resolve(item, body)} />
      {:else if isOAuthAuthorization(item)}
        {@const oauthAuthorization = oauthAuthorizationOf(item)}
        <article class="rounded-2xl border border-warning-border bg-warning-subtle px-4 py-3 text-sm text-foreground">
          <p class="text-xs font-semibold uppercase tracking-[0.2em] text-warning">Authorization required</p>
          <p class="mt-2">{typeof item.payload.message === 'string' ? item.payload.message : 'Complete authorization in the provider window.'}</p>
          {#if oauthAuthorization}
            <div class="mt-3 space-y-3">
              <AuthorizationLink url={oauthAuthorization.url} />
              {#if oauthAuthorization.mcpServerId && (oauthAuthorization.callbackMode === 'loopback_manual' || oauthAuthorization.callbackMode === 'executor_loopback')}
                <LoopbackCallbackForm serverId={oauthAuthorization.mcpServerId} redirectUri={oauthAuthorization.redirectUri} onCompleted={refresh} />
              {/if}
            </div>
          {/if}
          <div class="mt-3 flex flex-wrap gap-2">
            {#if oauthAuthorization?.userCode}
              <span class="rounded-xl border border-control-border px-3 py-2">Code: <code>{oauthAuthorization.userCode}</code></span>
            {/if}
            <Button size="sm" variant="secondary" disabled={model.isBusy(item.notification_id)} onclick={() => void resolve(item, { decision: 'cancel' })}>Cancel</Button>
          </div>
        </article>
      {:else}
        {@const inputPause = inputPauseOf(item)}
        <PendingRequestPanel id={`pending-input-${item.notification_id}`} title={item.notification_type === 'auth_challenge' ? 'Authentication required' : inputPause.pause_type === 'gate' ? 'Decision required' : 'Assistant requested more input'}>
          <AttentionPanel
            pause={inputPause}
            work={item.work ?? null}
            compact
            busy={model.isBusy(item.notification_id)}
            onGate={(action: string, instruction: string, draft?: GateDraftResponse) => resolve(item, {
              decision: action, feedback: instruction, ...draft,
            })}
            onQuestion={(answers: QuestionSetAnswer[]) => answerQuestions(item, answers)}
          />
          {#if inputPause.pause_type !== 'gate'}
            <!-- Leave a question without answering it; the agent goes on without the input. -->
            <div class="mt-2 flex justify-end">
              <Button size="sm" variant="secondary" class="text-danger" disabled={model.isBusy(item.notification_id)} onclick={() => void resolve(item, { decision: 'cancel' })}>Stop request</Button>
            </div>
          {/if}
        </PendingRequestPanel>
      {/if}
    {/each}
  </section>
{/if}
