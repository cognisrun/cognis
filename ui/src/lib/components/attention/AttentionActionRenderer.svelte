<script lang="ts">
  import type {
    AttentionActionChoice,
    AttentionActionDetail,
    AttentionActionResolvePayload,
    QuestionSetAnswer,
    QuestionSetQuestion,
  } from '$lib/types/api';
  import { isAttentionActionDetailActionable } from '$lib/attention/actions';
  import { credentialFieldLabel, vaultFieldInput } from '$lib/credential-link';
  import { attentionWorkLine } from '$lib/components/task-cockpit/attention-work';
  import GateDraftField from '$lib/components/attention/GateDraftField.svelte';
  import CredentialLinkSummary from '$lib/components/credentials/CredentialLinkSummary.svelte';
  import CredentialSiteNotice from '$lib/components/credentials/CredentialSiteNotice.svelte';
  import CredentialVaultSummary from '$lib/components/credentials/CredentialVaultSummary.svelte';
  import AuthorizationLink from '$lib/components/oauth/AuthorizationLink.svelte';
  import LoopbackCallbackForm from '$lib/components/oauth/LoopbackCallbackForm.svelte';

  let {
    action,
    busy = false,
    error = null,
    onSubmit,
    onDismiss,
  } = $props<{
    action: AttentionActionDetail;
    busy?: boolean;
    error?: string | null;
    onSubmit: (payload: Omit<AttentionActionResolvePayload, 'expected_revision' | 'submission_id'>) => void | Promise<void>;
    onDismiss?: () => void;
  }>();

  let note = $state('');
  let feedback = $state('');
  let fields = $state<Record<string, string>>({});
  let answers = $state<Record<string, { selected: string[]; custom: string }>>({});
  let activeActionId = $state('');
  // An edit belongs to the draft it was made on (by digest).
  let draftEdit = $state<{ sha256: string; text: string } | null>(null);
  const draft = $derived(action.kind === 'gate' ? (action.display.draft ?? null) : null);
  const actionable = $derived(isAttentionActionDetailActionable(action));
  const workLine = $derived(action.display.work ? attentionWorkLine(action.display.work) : null);

  $effect(() => {
    if (activeActionId === action.action_id) return;
    activeActionId = action.action_id;
    note = '';
    feedback = '';
    fields = {};
    answers = {};
    draftEdit = null;
  });

  function toggle(question: QuestionSetQuestion, optionId: string): void {
    const current = answers[question.id] ?? { selected: [], custom: '' };
    const selected = new Set(current.selected);
    if (question.multiple) {
      if (selected.has(optionId)) selected.delete(optionId);
      else selected.add(optionId);
    } else {
      selected.clear();
      selected.add(optionId);
    }
    answers = { ...answers, [question.id]: { ...current, selected: [...selected] } };
  }

  function setCustom(questionId: string, custom: string): void {
    const current = answers[questionId] ?? { selected: [], custom: '' };
    answers = { ...answers, [questionId]: { ...current, custom } };
  }

  function questionAnswers(): QuestionSetAnswer[] {
    return action.display.questions.map((question: QuestionSetQuestion) => {
      const answer = answers[question.id] ?? { selected: [], custom: '' };
      return {
        question_id: question.id,
        selected_option_ids: answer.selected,
        custom_answer: answer.custom.trim() || null,
      };
    });
  }

  function valid(choice: AttentionActionChoice): boolean {
    if (choice.input === 'credential' || choice.input === 'auth_fields') {
      return action.display.required_fields.every((field: string) => Boolean(fields[field]?.trim()));
    }
    if (choice.input === 'structured') {
      return action.display.questions.every((question: QuestionSetQuestion) => {
        if (!question.required) return true;
        const answer = answers[question.id];
        return Boolean(answer?.selected.length || answer?.custom.trim());
      });
    }
    return true;
  }

  async function submit(choice: AttentionActionChoice): Promise<void> {
    const payload: Omit<AttentionActionResolvePayload, 'expected_revision' | 'submission_id'> = {
      action: choice.action,
    };
    if (choice.input === 'note' && note.trim()) payload.note = note.trim();
    if (choice.input === 'feedback' && feedback.trim()) payload.feedback = feedback.trim();
    if (draft) {
      payload.draft_sha256 = draft.sha256;
      if (choice.edit && draftEdit && draftEdit.sha256 === draft.sha256) payload.draft_text = draftEdit.text;
    }
    if (choice.input === 'structured') payload.answers = questionAnswers();
    if (choice.input === 'credential' || choice.input === 'auth_fields') {
      payload.response_fields = Object.fromEntries(
        action.display.required_fields.map((field: string) => [field, fields[field] ?? ''])
      );
    }
    await onSubmit(payload);
  }

  function inputType(field: string): string {
    if (action.display.credential_vault) return vaultFieldInput(field);
    return /(password|token|secret|seed|code)/i.test(field) ? 'password' : 'text';
  }

  function preserveInteractivePointer(event: PointerEvent): void {
    if (
      event.target instanceof Element
      && event.target.closest('input, textarea, select, button, a, label')
    ) event.stopPropagation();
  }
