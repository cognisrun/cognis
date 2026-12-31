<script lang="ts">
  import { onDestroy, onMount, tick, untrack } from 'svelte';
  import ArrowUp from 'lucide-svelte/icons/arrow-up';
  import ChevronDown from 'lucide-svelte/icons/chevron-down';
  import Globe from 'lucide-svelte/icons/globe';
  import X from 'lucide-svelte/icons/x';

  import { api } from '$lib/api/client';
  import { attachmentUploads } from '$lib/chat-v2/attachment-uploads';
  import { preferredNewChatAgentId } from '$lib/chat/new-chat-agent';
  import { acceptedAgents } from '$lib/chat/new-chat-agents';
  import { isExternalAgentId, isRemoteAgentId } from '$lib/chat/remote-agents';
  import { profileOptionsForAgent } from '$lib/agents';
  import { QuickChatRouter } from '$lib/chat/quick-chat-router';
  import { openStartedConversation, sendQuickChat } from '$lib/chat/quick-chat-send';
  import {
    profileChoiceFor, quickChatAgentChoices, quickChatAgents, unsentQuickChatText,
    type QuickChatProfileChoice, type QuickChatRequest,
  } from '$lib/chat/quick-chat';
  import { newStartAttempt } from '$lib/chat/start-conversation';
  import { handleClipboardFilePaste } from '$lib/clipboard';
  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import AgentProfileSelect from '$lib/components/AgentProfileSelect.svelte';
  import QuickChatAgentPicker from '$lib/components/chat/QuickChatAgentPicker.svelte';
  import ChatV2Composer from '$lib/components/chat-v2/ChatV2Composer.svelte';
  import ProjectAvatar from '$lib/components/projects/ProjectAvatar.svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import BlockingDialog from '$lib/components/ui/BlockingDialog.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import { quickChatShortcutLabel } from '$lib/palette/shortcuts';
  import { userPreferences } from '$lib/stores/userPreferences';
  import { isRichPhoneViewport } from '$lib/stores/viewport';
  import type { Agent, AttachmentRef, ConversationAgentRoute, Project } from '$lib/types/api';

  let { request, onClose }: { request: QuickChatRequest; onClose: () => void } = $props();

  // A request is one opening; the host mounts a new composer for the next one.
  const initial = untrack(() => request);
  // A chat that carries something (a recording, a handoff) neither takes up nor leaves behind unsent text.
  const carries = initial.attachments.length > 0 || initial.handoff !== null;
  // Neither can go to another instance: a handoff belongs to a chat here, and a recording stays here.
  const localOnly = initial.handoff !== null || initial.attachments.some((item) => item.kind === 'recording');
  let message = $state(initial.text || (carries ? '' : unsentQuickChatText.get()));
  let attachments = $state<AttachmentRef[]>(initial.attachments.map((item) => ({ ...item })));
  let textarea = $state<HTMLTextAreaElement | null>(null);
  let localAgents = $state<Agent[]>([]);
  let remoteAgents = $state<Agent[]>([]);
  const agents = $derived([...localAgents, ...remoteAgents]);
  let projects = $state<Project[]>([]);
  let agentId = $state(initial.agentId ?? '');
  let projectId = $state<string | null>(initial.projectId);
  let alternatives = $state<ConversationAgentRoute['alternatives']>([]);
  let profile = $state<QuickChatProfileChoice>({
    agentId: initial.agentId ?? '', profileId: initial.profile?.profileId ?? '', mode: initial.profile?.mode ?? null,
  });
  let pickerOpen = $state(false);
  // The agent comes from the router and nobody has changed it yet.
  let routed = $state(false);
  let busy = $state(false);
  let error = $state('');
  let attempt = newStartAttempt();
  let attemptKey = '';
  let sent = false;
  // Settles when the agents are here, or cannot be loaded.
  let loading: Promise<void> = Promise.resolve();

  const eligible = $derived(quickChatAgents(agents, projectId, initial.agentIds));
  const agent = $derived(eligible.find((item) => item.agent_id === agentId) ?? null);
  const project = $derived(projects.find((item) => item.project_id === projectId) ?? null);
  const agentName = (item: Agent) => item.display_name ?? item.name;
  const remote = $derived(agent?.remote_agent ?? null);
  const choices = $derived(quickChatAgentChoices(eligible, alternatives, agentId));
  // The profile list is the chosen agent's; a pick never outlives its agent.
  const showProfile = $derived(agent !== null && profileOptionsForAgent(agent).length > 0);
  $effect.pre(() => { profile = profileChoiceFor(profile, agentId); });
  const enterToSend = $derived($userPreferences.chat.enter_to_send);
  // One composer, two presentations: a bottom sheet above the keyboard on a phone, a dialog at Spotlight's anchor elsewhere.
  const phone = $derived($isRichPhoneViewport);
  const canSend = $derived((message.trim() !== '' || attachments.length > 0) && !busy);

  const router = new QuickChatRouter(
    (text, project, signal) => api.conversations.routeAgent({ text, project_id: project }, { signal }),
    (route) => {
      if (!eligible.some((item) => item.agent_id === route.agent_id)) return;
      agentId = route.agent_id;
      alternatives = route.alternatives;
      // Only a real pick is "chosen automatically"; a kept default is just the usual agent.
      routed = route.reason === 'classified';
    },
  );
  // An agent named by the caller is a pick: the router stays out of it.
  if (initial.agentId !== null) router.lock();
  onDestroy(() => {
    router.dispose();
    if (!sent && !carries) unsentQuickChatText.set(message);
  });

  $effect(() => { router.update(message, projectId); });

  onMount(() => {
    let cancelled = false;
    void attachmentUploads.limits();
    // The agents of other instances join the list when they arrive, unless the chat is meant for one of them.
    const elsewhere = localOnly ? Promise.resolve<Agent[]>([]) : acceptedAgents();
    void elsewhere.then((found) => { if (!cancelled) remoteAgents = found; });
    const toRemote = isRemoteAgentId(agentId);
    loading = Promise.all([
      api.agents.listAll(), api.projects.list().catch(() => [] as Project[]), toRemote ? elsewhere : [],
    ]).then(([local, projectList, chosen]) => {
      if (cancelled) return;
      localAgents = local;
      projects = projectList;
      const loaded = [...local, ...chosen];
      if (toRemote && !loaded.some((item) => item.agent_id === agentId)) {
        error = `This agent cannot be used at the moment. See ${isExternalAgentId(agentId) ? 'External agents on the Agents page' : 'Shared with me in the Library'}.`;
      }
      if (!agentId || !quickChatAgents(loaded, projectId, initial.agentIds).some((item) => item.agent_id === agentId)) {
        agentId = preferredNewChatAgentId(quickChatAgents(loaded, projectId, initial.agentIds), []);
      }
      adoptProjectOfAgent();
    }).catch((caught) => {
      if (!cancelled) error = caught instanceof Error ? caught.message : 'Agents could not be loaded.';
    });
    // After the dialog has taken its own initial focus.
    const focus = setTimeout(() => textarea?.focus({ preventScroll: true }), 0);
    return () => { cancelled = true; clearTimeout(focus); };
  });

  // An agent shared only through a project works only there.
  function adoptProjectOfAgent(): void {
    const only = agent?.shared_via_project_ids?.[0];
    if (only && !projectId && !initial.lockProject) projectId = only;
  }

  function pick(item: Agent): void {
    agentId = item.agent_id;
    routed = false;
    // The router's runners-up were close to its own choice, not to this one.
    alternatives = [];
    router.lock();
    pickerOpen = false;
    adoptProjectOfAgent();
    void tick().then(() => textarea?.focus({ preventScroll: true }));
  }

  function clearProject(): void {
    projectId = null;
    if (agent?.shared_via_project_ids?.length) {
      agentId = preferredNewChatAgentId(quickChatAgents(agents, null), []);
      routed = false;
      alternatives = [];
    }
  }

  async function send(): Promise<void> {
    if (busy) return;
    if (!message.trim() && attachments.length === 0) return;
    if (!agent) {
      // Somebody can write faster than the agents load.
      busy = true;
      await loading;
      busy = false;
      if (error) return;
    }
    if (!agent) {
      error = agents.length ? 'Choose an agent first.' : 'Create or activate a primary agent before starting a conversation.';
      return;
    }
    const key = `${agent.agent_id}\n${projectId ?? ''}\n${profile.profileId}\n${profile.mode ?? ''}\n${message}`;
    if (key !== attemptKey) { attempt = newStartAttempt(); attemptKey = key; }
    busy = true;
    error = '';
    try {
      const conversationId = await sendQuickChat({
        text: message, attachments: $state.snapshot(attachments) as AttachmentRef[], agentId: agent.agent_id,
        toRemoteAgent: remote !== null, projectId, attempt, profileId: profile.profileId, profileMode: profile.mode,
        sendAttachments: initial.attachments.length === 0, handoff: initial.handoff ?? undefined,
      });
      sent = true;
      if (!carries) unsentQuickChatText.set('');
      const target = projectId;
      onClose();
      await openStartedConversation(conversationId, target);
    } catch (caught) {
      error = caught instanceof Error ? caught.message : 'Could not start the conversation.';
      busy = false;
    }
  }

  function uploadFiles(files: File[]): void {
    if (files.length === 0) return;
    error = '';
    const { staged, overCap, maxAttachments } = attachmentUploads.stageFiles(files, attachments.length);
    if (overCap > 0) error = `A message can carry up to ${maxAttachments} attachments; ${overCap} not added.`;
    if (staged.length > 0) attachments = [...attachments, ...staged];
  }
  onDestroy(attachmentUploads.onChange((localId, patch) => {
    if (!attachments.some((item) => item.local_id === localId)) return;
    attachments = attachments.map((item) => (item.local_id === localId ? { ...item, ...patch } : item));
  }));

  // One line that grows with its text, up to the composer's own maximum height.
  $effect(() => {
    const element = textarea;
    void message;
    void phone;
    if (!element) return;
    void tick().then(() => {
      if (!element.isConnected) return;
      element.style.height = 'auto';
      element.style.height = `${element.scrollHeight}px`;
    });
  });
