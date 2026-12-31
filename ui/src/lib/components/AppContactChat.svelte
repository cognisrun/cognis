<script lang="ts">
  import { ApiError, api } from '$lib/api/client';
  import {
    contactActivityGroups,
    contactQueueMessages,
    type AppContactView,
  } from '$lib/app-contacts';
  import type { QueueMessage } from '$lib/chat-v2/types';
  import type { Agent } from '$lib/types/api';
  import TimelineItemRenderer from '$lib/components/timeline/TimelineItemRenderer.svelte';
  import ChatV2Composer from '$lib/components/chat-v2/ChatV2Composer.svelte';
  import QueuedMessagesPanel from '$lib/components/chat-v2/QueuedMessagesPanel.svelte';
  import ToolCallGroupBlock from '$lib/components/chat-v2/ToolCallGroupBlock.svelte';
  import SessionLogHeader from '$lib/components/chat-v2/SessionLogHeader.svelte';
  import ActivityAvatar from '$lib/components/ActivityAvatar.svelte';
  import { userPreferences } from '$lib/stores/userPreferences';
  import { wsClient } from '$lib/ws/client';
  import UserIdentity from '$lib/components/UserIdentity.svelte';
  import ForeignFiles from '$lib/components/federation/ForeignFiles.svelte';
  import RemoteIdentity from '$lib/components/federation/RemoteIdentity.svelte';
  import Menu from 'lucide-svelte/icons/menu';
  import ArrowLeft from 'lucide-svelte/icons/arrow-left';
  import ChatHeaderMenu from '$lib/components/chat/ChatHeaderMenu.svelte';
  import SessionDetailsButton from '$lib/components/session/SessionDetailsButton.svelte';
  import { requestOpenMobileNav } from '$lib/stores/mobileNav';
  import Button from '$lib/components/ui/Button.svelte';
  import { renderMarkdown } from '$lib/markdown';
  import { formatAbsoluteTime } from '$lib/time';
  import { confirmAction } from '$lib/stores/confirm';
  import { tick } from 'svelte';

  let { contactId, standalone = false, agent = null, onOpenSidebar, onInitialLoaded }: {
    contactId: string; standalone?: boolean; agent?: Agent | null; onOpenSidebar?: () => void;
    onInitialLoaded?: () => void;
  } = $props();
  const infoId = $props.id();

  let contact = $state<AppContactView | null>(null);
  let error = $state('');
  let loadError = $state('');
  // The chat of another instance was here and cannot be read at the moment.
  let withheld = $state(false);
  let draft = $state('');
  let busy = $state(false);
  let editingTitle = $state(false);
  let infoOpen = $state(false);
  let titleDraft = $state('');
  let viewport = $state<HTMLDivElement | null>(null);
  let readSequence = 0;
  let lastAttempt: { content: string; id: string } | null = null;
  let refreshContact: () => Promise<void> = async () => {};
  const working = $derived(Boolean(contact?.working));
  const activityGroups = $derived(
    contact?.working ? contactActivityGroups(contact.activity, $userPreferences) : [],
  );
  const queuedMessages = $derived(contactQueueMessages(contact?.queued));
  // The person on another instance whose agent this is; null for one here.
  const remote = $derived(contact?.sender ?? null);
  // For an agent elsewhere the conversation only has a stand-in. Its name comes with the contact.
  const speaker = $derived(contact?.sender ? null : agent);
  const closedNote = $derived.by(() => {
    if (!contact || contact.can_reply) return '';
    if (remote && contact.state === 'completed') return `This conversation is finished. You can read it until ${formatAbsoluteTime(contact.expires_at, { dateStyle: 'medium', timeStyle: 'short' })}.`;
    if (remote && contact.state === 'ended') return `This conversation ended. Its messages were kept on ${remote.instance} and can no longer be read here.`;
    if (remote) return 'This conversation takes no replies at the moment.';
    return contact.expires_at
      ? `This exchange is ${contact.blocked ? 'blocked' : 'not accepting replies'}.`
      : 'One-way message. This message has no return route.';
  });

  $effect(() => {
    const id = contactId;
    const abort = new AbortController();
    let initialLoaded = false;
    let reading: Promise<void> | null = null;
    let readAgain = false;
    let conversationId: string | null = null;
    contact = null;
    draft = '';
    lastAttempt = null;
    error = '';
    loadError = '';
    withheld = false;
    editingTitle = false;
    infoOpen = false;
    busy = false;
    async function read(): Promise<void> {
      const sequence = ++readSequence;
      try {
        const next = await api.appContacts.get(id, { signal: abort.signal });
        if (!abort.signal.aborted && sequence === readSequence) {
          const following = !viewport || viewport.scrollHeight - viewport.clientHeight - viewport.scrollTop < 72;
          const changed = next.messages.at(-1)?.id !== contact?.messages.at(-1)?.id;
          contact = next;
          conversationId = next.conversation_id ?? null;
          loadError = '';
          withheld = false;
          if (!initialLoaded) {
            initialLoaded = true;
            onInitialLoaded?.();
          }
          await tick();
          if (!abort.signal.aborted && following && changed && viewport) viewport.scrollTop = viewport.scrollHeight;
        }
      } catch (cause) {
        // Status 0 is a request that this instance did not answer, so nobody refused it.
        const refused = Boolean(contact?.sender) && cause instanceof ApiError && cause.status > 0;
        // Only renaming overtakes a read, and a refusal holds all the same.
        if (abort.signal.aborted || (sequence !== readSequence && !refused)) return;
        loadError = cause instanceof Error ? cause.message : 'Could not load this conversation. Try refreshing.';
        // Whoever lost access there must not keep reading here. The draft stays.
        if (refused) {
          contact = null;
          withheld = true;
          editingTitle = false;
        }
      }
    }
    // One read at a time; changes during a read cause exactly one more.
    function refresh(): Promise<void> {
      if (reading) {
        readAgain = true;
        return reading;
      }
      reading = read().finally(() => {
        reading = null;
        if (readAgain && !abort.signal.aborted) {
          readAgain = false;
          void refresh();
        }
      });
      return reading;
    }
    refreshContact = refresh;
    void refresh();
    // The exchange pushes every change to this contact's conversation row; nothing polls.
    const unsubscribe = wsClient.subscribe((event) => {
      if (event.type !== 'sidebar_conversation_upsert' && event.type !== 'conversation_updated') return;
      // Before the first read names this contact's conversation, any change re-reads once.
      if (conversationId === null ? reading !== null : event.conversation_id === conversationId) void refresh();
    });
    let connection: string | null = null;
    const unsubscribeConnection = wsClient.state.subscribe((state) => {
      // Pushes missed while disconnected are read once on reconnect.
      if (state.status === 'connected' && connection !== null && connection !== 'connected') void refresh();
      connection = state.status;
    });
    const onVisible = () => {
      if (document.visibilityState === 'visible') void refresh();
    };
    // Replies close at a known time; read once then instead of polling for it.
    $effect(() => {
      const closesIn = contact?.can_reply && contact.expires_at
        ? Date.parse(contact.expires_at) - Date.now() : NaN;
      if (!(closesIn > 0 && closesIn < 2 ** 31 - 1)) return;
      const timer = setTimeout(() => void refresh(), closesIn + 1_000);
      return () => clearTimeout(timer);
    });
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      abort.abort();
      unsubscribe();
      unsubscribeConnection();
      document.removeEventListener('visibilitychange', onVisible);
      refreshContact = async () => {};
    };
  });

  async function deleteQueued(message: QueueMessage): Promise<void> {
    const id = contactId;
    await api.appContacts.deleteQueued(id, message.queue_id);
    if (id === contactId) await refreshContact();
  }

  async function send(): Promise<void> {
    if (busy || !contact?.can_reply || !draft.trim() || draft.length > 32000) return;
    const id = contactId;
    const content = draft;
    if (lastAttempt?.content !== content) lastAttempt = { content, id: crypto.randomUUID() };
    busy = true;
    readSequence++;
    error = '';
    try {
      await api.appContacts.reply(id, content, lastAttempt.id);
      if (id !== contactId) return;
      draft = '';
      lastAttempt = null;
      await refreshContact();
      await tick();
      if (id === contactId && viewport) viewport.scrollTop = viewport.scrollHeight;
    } catch (cause) {
      if (id === contactId) {
        error = cause instanceof Error ? cause.message : 'Reply was not confirmed. Retry to check the same message safely.';
        // A refused reply usually means the exchange closed: show that state.
        void refreshContact();
      }
    } finally {
      if (id === contactId) busy = false;
    }
  }

  function endConsequence(block: boolean): string {
    if (remote) {
      const lost = `Its messages are kept on ${remote.instance} and can no longer be read here.`;
      return block
        ? `This ends the conversation and declines everything you have from ${remote.handle}. Nothing new from them reaches you. ${lost}`
        : `${remote.display_name} (${remote.handle}) sees that you ended it. ${lost}`;
    }
    return block
      ? 'Stop this exchange and future contact from this sender across their agents. Your visible history is kept.'
      : 'Stop replies and agent activity for this exchange. Your visible history is kept.';
  }

  async function end(block: boolean): Promise<void> {
    if (busy) return;
    const id = contactId;
    if (!await confirmAction({
      title: block ? 'Block sender?' : 'End conversation?',
      message: endConsequence(block),
      confirmLabel: block ? 'Block sender' : 'End conversation',
    }) || id !== contactId) return;
    busy = true;
    error = '';
    try {
      await api.appContacts.end(id, block);
      if (id === contactId) await refreshContact();
    } catch (cause) {
      if (id === contactId) error = cause instanceof Error ? cause.message : 'Could not end this contact. Try again.';
    } finally {
      if (id === contactId) busy = false;
    }
  }

  async function rename(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    const conversationId = contact?.conversation_id;
    const title = titleDraft.trim();
    if (!conversationId || !title || busy) return;
    const id = contactId;
    busy = true;
    error = '';
    readSequence++;
    try {
      await api.conversations.update(conversationId, { title });
      if (id === contactId && contact) {
        readSequence++;
        contact = { ...contact, title };
        editingTitle = false;
      }
    } catch (cause) {
      if (id === contactId) error = cause instanceof Error ? cause.message : 'Could not rename this conversation.';
    } finally {
      if (id === contactId) busy = false;
    }
  }