</script>

<section
  class="h-full overflow-y-auto overscroll-contain p-4 sm:p-5"
  aria-label={action.title}
  data-testid="attention-action-renderer"
  onpointerdown={preserveInteractivePointer}
>
  <div class="mx-auto max-w-2xl space-y-4">
    <div>
      <p class="text-xs font-semibold uppercase tracking-[0.22em] text-warning">Action required</p>
      <h2 class="mt-1 text-lg font-semibold text-strong">{action.title}</h2>
      {#if workLine}
        <p class="mt-1 text-sm text-foreground" data-testid="attention-action-work">
          <a class="font-medium text-accent underline" href={workLine.href}>{workLine.title}</a>
          {#if workLine.origin}
            <span class="text-muted"> · from {#if workLine.origin.href}<a class="underline" href={workLine.origin.href}>{workLine.origin.label}</a>{:else}{workLine.origin.label}{/if}</span>
          {/if}
        </p>
      {/if}
      {#if action.display.message && !(action.kind === 'credential_request' && action.display.credential_link)}<p class="request-prose mt-2 leading-6 text-secondary">{action.display.message}</p>{/if}
      {#if action.display.detail}
        <details class="mt-2 rounded-xl border border-separator bg-inset px-3 py-2 text-xs text-muted" data-testid="attention-action-detail">
          <summary class="min-h-11 cursor-pointer content-center font-medium">Details</summary>
          <p class="mt-1 whitespace-pre-wrap break-words">{action.display.detail}</p>
        </details>
      {/if}
    </div>

    {#if action.kind === 'escalation'}
      <div class="rounded-2xl border border-accent/30 bg-accent-subtle p-4">
        <p class="font-medium text-accent">{action.display.tool_name ?? 'Tool request'}</p>
        {#if action.display.arguments_display}
          <pre class="mt-3 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-xl bg-canvas/70 p-3 text-xs text-foreground">{JSON.stringify(action.display.arguments_display, null, 2)}</pre>
        {/if}
        {#if action.display.reasoning}<p class="mt-3 text-sm text-secondary">{action.display.reasoning}</p>{/if}
        {#if action.display.risk}<p class="mt-2 text-sm text-warning">Risk: {action.display.risk}</p>{/if}
        <label class="mt-3 block text-sm text-foreground">Optional note
          <textarea bind:value={note} maxlength="500" disabled={busy} class="mt-1 min-h-20 w-full rounded-xl border border-control-border bg-canvas px-3 py-2"></textarea>
        </label>
      </div>
    {:else if action.kind === 'gate'}
      {#if draft}
        {#key draft.sha256}
          <GateDraftField {draft} disabled={busy}
            onchange={(text: string | null) => { draftEdit = text === null ? null : { sha256: draft.sha256, text }; }} />
        {/key}
      {/if}
      <label class="block text-sm text-foreground">Optional instruction
        <textarea bind:value={feedback} maxlength="4000" disabled={busy} class="mt-1 min-h-24 w-full rounded-xl border border-control-border bg-canvas px-3 py-2"></textarea>
      </label>
    {:else if action.kind === 'step_question'}
      {#each action.display.questions as question (question.id)}
        <fieldset class="min-w-0 space-y-2 border-0 p-0">
          <legend class="request-prose mb-3 block w-full whitespace-normal font-medium leading-6 text-strong">{question.question}</legend>
          {#each question.options as option (option.id)}
            <label class="flex min-h-11 items-start gap-3 rounded-xl border border-separator bg-inset px-3 py-2 text-sm">
              <input
                type={question.multiple ? 'checkbox' : 'radio'}
                name={`${action.action_id}-${question.id}`}
                checked={(answers[question.id]?.selected ?? []).includes(option.id)}
                disabled={busy}
                onchange={() => toggle(question, option.id)}
              />
              <span>{option.label}{#if option.description}<small class="block text-muted">{option.description}</small>{/if}</span>
            </label>
          {/each}
          {#if question.allow_custom}
            <textarea
              value={answers[question.id]?.custom ?? ''}
              disabled={busy}
              class="min-h-20 w-full rounded-xl border border-control-border bg-canvas px-3 py-2 text-sm"
              placeholder="Custom answer"
              oninput={(event) => setCustom(question.id, event.currentTarget.value)}
            ></textarea>
          {/if}
        </fieldset>
      {/each}
    {:else if action.kind === 'credential_request' && action.display.credential_link}
      <CredentialLinkSummary link={action.display.credential_link} />
    {:else if action.kind === 'credential_request' || action.kind === 'auth_challenge'}
      {#if action.display.credential_site}<CredentialSiteNotice site={action.display.credential_site} />{/if}
      {#if action.display.credential_vault}<CredentialVaultSummary vault={action.display.credential_vault} />{/if}
      <div class="grid gap-3 sm:grid-cols-2">
        {#each action.display.required_fields as field (field)}
          <label class="text-sm text-foreground"><span>{credentialFieldLabel(field)}</span>
            {#if inputType(field) === 'multiline'}
              <textarea
                autocomplete="off"
                disabled={busy}
                value={fields[field] ?? ''}
                class="mt-1 min-h-24 w-full rounded-xl border border-control-border bg-canvas px-3 py-2"
                oninput={(event) => fields = { ...fields, [field]: event.currentTarget.value }}
              ></textarea>
            {:else}
              <input
                type={inputType(field)}
                autocomplete="off"
                disabled={busy}
                value={fields[field] ?? ''}
                class="mt-1 w-full rounded-xl border border-control-border bg-canvas px-3 py-2"
                oninput={(event) => fields = { ...fields, [field]: event.currentTarget.value }}
              />
            {/if}
          </label>
        {/each}
      </div>
      {#if action.kind === 'credential_request' && !action.display.credential_vault}
        <p class="text-xs text-muted">Values go directly to encrypted credential storage and are not shown to the model.</p>
      {/if}
    {:else if action.kind === 'oauth_authorization'}
      {#if action.display.authorization_url}
        <div onpointerdown={(event) => event.stopPropagation()} role="presentation" class="space-y-3">
          <AuthorizationLink url={action.display.authorization_url} />
          {#if action.display.mcp_server_id && (action.display.callback_mode === 'loopback_manual' || action.display.callback_mode === 'executor_loopback')}
            <LoopbackCallbackForm serverId={action.display.mcp_server_id} />
          {/if}
        </div>
      {/if}
      {#if action.display.user_code}<p class="rounded-xl border border-warning-border p-3">Code: <code>{action.display.user_code}</code></p>{/if}
    {:else}
      <p class="rounded-xl border border-control-border bg-surface p-3 text-sm text-secondary">This action is unavailable.</p>
    {/if}

    {#if error}<p class="rounded-xl border border-danger-border bg-danger-subtle p-3 text-sm text-danger" role="alert">{error}</p>{/if}
    {#if busy}<p class="text-sm text-accent" role="status" aria-live="polite">Resolving…</p>{/if}

    <div class="flex flex-wrap gap-2">
      {#each actionable ? action.allowed_actions : [] as choice (`${choice.action}-${choice.input}`)}
        <button
          type="button"
          disabled={busy || !valid(choice)}
          class={`min-h-11 rounded-xl px-4 py-2 text-sm font-medium disabled:opacity-50 ${
            choice.intent === 'danger'
              ? 'border border-danger-border text-danger'
              : choice.intent === 'primary'
                ? 'bg-accent text-on-accent'
                : 'border border-control-border text-foreground'
           }`}
           onclick={() => void submit(choice)}
           onpointerdown={(event) => event.stopPropagation()}
         >{choice.label}</button>
      {/each}
      {#if !actionable && onDismiss}
        <button
          type="button"
          class="min-h-11 rounded-xl border border-control-border px-4 py-2 text-sm font-medium text-foreground"
          onclick={onDismiss}
        >Close</button>
      {/if}
    </div>
  </div>
</section>