</script>

{#if phone}
  <Sheet open label={initial.title} {onClose} dismissible={!busy}>
    {#snippet header()}{@render titleRow()}{/snippet}
    {#snippet children()}{@render form()}{/snippet}
  </Sheet>
  {#if pickerOpen}
    <Sheet open label="Choose agent" onClose={() => { pickerOpen = false; }}>
      {#snippet header()}<h2 class="text-base font-semibold text-foreground">Choose agent</h2>{/snippet}
      {#snippet children()}
        <QuickChatAgentPicker testId="quick-chat-agent-picker" chosen={choices.chosen} suggested={choices.suggested} others={choices.others} onPick={pick} />
      {/snippet}
    </Sheet>
  {/if}
{:else}
  <BlockingDialog
    label={initial.title}
    {onClose}
    dismissible={!busy}
    panelClass="max-w-[var(--spotlight-width)] rounded-[20px]"
    viewportClass="items-start"
    viewportStyle="padding-top: var(--spotlight-top); padding-bottom: 1rem;"
    bodyClass="px-5 py-4"
    onEscape={() => { if (pickerOpen) { pickerOpen = false; return true; } return false; }}
  >
    {#snippet header()}{@render titleRow()}{/snippet}
    {#snippet children()}
      {@render form()}
      {#if pickerOpen}
        <QuickChatAgentPicker class="mt-3 max-h-64 border-t border-separator pt-1" testId="quick-chat-agent-picker"
          chosen={choices.chosen} suggested={choices.suggested} others={choices.others} onPick={pick} />
      {/if}
      <p class="mt-3 text-xs text-muted [@media(pointer:coarse)]:hidden" data-testid="quick-chat-hint">
        {enterToSend ? 'Enter to start · Shift+Enter for a new line' : 'Ctrl+Enter to start · Enter for a new line'} · {quickChatShortcutLabel()} opens it anywhere
      </p>
    {/snippet}
  </BlockingDialog>
{/if}

{#snippet titleRow()}
  <div class="flex min-w-0 items-center gap-2">
    <h2 class="shrink-0 text-base font-semibold text-foreground">{initial.title}</h2>
    {#if project}
      <span class="min-w-0" data-testid="quick-chat-project">
        <Badge class="max-w-full gap-1.5 py-0.5 pl-1.5 pr-0.5 text-secondary">
          <ProjectAvatar name={project.name} avatarUrl={project.avatar_url} icon={project.metadata?.icon}
            color={project.color ?? null} class="h-4 w-4" />
          <span class="truncate">{project.name}</span>
          {#if !initial.lockProject}
            <Button variant="ghost" class="h-5 min-h-0 w-5 rounded-full p-0 text-muted md:min-h-0 md:py-0"
              aria-label={`Start outside ${project.name}`} onclick={clearProject}><X class="h-3 w-3" /></Button>
          {/if}
        </Badge>
      </span>
    {/if}
    <Button variant="ghost" size="icon" class="-mr-2 ml-auto shrink-0 rounded-full text-muted" data-testid="quick-chat-close"
      aria-label="Close" disabled={busy} onclick={onClose}><X class="h-4 w-4" /></Button>
  </div>
{/snippet}

{#snippet form()}
  <div data-testid="quick-chat" data-presentation={phone ? 'sheet' : 'dialog'}>
    {#if initial.description}<p class="mb-2 text-xs text-muted" data-testid="quick-chat-description">{initial.description}</p>{/if}
    {#if error}<p class="mb-2 text-xs text-danger" role="alert">{error}</p>{/if}
    <ChatV2Composer
      bind:value={message}
      bind:attachments
      bind:textarea
      compact
      minRows={phone ? 3 : 2}
      showSend={false}
      busy={busy}
      allowSlashCommands={remote === null}
      showMic={remote === null}
      placeholder="Write a message…"
      ariaLabel="Message to start a new conversation"
      textareaTestId="quick-chat-input"
      onSend={send}
      onFiles={uploadFiles}
      onPaste={(event: ClipboardEvent) => handleClipboardFilePaste(event, uploadFiles).then(() => undefined)}
      onRemoveAttachment={(item: AttachmentRef) => { if (item.local_id) attachmentUploads.cancel(item.local_id); }}
      onRetryAttachment={(item: AttachmentRef) => { if (item.local_id) attachmentUploads.retry(item.local_id); }}
      onSendRecorded={send}
    />
    <div class="mt-3 flex flex-wrap items-center gap-x-2 gap-y-2" data-testid="quick-chat-to">
      <span class="text-xs font-medium text-muted">To</span>
      {@render agentChip()}
      {#if remote}
        <span class="flex min-w-0 items-center gap-1 text-xs text-secondary" data-testid="quick-chat-remote-agent">
          <Globe size={12} class="shrink-0" aria-hidden="true" />
          <span class="min-w-0 [overflow-wrap:anywhere]">{#if remote.is_external}External agent on {remote.instance}{:else}on {remote.instance}, shared by <bdi>{remote.owner_name}</bdi>{/if}</span>
        </span>
      {/if}
      {#if routed && agent}
        <span class="text-xs text-muted" data-testid="quick-chat-auto-hint">chosen automatically</span>
      {/if}
      {#if showProfile}
        <span data-testid="quick-chat-profile">
          <AgentProfileSelect compact allowAuto agents={eligible} {agentId} label="Agent profile"
            bind:value={profile.profileId} bind:mode={profile.mode} disabled={busy} />
        </span>
      {/if}
      {#if !phone}{@render sendButton()}{/if}
    </div>
    {#if phone}<div class="mt-3">{@render sendButton()}</div>{/if}
  </div>
{/snippet}

{#snippet sendButton()}
  <!-- Pressing it must not take focus from the input, or the keyboard closes and the sheet moves under the finger. -->
  <Button variant="primary" size={phone ? 'lg' : 'default'} class={phone ? 'w-full gap-1.5' : 'ml-auto shrink-0 gap-1.5'}
    data-testid="quick-chat-send" disabled={!canSend}
    onpointerdown={(event: PointerEvent) => event.preventDefault()} onclick={() => void send()}>
    <ArrowUp class="h-4 w-4" stroke-width="2.5" />Start conversation
  </Button>
{/snippet}

{#snippet agentChip()}
  <Button variant="ghost" data-testid="quick-chat-agent"
    class="h-9 min-h-0 min-w-0 max-w-[12rem] gap-1.5 bg-raised px-2 py-0 font-medium text-foreground md:min-h-0 md:py-0"
    aria-haspopup="listbox" aria-expanded={pickerOpen}
    aria-label={agent ? `Agent: ${agentName(agent)}${remote ? ` on ${remote.instance}` : ''}. Change agent` : 'Choose agent'}
    disabled={busy || eligible.length === 0}
    onclick={() => { pickerOpen = !pickerOpen; }}>
    {#if agent}
      <AgentAvatar name={agentName(agent)} avatarUrl={agent.avatar_url} draggable={false} class="h-6 w-6 shrink-0 rounded-full text-xs" />
      <span class="min-w-0 truncate" data-testid="quick-chat-agent-name">{agentName(agent)}</span>
    {:else}
      <span class="h-6 w-6 shrink-0 rounded-full bg-inset" aria-hidden="true"></span>
    {/if}
    <ChevronDown class="h-3 w-3 shrink-0 text-muted" />
  </Button>
{/snippet}
