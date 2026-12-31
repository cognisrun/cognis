<script lang="ts" module>
  /** What one submission did, for a host that follows it (the page's optimistic turn). */
  export interface ComposerSubmitted {
    /** `reply` answered a waiting question or sign-in challenge instead of starting a turn. */
    kind: 'message' | 'command' | 'reply';
    /** The message's id until the drain admits or fails it; null for a command or reply. */
    clientMessageId: string | null;
    content: string;
    chatMode: 'default' | 'plan' | 'build' | null;
    /** The message was already admitted or failed by the time the composer let go of it. */
    settled: boolean;
  }
</script>

<script lang="ts">
  import { onDestroy, tick, untrack } from 'svelte';

  import ChatV2Composer from '$lib/components/chat-v2/ChatV2Composer.svelte';
  import type { IncludedFeedback } from '$lib/feedback/types';
  import { DocumentDrafts } from '$lib/offline/document-drafts';
  import { conversationComposer } from '$lib/chat-v2/conversation-composer';
  import type { ConversationController } from '$lib/chat-v2/conversation-controller.svelte';
  import { TimelineOwnershipError } from '$lib/chat-v2/timeline-controller.svelte';
  import { sameSubmissionInput } from '$lib/chat-v2/submission-input';
  import { COMPOSER_FEEDBACK_EVENT, type ComposerFeedbackDetail } from '$lib/feedback/staging';
  import { documentCoordination, isCancellation } from '$lib/document-coordination';
  import { AttachmentPreparationError, ComposerSubmission, DraftConflictError, hasSendableInput, partitionExcluded, unsendableAttachments } from '$lib/chat-v2/composer-submission';
  import Button from '$lib/components/ui/Button.svelte';
  import { confirmAction } from '$lib/stores/confirm';
  import { emptyComposerInput, hydrateComposer, selectLegacyInput, canSelectRecovery, type RecoveryScope, type LegacyComposerInput } from '$lib/chat-v2/composer-hydration';
  import LegacyComposerRecovery from '$lib/components/chat-v2/LegacyComposerRecovery.svelte';
  import {
    dispatchChatComposerMessage,
    normalizeChatComposerInput,
  } from '$lib/chat-v2/composer-dispatch';
  import type { OutboxEntry } from '$lib/chat-v2/outbox';
  import { attachmentUploads } from '$lib/chat-v2/attachment-uploads';
  import { selectPendingInputToolCall } from '$lib/chat-v2/selectors';
  import type { CommandV2Response } from '$lib/chat-v2/types';
  import { handleClipboardFilePaste } from '$lib/clipboard';
  import type { Agent, AttachmentRef } from '$lib/types/api';
  import { api } from '$lib/api/client';
  import AgentQuickProfileSwitcher from '$lib/components/chat/AgentQuickProfileSwitcher.svelte';

  /**
   * The conversation composer every editable chat surface uses: the input,
   * its draft, the submission boundary and the profile switcher. The
   * conversation controller sends what the composer submits.
   */

  let {
    conversationId: parentConversationId,
    sideThreadId = null,
    workItemId = null,
    controller,
    loadController,
    agent = null,
    class: className = '',
    focusRequest = null,
    runtimeActive = false,
    composerAriaLabel = 'Conversation message',
    composerTestId = 'compact-chat-composer',
    sendAriaLabel = 'Send message',
    placeholder = 'Message',
    disabled = false,
    compact = true,
    drainOnOpen = true,
    onOpenMode,
    onStopped,
    onSubmitted,
    onSent,
    onCommandResponse,
    onCommandResult,
    onFollowTail,
    onRefresh,
  } = $props<{
    conversationId: string;
    /**
     * Follow-ups go to this side thread of the conversation instead: messages with attachments only (no
     * slash commands, feedback, answers or queue), sent directly; the thread's turn streams into its timeline.
     */
    sideThreadId?: string | null;
    /**
     * Messages go to the agent through this work item (`POST /work-items/{id}/send`) instead: text only,
     * sent directly; the conversation itself stays read-only to the caller.
     */
    workItemId?: string | null;
    /** Null while the host is still loading it; a send waits for `loadController`. */
    controller: ConversationController | null;
    loadController?: () => Promise<ConversationController | null>;
    agent?: Agent | null;
    class?: string;
    focusRequest?: string | null;
    /** A turn is running: the send button queues and Stop is offered. */
    runtimeActive?: boolean;
    composerAriaLabel?: string;
    composerTestId?: string;
    /** Null: the composer names its button by state (Send / Queue message). */
    sendAriaLabel?: string | null;
    placeholder?: string;
    disabled?: boolean;
    compact?: boolean;
    /** Send what earlier views queued as soon as this one opens; false when the host sends them once its history is current. */
    drainOnOpen?: boolean;
    /** Opens the voice conversation mode. */
    onOpenMode?: () => void;
    /** The stop request went through; the host can bring its own state up to date. */
    onStopped?: () => void | Promise<void>;
    onSubmitted?: (submitted: ComposerSubmitted) => void;
    onSent?: () => void | Promise<void>;
    onCommandResponse?: (response: CommandV2Response) => void | Promise<void>;
    onCommandResult?: (response: CommandV2Response | null) => void;
    onFollowTail?: () => void;
    onRefresh?: () => Promise<void>;
  }>();

  let element = $state<HTMLElement | null>(null);
  let message = $state('');
  let sending = $state(false);
  let error = $state('');
  let notice = $state('');
  let composerTextarea = $state<HTMLTextAreaElement | null>(null);
  let attachments = $state<AttachmentRef[]>([]);
  // Picked files upload in the background (attachmentUploads); the composer
  // is never blocked by an upload.
  const uploading = false;
  let stopping = $state(false);
  let sendGeneration = 0;
  let composerRevision = 0;
  let inputRevision = $state<string>(crypto.randomUUID());
  let legacyRecovery = $state(false);
  let legacyCandidates = $state<LegacyComposerInput[]>([]);
  let recoveryScope = $state.raw<RecoveryScope | null>(null);
  let inputMode = $state<'default' | 'plan' | 'build' | null>(null);
  let includedFeedback = $state<IncludedFeedback | null>(null);
  /** Another window changed this conversation's draft; the user keeps this input or takes the other. */
  let draftConflict = $state(false);
  let transcribing = $state(false);
  /** The newest message until the drain admits or fails it. */
  let latestSubmissionId: string | null = null;
  // Drafts, recovery and identity are kept per side thread, apart from the conversation's own draft.
  const conversationId = $derived(sideThreadId ? `side-thread:${sideThreadId}` : workItemId ? `work-item:${workItemId}` : parentConversationId);
  /** Sends straight to a target other than the conversation: no slash commands, queue, Stop or profile. */
  const direct = $derived(Boolean(sideThreadId || workItemId));
  /** Another instance answers: it gets every message as it is written, and nothing here acts on one. */
  const remote = $derived(Boolean(controller?.summary?.remote_agent ?? agent?.remote_agent));
  function normalized(content: string): ReturnType<typeof normalizeChatComposerInput> {
    return remote ? { kind: 'message', content, chatMode: undefined } : normalizeChatComposerInput({ content });
  }
  function editInput(): void { composerRevision++; inputRevision = crypto.randomUUID(); }
  /**
   * Text from the field. An input event is not always an edit: a keyboard can commit a pending
   * autocorrection with unchanged text, or into the field a running send has disabled. Taking that
   * as new input would keep the sent text in the composer, and sending it again would duplicate it.
   */
  function typeText(value: string): void {
    if (sending || value === message) return;
    editInput();
    message = value;
  }
  function compositeInput() {
    return { input_revision: inputRevision, text: message,
      attachments: $state.snapshot(attachments) as AttachmentRef[],
      chat_mode: inputMode, feedback: includedFeedback };
  }
  let activeConversationId = '';
  let composer = $state<ChatV2Composer | undefined>();
  let scopeGeneration = 0;

  /** True when unmounting this composer loses no input. Queued sends belong to the conversation controller. */
  export function canPark(): boolean {
    return !legacyRecovery && !sending && !transcribing && !controller?.send.profileBusy && (composer?.canPark() ?? true);
  }

  /** Add files dropped on the host (the page's drop zone). */
  export function addFiles(files: File[]): void {
    uploadFiles(files);
  }

  export function focus(): void {
    composerTextarea?.focus();
  }

  const liveComposer = typeof window !== 'undefined' ? conversationComposer() : null;
  const fallbackDrafts = new DocumentDrafts();
  const composerDrafts = liveComposer?.drafts ?? fallbackDrafts;
  const draftKey = $derived(`cognis:chat-v2-draft:${conversationId}`);
  const profileBusy = $derived(controller?.send.profileBusy ?? false);
  const turnActive = $derived(runtimeActive || (controller?.turnActive ?? false));
  // The sync stream owns the active session and pinned profile; the runtime
  // selection of that session is read by the controller once per revision.
  const profileRuntime = $derived(controller?.runtime ?? null);
  const profileId = $derived(profileRuntime?.profile_id ?? controller?.summary?.agent_profile_id);
  const sendError = $derived(error || controller?.send.error || '');
  const sendNotice = $derived(notice || controller?.send.notice || '');
  // Load the advertised upload limits before the first pick needs them.
  void attachmentUploads.limits();
  $effect(() => {
    if (!agent || !controller) return;
    return controller.watchRuntime();
  });
  $effect(() => controller?.send.onAdmitted((entry: OutboxEntry) => {
    if (entry.client_message_id === latestSubmissionId) latestSubmissionId = null;
    void onSent?.();
  }));
  $effect(() => controller?.send.onFailed((entry: OutboxEntry, retryable: boolean) => {
    // A transient failure stops the drain, so the newest message waits behind it too.
    if (latestSubmissionId && (entry.client_message_id === latestSubmissionId || retryable)) latestSubmissionId = null;
  }));
  async function selectProfile(id: string): Promise<void> {
    if (profileBusy || sending || turnActive || !agent || !controller) return;
    const current = controller;
    const generation = sendGeneration;
    error = '';
    try {
      const response = await current.send.selectProfile(id);
      if (destroyed || current !== controller || generation !== sendGeneration || !response) return;
      onCommandResult?.(response);
      await onCommandResponse?.(response);
    } catch (cause) {
      if (!destroyed && current === controller && generation === sendGeneration) {
        error = cause instanceof Error ? cause.message : 'Could not switch profile.';
      }
    }
  }

  // The host may hand over a new conversation object with the same id (the page reloads it);
  // only a different conversation starts a new scope.
  const scopeConversationId = $derived(conversationId);
  $effect(() => {
    void scopeConversationId;
    untrack(() => {
      sendGeneration += 1;
      sending = false;
      stopping = false;
      onCommandResult?.(null);
      error = '';
      notice = '';
    });
    return () => { scopeGeneration += 1; };
  });

  $effect(() => {
    const currentId = conversationId;
    if (currentId === activeConversationId) return;
    if (activeConversationId && !legacyRecovery) {
      // Capture A's complete input before retiring it; storage remains owned by A.
      liveComposer?.update(activeConversationId, compositeInput());
    }
    activeConversationId = currentId;
    sendGeneration += 1;
    // Fail closed before any autosave if legacy recovery is malformed.
    legacyRecovery = true;
    recoveryScope = null;
    legacyCandidates = [];
    message = '';
    attachments = [];
    inputMode = null;
    inputRevision = crypto.randomUUID();
    composerRevision++;
    sending = false;
    let hydrated;
    try { hydrated = liveComposer?.hydrate(currentId) ?? hydrateComposer(composerDrafts, currentId); }
    catch (caught) {
      // A cancelled input stays closed without a message: its screen goes away with the account.
      if (!isCancellation(caught)) error = caught instanceof Error ? caught.message : 'Draft recovery failed';
      return;
    }
    message = hydrated.input.text;
    // Draft attachments are kept per conversation like draft text (see
    // unsent-recovery.ts): the previous conversation's files stay in its
    // stored draft, and this conversation's (incl. recovered ones) come back.
    // Drafts do not store upload status; uploads this page still tracks (for
    // example ones that settled while the view was unmounted) report their own.
    attachments = hydrated.input.attachments.map((item) => {
      const state = item.local_id ? attachmentUploads.uploadState(item.local_id) : null;
      return state ? { ...item, ...state } : item;
    });
    // Restored chips may belong to an upload this page no longer holds.
    void attachmentUploads.recover(hydrated.input.attachments).catch(() => undefined);
    inputRevision = hydrated.input.input_revision;
    inputMode = hydrated.input.chat_mode;
    includedFeedback = hydrated.input.feedback ?? null;
    legacyCandidates = hydrated.legacy;
    recoveryScope = { conversationId: currentId, generation: scopeGeneration,
      lease: documentCoordination().capture(), candidates: legacyCandidates };
    legacyRecovery = legacyCandidates.length > 0;
    sending = false;
    error = '';
    notice = '';
  });

  $effect(() => {
    const id = conversationId;
    if (!liveComposer) return;
    untrack(() => { draftConflict = false; });
    return untrack(() => liveComposer.subscribe(id, (input, conflict) => {
      draftConflict = conflict;
      if (inputRevision === input.input_revision && sameSubmissionInput(compositeInput(), input)) return;
      message = input.text; attachments = input.attachments; inputMode = input.chat_mode;
      includedFeedback = input.feedback ?? null;
      inputRevision = input.input_revision; composerRevision++;
      legacyRecovery = false; legacyCandidates = [];
    }));
  });

  // Comment inclusion changes only the feedback field; typed text stays as it is.
  $effect(() => {
    const id = conversationId;
    const apply = (event: Event) => {
      const detail = (event as CustomEvent<ComposerFeedbackDetail>).detail;
      if (detail.conversationId !== id || legacyRecovery) return;
      event.preventDefault();
      if (detail.expected !== undefined && includedFeedback?.creation_key !== detail.expected) return;
      includedFeedback = detail.feedback;
      editInput();
    };
    window.addEventListener(COMPOSER_FEEDBACK_EVENT, apply);
    return () => window.removeEventListener(COMPOSER_FEEDBACK_EVENT, apply);
  });

  // Persist the composer's attachments with the active conversation's draft
  // whenever they change (picked, uploaded, removed, sent, restored).
  $effect(() => {
    const captured = compositeInput();
    const id = untrack(() => activeConversationId);
    if (id && !legacyRecovery) untrack(() => liveComposer?.update(id, captured));
  });

  $effect(() => {
    if (!legacyRecovery) return;
    const blockReload = (event: Event) => event.preventDefault();
    window.addEventListener('cognis:before-chunk-reload', blockReload);
    return () => window.removeEventListener('cognis:before-chunk-reload', blockReload);
  });

  async function send(): Promise<void> {
    if (sending || profileBusy || uploading) return;
    const currentId = conversationId;
    // Attachments the user agreed to send without. They stay in the draft
    // and composer; only the outgoing message leaves them out.
    let exclude = new Set<string>();
    // Slash commands take no attachments; they never ask to send without any.
    const isCommand = !direct && normalized(message.trim()).kind === 'command';
    let candidates = isCommand ? [] : unsendableAttachments(attachments);
    while (true) {
      if (candidates.length > 0) {
        const next = new Set([...exclude, ...candidates.map((ref) => ref.artifact_id)]);
        if (!hasSendableInput({ text: message, attachments, feedback: includedFeedback }, next)) {
          error = 'Retry or remove the attachments that cannot be sent.';
          return;
        }
        const count = candidates.length;
        const confirmed = await confirmAction({
          title: `Send without ${count} attachment${count === 1 ? '' : 's'}?`,
          message: `${candidates.map((ref) => ref.filename).join(', ')} cannot be sent. `
            + 'They stay in the composer so you can retry or remove them.',
          confirmLabel: 'Send without them',
          variant: 'primary',
        });
        if (!confirmed || destroyed || currentId !== conversationId) return;
        exclude = next;
      }
      const failed = await sendComposer(exclude);
      if (!failed || destroyed || currentId !== conversationId) return;
      candidates = failed.filter((ref) => !exclude.has(ref.artifact_id));
      if (candidates.length === 0) return;
    }
  }

  /**
   * Send the composer, leaving out `exclude` (artifact ids). Returns the
   * attachments that could not be prepared, keeping the input, so `send`
   * can offer to send without them.
   */
  async function sendComposer(exclude: ReadonlySet<string> = new Set()): Promise<AttachmentRef[] | void> {
    if ((!message.trim() && attachments.length === 0 && !includedFeedback) || sending || profileBusy || uploading || transcribing) return;
    const currentId = conversationId;
    let owner = controller;
    if (!owner && loadController) {
      try {
        owner = await loadController();
      } catch (caught) {
        // Keep the input; the next send loads it again.
        error = caught instanceof Error ? caught.message : 'The chat could not finish loading.';
        return;
      }
      if (destroyed || currentId !== conversationId) return;
    }
    const content = message.trim();
    if (!content && attachments.length === 0 && !includedFeedback) return;
    // A message to a task's work item (steering) has no conversation to hold: it goes through the item.
    if ((!owner && !workItemId) || owner?.closed) {
      // Keep the input; the timeline above offers the recovery.
      error = new TimelineOwnershipError().message;
      return;
    }
    // The conversation, not this view, sends what this submission activates:
    // closing the view mid-submission must not strand it.
    owner?.retain();
    try {
      return await submitTo(owner, currentId, exclude, content);
    } finally {
      owner?.release();
    }
  }

  /** The words a draft's recordings became: work sent again must say the same, as another transcript would be another message. */
  let transcribedDraft: { revision: string; content: string } | null = null;

  /** Speech first: recordings become text in the message, like a channel's inbound voice. Null when nothing is left to send. */
  async function transcribeRecordings(recordings: AttachmentRef[], content: string, hasOther: boolean): Promise<string | null> {
    transcribing = true;
    try {
      const transcripts: string[] = [];
      for (const recording of recordings) {
        const text = (await api.stt.transcribeArtifact(recording.artifact_id)).text.trim();
        if (text) transcripts.push(text);
      }
      const transcript = transcripts.join(' ').trim();
      const next = transcript ? (content ? `${content}\n\n${transcript}` : transcript) : content;
      if (!next && !hasOther) {
        error = "Couldn't transcribe the recording. Try again or type a message.";
        return null;
      }
      return next;
    } catch (caught) {
      error = caught instanceof Error ? caught.message : 'Voice transcription failed';
      return null;
    } finally {
      transcribing = false;
    }
  }

  /** Clear the text a reply or command sent, unless it was edited meanwhile here or in another view. */
  function clearSubmitted(submitted: { input_revision: string; text: string }, submittedId: string): void {
    if (submittedId !== conversationId || inputRevision !== submitted.input_revision || message !== submitted.text) return;
    message = '';
    editInput();
    updateDraft();
  }

  async function submitTo(
    owner: ConversationController | null,
    currentId: string,
    exclude: ReadonlySet<string>,
    typed: string,
  ): Promise<AttachmentRef[] | void> {
    const commandSessionId = owner?.summary?.active_session_id ?? null;
    const generation = ++sendGeneration;
    let clientMessageId: string = crypto.randomUUID();
    error = '';
    if (owner) owner.send.error = '';
    const composerView = () => ({
      input_revision: inputRevision, chat_mode: compositeInput().chat_mode,
      conversationId, generation: destroyed ? -1 : sendGeneration,
      draftKey, revision: composerRevision, text: message,
      attachments: $state.snapshot(attachments) as AttachmentRef[],
      feedback: includedFeedback,
    });
    const submittedView = composerView();
    const { outgoing, held: heldAttachments } = partitionExcluded(submittedView.attachments, exclude);
    const recordings = outgoing.filter((item) => item.voice_recording);
    const sentAttachments = outgoing.filter((item) => !item.voice_recording);
    let content = typed;
    if (recordings.length > 0) {
      const again = workItemId && transcribedDraft?.revision === submittedView.input_revision ? transcribedDraft.content : null;
      const transcribed = again ?? await transcribeRecordings(recordings, typed, sentAttachments.length > 0 || Boolean(submittedView.feedback));
      if (transcribed === null || generation !== sendGeneration || currentId !== conversationId) return;
      transcribedDraft = { revision: submittedView.input_revision, content: transcribed };
      content = transcribed;
    }
    if (sideThreadId) return sendToSideThread(sideThreadId, currentId, generation, submittedView, content, sentAttachments, heldAttachments, recordings);
    if (workItemId) return sendToWorkItem(workItemId, currentId, generation, submittedView, content, sentAttachments, recordings);
    if (!owner) return;
    sending = true;
    onCommandResult?.(null);
    const outgoingMessage = normalized(content);
    if (outgoingMessage.kind === 'command') {
      if (submittedView.feedback) {
        sending = false; error = 'Exclude included feedback before running a slash command.'; return;
      }
      try {
        const result = await dispatchChatComposerMessage({ conversationId: currentId, content }, { outbox: owner.send.outbox });
        if (generation !== sendGeneration || currentId !== conversationId) return;
        if (result.kind === 'command') {
          onCommandResult?.(result.response);
          owner.applyRuntimeCommand(result.response, commandSessionId);
          await onCommandResponse?.(result.response);
          clearSubmitted(submittedView, currentId);
          onSubmitted?.({ kind: 'command', clientMessageId: null, content, chatMode: null, settled: true });
          await onRefresh?.();
          await onSent?.();
        }
      } catch (caught) {
        if (generation === sendGeneration && currentId === conversationId) {
          error = caught instanceof Error ? caught.message : 'Could not execute the command.';
        }
      } finally {
        if (generation === sendGeneration && currentId === conversationId) sending = false;
      }
      return;
    }
    // A waiting question or sign-in challenge takes typed text as its answer; the conversation refuses a new message meanwhile.
    const waitingCall = submittedView.feedback ? null : selectPendingInputToolCall(owner.conversationTimeline.store.visibleItems);
    const waitingId = waitingCall?.arguments?.notification_id ?? waitingCall?.arguments?.request_id;
    const replyTarget = submittedView.feedback ? null : owner.pending.textReplyTarget(typeof waitingId === 'string' && waitingId ? waitingId : null);
    if (replyTarget) {
      if (sentAttachments.length > 0) {
        sending = false; error = 'Attachments are not supported in an answer to a question.'; return;
      }
      try {
        const answered = await owner.pending.replyWithText(replyTarget, outgoingMessage.content);
        if (!answered || generation !== sendGeneration || currentId !== conversationId) return;
        clearSubmitted(submittedView, currentId);
        onSubmitted?.({ kind: 'reply', clientMessageId: null, content: outgoingMessage.content, chatMode: null, settled: true });
        onFollowTail?.();
      } catch (caught) {
        if (generation === sendGeneration && currentId === conversationId) {
          error = caught instanceof Error ? caught.message : 'Could not send the answer.';
        }
      } finally {
        if (generation === sendGeneration && currentId === conversationId) sending = false;
      }
      return;
    }
    // Messages go through the durable outbox: store first, show the bubble
    // right away (attachments keep uploading with visible progress), then the
    // conversation's ordered drain sends it once uploads finish and retries
    // transient failures automatically.
    const timestamp = new Date().toISOString();
    if (legacyRecovery) { sending = false; error = 'Confirm sending the recovered draft as a new message.'; return; }
    let entry: OutboxEntry = {
      client_txn_id: crypto.randomUUID(),
      client_message_id: clientMessageId,
      conversation_id: currentId,
      content: outgoingMessage.content,
      // Every candidate; `exclude` applies only when this send activates it. Recordings went into the text.
      attachments: submittedView.attachments.filter((item) => !item.voice_recording),
      chat_mode: outgoingMessage.chatMode ?? submittedView.chat_mode,
      feedback: submittedView.feedback,
      status: 'pending',
      created_at: timestamp,
      updated_at: timestamp,
    };
    const submission = new ComposerSubmission(submittedView, entry, documentCoordination().capture());
    try {
      entry = await submission.prepare(composerDrafts, owner.send.outbox, undefined, exclude);
      clientMessageId = entry.client_message_id;
      // Drainable from here on (another view or a reconnect may send it): track it now.
      latestSubmissionId = clientMessageId;
    } catch (caught) {
      // Preparation never takes input away, including on close/replacement.
      if (submission.isCurrentView(composerView())) {
        sending = false;
        if (caught instanceof AttachmentPreparationError) return caught.failed.map((item) => item.ref);
        if (caught instanceof DraftConflictError && liveComposer) liveComposer.conflicted(currentId);
        else error = caught instanceof Error ? caught.message : 'Could not queue the message.';
      }
      return;
    }
    // The conversation's input decides, not this view: a send still in flight when the user
    // switches chats or closes the view must not leave the sent text behind.
    const holds = liveComposer ? () => liveComposer.holds(currentId, submittedView) : undefined;
    // Held chips are new input: the consumed draft stores them as its next input in the same write.
    const next = heldAttachments.length > 0 ? { ...emptyComposerInput(), attachments: heldAttachments } : null;
    try {
      await submission.consume(composerDrafts, composerView, (showing) => {
        liveComposer?.consumed(currentId, submittedView.input_revision, next);
        for (const recording of recordings) {
          if (recording.blob_url) URL.revokeObjectURL(recording.blob_url);
        }
        if (!showing) return;
        message = '';
        attachments = heldAttachments;
        inputMode = null;
        includedFeedback = null;
        composerRevision += 1;
        if (next) inputRevision = next.input_revision;
      }, { holds, next });
    } catch (caught) {
      // The original entry now owns admission; never manufacture a replacement.
      if (submission.isCurrentView(composerView())) {
        error = caught instanceof Error ? caught.message : 'Could not clear the saved draft.';
      }
    }
    // The activated entry is the conversation's to send, whatever happened to
    // this view, unless it already settled. A closed or replaced view leaves an
    // unconsumed input with its draft; the next send from it reuses the same reservation.
    const settled = latestSubmissionId !== clientMessageId;
    if (!settled) {
      owner.send.stage({
        content: outgoingMessage.content,
        attachments: sentAttachments,
        clientMessageId,
        chatMode: entry.chat_mode ?? undefined,
      });
    }
    void owner.send.requestDrain();
    if (!submission.isCurrentView(composerView())) return;
    onSubmitted?.({ kind: 'message', clientMessageId, content: outgoingMessage.content, chatMode: entry.chat_mode ?? null, settled });
    onFollowTail?.();
    sending = false;
  }

  /** A side thread's follow-up: sent once, directly; the input stays until the thread accepted it. */
  async function sendToSideThread(
    threadId: string,
    currentId: string,
    generation: number,
    submitted: { input_revision: string; text: string },
    content: string,
    sentAttachments: AttachmentRef[],
    heldAttachments: AttachmentRef[],
    recordings: AttachmentRef[],
  ): Promise<AttachmentRef[] | void> {
    const current = () => !destroyed && generation === sendGeneration && currentId === conversationId;
    if (!content) return;
    sending = true;
    try {
      // Sent directly, not through the outbox: uploads still in this browser finish first.
      const settled = await attachmentUploads.settleAll(sentAttachments);
      const failed = settled.find((item) => item.error || !item.server);
      if (failed) {
        const reason = failed.error instanceof Error ? failed.error.message : 'unavailable';
        throw new Error(`"${failed.ref.filename}" cannot be sent: ${reason}. Remove it or try again.`);
      }
      if (!current()) return;
      const { sideThreadApi } = await import('$lib/side-threads/api');
      await sideThreadApi.sendSideThreadMessage(threadId, content, settled.map((item) => item.server!));
      if (!current()) return;
      if (inputRevision === submitted.input_revision && message === submitted.text) {
        message = '';
        attachments = heldAttachments;
        editInput();
        updateDraft();
        for (const recording of recordings) {
          if (recording.blob_url) URL.revokeObjectURL(recording.blob_url);
        }
      }
      onSubmitted?.({ kind: 'message', clientMessageId: null, content, chatMode: null, settled: true });
      onFollowTail?.();
      await onSent?.();
    } catch (caught) {
      if (!current()) return;
      const { sideThreadErrorMessage } = await import('$lib/side-threads/errors');
      if (current()) error = sideThreadErrorMessage(caught, caught instanceof Error ? caught.message : 'Could not send the follow-up.');
    } finally {
      if (current()) sending = false;
    }
  }

  /** A message to work its item controls: text only, sent once, directly; the input stays until it was accepted. */
  async function sendToWorkItem(
    itemId: string,
    currentId: string,
    generation: number,
    submitted: { input_revision: string; text: string },
    content: string,
    sentAttachments: AttachmentRef[],
    recordings: AttachmentRef[],
  ): Promise<void> {
    const current = () => !destroyed && generation === sendGeneration && currentId === conversationId;
    if (sentAttachments.length > 0) { error = 'Only text can be sent to this work. Remove the attachments.'; return; }
    if (!content) return;
    sending = true;
    error = '';
    try {
      // The draft's own revision is the submission's identity: sending the unchanged draft again after a
      // lost reply delivers nothing twice. A reopened view transcribes a recording anew, so only typed text is covered there.
      const item = await api.workItems.send(itemId, content, submitted.input_revision);
      // Loaded on demand: only a board's work sends here, and plain chats never need the store.
      void import('$lib/stores/workItems').then(({ upsertWorkItem }) => upsertWorkItem(item));
      if (!current()) return;
      if (inputRevision === submitted.input_revision && message === submitted.text) {
        message = '';
        // The recordings were sent as their text.
        attachments = attachments.filter((item) => !recordings.some((sent) => sent.artifact_id === item.artifact_id));
        editInput();
        updateDraft();
        for (const recording of recordings) {
          if (recording.blob_url) URL.revokeObjectURL(recording.blob_url);
        }
      }
      onSubmitted?.({ kind: 'message', clientMessageId: null, content, chatMode: null, settled: true });
      onFollowTail?.();
      await onSent?.();
    } catch (caught) {
      if (current()) error = caught instanceof Error ? caught.message : 'Could not send the message.';
    } finally {
      if (current()) sending = false;
    }
  }

  function updateDraft(): void {
    if (typeof localStorage === 'undefined') return;
    if (!legacyRecovery) liveComposer?.update(conversationId, compositeInput());
  }

  // Show picked files immediately and upload them in the background.
  function uploadFiles(files: File[]): void {
    if (files.length === 0) return;
    error = '';
    const { staged, overCap, maxAttachments } = attachmentUploads.stageFiles(files, attachments.length);
    if (overCap > 0) error = `A message can carry up to ${maxAttachments} attachments; ${overCap} not added.`;
    if (staged.length === 0) return;
    attachments = [...attachments, ...staged];
    editInput();
  }

  onDestroy(attachmentUploads.onChange((localId, patch) => {
    if (!attachments.some((item) => item.local_id === localId)) return;
    attachments = attachments.map((item) => (item.local_id === localId ? { ...item, ...patch } : item));
  }));

  function cancelAttachment(attachment: AttachmentRef): void {
    if (attachment.local_id) attachmentUploads.cancel(attachment.local_id);
  }

  function retryAttachment(attachment: AttachmentRef): void {
    if (attachment.local_id) attachmentUploads.retry(attachment.local_id);
  }

  async function handlePaste(event: ClipboardEvent): Promise<void> {
    await handleClipboardFilePaste(event, uploadFiles);
  }

  async function stop(): Promise<void> {
    if (!runtimeActive || stopping || !controller) return;
    const current = controller;
    const generation = scopeGeneration;
    const isCurrent = () => !destroyed && current === controller && generation === scopeGeneration;
    stopping = true;
    error = '';
    try {
      const response = await current.send.stop();
      if (response && isCurrent()) await onStopped?.();
    } catch (caught) {
      if (isCurrent()) error = caught instanceof Error ? caught.message : 'Could not stop the active turn.';
    } finally {
      if (isCurrent()) stopping = false;
    }
  }

  // Messages queued by an earlier view or tab are sent when an editable view opens.
  $effect(() => {
    if (drainOnOpen) void controller?.send.requestDrain();
  });

  // The textarea grows with its content (up to its CSS max height) and is
  // re-measured whenever the text changes, including a draft swapped in on a
  // conversation switch.
  $effect(() => {
    const textarea = composerTextarea;
    void message;
    if (!textarea) return;
    void tick().then(() => {
      if (!textarea.isConnected) return;
      // Measuring at height:auto must not temporarily expand the timeline and
      // clamp its scrollTop, which looks like an upward user scroll.
      const wrapper = element;
      const previousMinHeight = wrapper?.style.minHeight ?? '';
      if (wrapper) wrapper.style.minHeight = `${wrapper.getBoundingClientRect().height}px`;
      textarea.style.height = 'auto';
      textarea.style.height = `${textarea.scrollHeight}px`;
      if (wrapper) wrapper.style.minHeight = previousMinHeight;
    });
  });

  let destroyed = false;
  onDestroy(() => {
    destroyed = true;
    // A command may finish after its tab/window has been closed or replaced.
    // It must not dispatch callbacks into the newly selected conversation.
    sendGeneration += 1;
  });