</script>

<svelte:head><title>{contact?.title ?? 'Conversation'} · Cognis</title></svelte:head>
<div class="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden" data-testid="app-contact-chat">
  <SessionLogHeader title={contact?.title ?? 'Conversation'} testId="app-contact-header" conversation>
    {#snippet leading()}
      {#if onOpenSidebar || standalone}
        <div class={standalone ? 'flex shrink-0 items-center gap-1.5' : 'flex shrink-0 items-center gap-1.5 lg:hidden'}>
          <Button variant="ghost" size="icon-mobile" class="w-10 shrink-0 lg:hidden" aria-label="Navigation" title="Navigation" onclick={requestOpenMobileNav}><Menu class="h-5 w-5" strokeWidth={1.6} /></Button>
          {#if onOpenSidebar}<Button variant="ghost" size="icon-mobile" class="w-10 shrink-0" aria-label="Open conversations" onclick={onOpenSidebar}><ArrowLeft class="h-4 w-4" /></Button>
          {:else}<a href="/notifications" aria-label="Back to inbox" class="flex h-11 w-10 shrink-0 items-center justify-center rounded-lg text-muted hover:bg-surface-hover hover:text-foreground"><ArrowLeft class="h-4 w-4" /></a>{/if}
        </div>
      {/if}
    {/snippet}
    {#snippet metadata()}
      {#if contact}
        <div class="flex min-w-0 items-center gap-1.5">
          <ActivityAvatar name={contact.agent_name} avatarUrl={contact.agent_avatar_url} turnInProgress={working} class="h-4 w-4 shrink-0" />
          <span class="truncate">{contact.agent_name}{#if contact.sender_email}<span class="hidden sm:inline"> · On behalf of <UserIdentity label={contact.sender_email} disabled={contact.sender_disabled} /></span>{/if}</span>
        </div>
      {/if}
    {/snippet}
    {#snippet actions()}
      {#if contact}
        <ChatHeaderMenu items={[
          ...(contact.conversation_id ? [{ label: 'Rename conversation', icon: 'rename' as const, disabled: busy, run: () => { titleDraft = contact?.title ?? ''; editingTitle = true; } }] : []),
          ...(contact.can_reply || (remote && contact.state === 'completed') ? [{ label: 'End conversation', icon: 'end' as const, disabled: busy, run: () => void end(false) }] : []),
          ...(!contact.blocked ? [{ label: 'Block sender', icon: 'block' as const, disabled: busy, run: () => void end(true) }] : []),
        ]} />
        <SessionDetailsButton open={infoOpen} ariaControls={infoId} testId="app-contact-info-toggle" onclick={() => infoOpen = !infoOpen} />
      {/if}
    {/snippet}
  </SessionLogHeader>
  {#if remote}
    <!-- Always in view: the names are the other side's own words, the instance is not. -->
    <section aria-label="Who you are talking to" class="shrink-0 border-b border-separator px-4 py-2" data-testid="app-contact-remote">
      <p class="mb-1 text-xs text-muted">Agent of a person on another Cognis</p>
      <RemoteIdentity person={remote} />
    </section>
  {/if}
  {#if infoOpen && contact}
    <section id={infoId} aria-label="Conversation details" class="shrink-0 border-b border-separator px-4 py-3 text-sm text-muted">
      <p>{contact.agent_name} · On behalf of {#if remote}<bdi>{remote.display_name}</bdi> ({remote.handle}){:else}<UserIdentity label={contact.sender_email ?? ''} disabled={contact.sender_disabled} />{/if}</p>
      <p>{contact.blocked ? 'Sender blocked' : contact.can_reply ? 'Accepting replies' : 'Not accepting replies'}</p>
    </section>
  {/if}
  {#if editingTitle}
    <form class="flex shrink-0 flex-wrap items-center gap-2 border-b border-separator p-3" onsubmit={rename}>
      <label class="sr-only" for="app-contact-title">Conversation title</label>
      <input id="app-contact-title" aria-label="Conversation title" bind:value={titleDraft} maxlength="200" disabled={busy} class="min-h-11 min-w-0 flex-1 rounded-lg border border-control-border bg-surface px-3" />
      <button type="submit" disabled={busy || !titleDraft.trim()} class="min-h-11 rounded-lg px-3 text-accent">Save</button>
      <button type="button" onclick={() => { editingTitle = false; }} class="min-h-11 rounded-lg px-3 text-muted">Cancel</button>
    </form>
  {/if}
  {#if error || loadError}<p class="shrink-0 px-4 py-2 text-sm text-danger" role="alert">{error || loadError}</p>{/if}
  {#if withheld}<div class="px-4 py-2"><Button variant="secondary" onclick={() => void refreshContact()}>Try again</Button></div>{/if}
  <div bind:this={viewport} class="min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 py-4 sm:px-4" data-testid="app-contact-transcript" data-foreign-instance={remote?.instance}>
  {#if contact}
    {#if contact.shortened}<p class="mx-auto mb-4 max-w-4xl text-center text-xs text-muted">Older messages are not shown.</p>{/if}
    <ol class="mx-auto w-full max-w-4xl space-y-5" aria-label="Conversation messages">
      {#each contact.messages as message (message.id)}
        <li>
          <TimelineItemRenderer agent={speaker} avatarUrl={contact.agent_avatar_url} item={{
            id: message.id, kind: 'message', role: message.direction === 'outgoing' ? 'user' : 'assistant',
            content: message.content, html: renderMarkdown(message.content), seq: null,
            timestamp: message.occurred_at, runtime: { agent_name: contact.agent_name },
            attachments: message.attachments,
          }} />
          {#if message.files?.length}<ForeignFiles files={message.files} />{/if}
          {#each message.deliverables as sent (sent.deliverable_id)}
            <div class="mt-3">
              <TimelineItemRenderer agent={speaker} avatarUrl={contact.agent_avatar_url} item={{
                id: `assistant-deliverable:${message.id}:${sent.deliverable_id}`, kind: 'assistant_deliverable',
                deliverableId: sent.deliverable_id, lineageId: sent.lineage_id,
                revision: sent.revision, format: sent.format, title: sent.title,
              }} />
            </div>
          {/each}
        </li>
      {/each}
      {#each activityGroups as row (row.id)}
        <li data-testid="app-contact-activity">
          <ToolCallGroupBlock {row} agent={speaker} expandable={false} />
        </li>
      {/each}
    </ol>
  {:else if !loadError}
    <p class="text-sm text-muted" role="status">Loading conversation…</p>
  {/if}
  </div>
  {#if contact?.conversation_id}
    <QueuedMessagesPanel conversationId={contact.conversation_id} messages={queuedMessages} onDelete={deleteQueued} />
  {/if}
  {#if contact}
    <footer class="shrink-0 border-t border-separator px-3 pt-3 sm:px-4" style="padding-bottom: max(0.75rem, var(--app-bottom-control-inset, 0px));">
      <div class="mx-auto w-full max-w-4xl">
        {#if contact.can_reply}
          <ChatV2Composer bind:value={draft} {busy} active={working} maxLength={32000} placeholder={`Message ${contact.agent_name}`} ariaLabel="Message" textareaTestId="app-contact-message" showMic={false} allowSlashCommands={false} onSend={send} />
          {#if draft.length > 32000}<p role="alert" class="mt-1 text-xs text-danger">Messages must be at most 32,000 characters.</p>{/if}
        {:else}
          {#if working}
            <!-- The reply is still on its way: keep the normal working indicator. -->
            <ChatV2Composer value="" disabled active placeholder={`${contact.agent_name} is finishing a reply`} ariaLabel="Message" showMic={false} allowSlashCommands={false} onSend={() => {}} />
          {/if}
          <p class="py-2 text-center text-sm text-muted [overflow-wrap:anywhere]" role="status">{closedNote}</p>
        {/if}
        <p class="mt-2 text-center text-xs text-muted [overflow-wrap:anywhere]">{remote ? `Runs on ${remote.instance}` : 'Sender’s workspace'} · Only messages sent here are shared.</p>
      </div>
    </footer>
  {/if}
</div>