</script>

<div bind:this={element} class={className}>
  {#if draftConflict}
    <div class="mb-2 flex flex-wrap items-center gap-2 text-xs" role="alert" data-testid="composer-draft-conflict">
      <span class="text-danger">This draft changed in another window.</span>
      <Button size="sm" variant="secondary" onclick={() => liveComposer?.keepLocal(conversationId)}>Use this text</Button>
      <Button size="sm" variant="ghost" onclick={() => liveComposer?.useOther(conversationId)}>Use the other</Button>
    </div>
  {:else if sendError}<p class="mb-2 text-xs text-danger" role="alert">{sendError}</p>
  {:else if sendNotice}<p class="mb-2 text-xs text-secondary" role="status" data-testid="compact-chat-send-notice">{sendNotice}</p>{/if}
  {#if transcribing}
    <p class="mb-2 flex items-center gap-2 text-xs text-info" aria-live="polite">
      <span class="inline-block h-2 w-2 animate-pulse rounded-full bg-info"></span>
      Transcribing voice message…
    </p>
  {/if}
  {#key conversationId}
    {@const recorderConversationId = conversationId}
    {@const capturedRecoveryScope = recoveryScope}
    <LegacyComposerRecovery candidates={legacyCandidates} onSelect={(candidate, mode) => {
      if (!canSelectRecovery(capturedRecoveryScope, recoveryScope, conversationId, scopeGeneration, !destroyed, candidate)) return;
      const chosen = selectLegacyInput(candidate, mode);
      message = chosen.text; attachments = chosen.attachments;
      inputRevision = chosen.input_revision; inputMode = chosen.chat_mode; composerRevision++;
      legacyCandidates = []; legacyRecovery = false; updateDraft();
    }} />
    <ChatV2Composer
      bind:this={composer}
      draftPersisted={Boolean(liveComposer) && !legacyRecovery}
      {focusRequest}
      feedback={includedFeedback}
      bind:value={() => message, typeText}
      bind:attachments={() => attachments, (value) => { editInput(); attachments = value; }}
      bind:textarea={composerTextarea}
      conversationId={direct ? undefined : parentConversationId}
      {placeholder}
      ariaLabel={composerAriaLabel}
      textareaTestId={composerTestId}
      sendAriaLabel={sendAriaLabel ?? undefined}
      stopAriaLabel="Stop active turn"
      {disabled}
      busy={sending || profileBusy || transcribing}
      {uploading}
      active={runtimeActive && !direct}
      {stopping}
      {compact}
      settings={profileSettings}
      allowSlashCommands={!remote}
      showMic={!remote}
      onOpenMode={remote ? undefined : onOpenMode}
      allowQueue
      onSend={send}
      onStop={stop}
      onFiles={workItemId ? undefined : uploadFiles}
      onRemoveAttachment={cancelAttachment}
      onRetryAttachment={retryAttachment}
      onPaste={workItemId ? undefined : handlePaste}
      onInput={updateDraft}
      onRecorded={(attachment: AttachmentRef) => {
        if (recorderConversationId !== conversationId) {
          attachments = attachments.filter((item) => item.artifact_id !== attachment.artifact_id);
        }
      }}
      onSendRecorded={() => { if (recorderConversationId === conversationId) void send(); }}
    />
  {/key}
</div>

{#snippet profileSettings()}
  {#if agent && controller && !direct && !remote}
    <AgentQuickProfileSwitcher {agent} conversationId={parentConversationId} {profileId} runtimeSelection={profileRuntime}
      iconOnly
      busy={profileBusy} disabled={sending || turnActive}
      hasDraft={!!message.trim() || !!attachments.length} onSelect={(id) => void selectProfile(id)} />
  {/if}
{/snippet}
