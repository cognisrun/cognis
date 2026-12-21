<script lang="ts">
  import ActivityAvatar from '$lib/components/ActivityAvatar.svelte';
  import TopicIcon from '$lib/components/TopicIcon.svelte';
  import WaitingRefreshStatus from '$lib/components/WaitingRefreshStatus.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import ExpandableRows from './ExpandableRows.svelte';
  import HomeSectionHeader from './HomeSectionHeader.svelte';
  import { conversationActivityState } from '$lib/conversation-activity';
  import { formatActivityTime } from '$lib/dashboard/activity-time';
  import {
    conversationRowState, RECENT_CONVERSATIONS_LIMIT, RECENT_CONVERSATIONS_LIMIT_PHONE, recentConversations,
  } from '$lib/dashboard/home';
  import { desktopLists } from '$lib/dashboard/desktop-lists';
  import { flip } from 'svelte/animate';
  import { api, asApiError } from '$lib/api/client';
  import { isChatKeptInDock, setChatKeptInDock } from '$lib/dashboard/dock-chat-pin';
  import { userPreferences } from '$lib/stores/userPreferences';
  import { addToast } from '$lib/stores/toasts';
  import RowMenuSheet, { type RowMenuOption } from './RowMenuSheet.svelte';
  import SwipeRow from './SwipeRow.svelte';
  import { hscroll } from '$lib/dashboard/hscroll';
  import { inOrder } from '$lib/dashboard/stable-order';
  import { createStableList, flipOptions } from '$lib/dashboard/stable-list.svelte';
  import { canExpandList, listRows } from '$lib/dashboard/list-bound';
  import { HOME_HEADER_ACTION, HOME_ROW } from '$lib/dashboard/row-style';
  import { chatWork } from '$lib/stores/chatWork';
  import type { Agent, Conversation } from '$lib/types/api';

  /**
   * Topic and project conversations by last activity. The agents' direct chats live in the agents strip,
   * not here. A row says what it is waiting for only when that matters, and "Pinned" when the dock keeps it.
   */
  let {
    class: className = '', conversations, waitingConversations = [], waitingError = null, waitingScope = '', agents = [],
    loading = false, error = null, openConversationId = null, openConversationIds = [],
    hasMore = false, loadingMore = false, loadMoreError = null, loadMoreStalled = false,
    onOpenConversation, onNewChat, onLoadMore = () => undefined, onRetry = () => undefined,
  } = $props<{
    conversations: Conversation[] | null;
    waitingConversations?: Conversation[];
    waitingError?: string | null;
    waitingScope?: string;
    agents?: Agent[];
    loading?: boolean;
    error?: string | null;
    openConversationId?: string | null;
    openConversationIds?: string[];
    /** The server has older conversations than the ones loaded. */
    hasMore?: boolean;
    loadingMore?: boolean;
    loadMoreError?: string | null;
    /** The last page failed (even when the message is hidden by the connection banner): no automatic paging until retried. */
    loadMoreStalled?: boolean;
    onOpenConversation: (conversationId: string) => void;
    onNewChat?: () => void;
    onLoadMore?: () => void;
    onRetry?: () => void;
  } & { class?: string }>();

  const backgroundWork = $derived($chatWork);
  const dockPins = $derived($userPreferences.display.dock_pins);
  const kept = (conversationId: string): boolean => isChatKeptInDock(dockPins, conversationId);
  const proposedRows = $derived(recentConversations({ conversations: conversations ?? [], waiting: waitingConversations }));
  // Rows sort by last message: a read that changes the order moves them only when nobody is looking.
  const list = createStableList(() => proposedRows.map((row) => row.conversation_id));
  const rows = $derived(inOrder(proposedRows, (row) => row.conversation_id, list.keys));
  // Five rows on a phone (below the md breakpoint, like the Work card), six elsewhere; Show more scrolls the rest.
  let width = $state(1024);
  let expanded = $state(false);
  const DESKTOP_ROWS = 6;
  const limit = $derived(width < 768 ? RECENT_CONVERSATIONS_LIMIT_PHONE : RECENT_CONVERSATIONS_LIMIT);
  // On a desktop layout the card scrolls its rows in place at once; the count says there are more than fit.
  const visible = $derived(listRows(rows, limit, expanded || $desktopLists));
  let scrolls = $state(false);
  const showCount = $derived($desktopLists && !error && (scrolls || hasMore));

  // Swipe right opens the chat; swipe left (or a long press) offers what applies: keep the chat in the dock
  // (or take it out) and mark it as read. One action runs at once; two open a sheet.
  let menuConversation = $state<Conversation | null>(null);
  function actionsFor(conversation: Conversation): RowMenuOption[] {
    return [
      { id: 'dock', label: kept(conversation.conversation_id) ? 'Remove from Dock' : 'Keep in Dock' },
      ...(conversation.has_unread ? [{ id: 'read', label: 'Mark as read' }] : []),
    ];
  }
  const menuOptions = $derived<RowMenuOption[]>(menuConversation ? actionsFor(menuConversation) : []);
  async function choose(id: string): Promise<void> {
    const conversation = menuConversation;
    if (!conversation) return;
    if (id === 'dock') {
      await setChatKeptInDock(conversation.conversation_id, !kept(conversation.conversation_id), conversation.title);
      return;
    }
    try {
      await api.conversations.markRead(conversation.conversation_id);
    } catch (failure) {
      addToast(asApiError(failure).message || 'Could not do that.', 'error');
    }
  }

  const agentFor = (agentId: string): Agent | undefined => agents.find((agent: Agent) => agent.agent_id === agentId);
  const tone: Record<string, string> = { attention: 'text-accent font-semibold', running: 'text-info', quiet: 'text-muted' };
</script>

<svelte:window bind:innerWidth={width} />

<RowMenuSheet open={menuConversation !== null} label="Conversation actions" subtitle={menuConversation?.title ?? 'Untitled conversation'}
  options={menuOptions} onSelect={(id) => void choose(id)} onClose={() => { menuConversation = null; }} />

<section class={`min-w-0 ${className}`} aria-label="Recent conversations" data-testid="dashboard-conversations-section" use:list.attach>
  <HomeSectionHeader title="Recent conversations" count={showCount ? rows.length : null} countMore={hasMore} href="/chat" linkLabel="All chats" linkTestId="dashboard-conversations-see-all">
    {#if onNewChat}
      <Button variant="link" size="inline" class={`ml-auto mr-3 ${HOME_HEADER_ACTION}`} data-testid="dashboard-conversations-new" onclick={onNewChat}>New chat</Button>
    {/if}
  </HomeSectionHeader>

  <WaitingRefreshStatus error={waitingError} scope={waitingScope} onRetry={onRetry} />

  {#if error}
    <p class="rounded-2xl border border-warning-border bg-warning-subtle p-3 text-sm text-warning" role="alert" data-testid="dashboard-conversations-error">
      Could not load conversations: {error}
      <Button class="ml-2" size="sm" variant="secondary" onclick={onRetry}>Try again</Button>
    </p>
  {:else if loading && !conversations && waitingConversations.length === 0}
    <p class="text-sm text-quiet">Loading conversations…</p>
  {:else}
    <Card class="min-w-0 overflow-hidden">
      {#if visible.length}
        <ExpandableRows bind:expanded bind:overflowing={scrolls} canExpand={canExpandList(rows.length, limit, hasMore)} {hasMore} {loadingMore} stalled={loadMoreStalled} onNearEnd={onLoadMore}
          label="All recent conversations" testId="dashboard-conversations-more" rows={DESKTOP_ROWS}>
        <ul class="divide-y divide-separator" data-testid="dashboard-conversations-recent-list" aria-label="Recent conversations">
          {#each visible as conversation (conversation.conversation_id)}
            {@const agent = agentFor(conversation.agent_id)}
            {@const state = conversationRowState(conversation, backgroundWork)}
            {@const actions = actionsFor(conversation)}
            <li data-testid={`dashboard-conversation-row-${conversation.conversation_id}`} animate:flip={flipOptions()}>
              <SwipeRow right={{ label: 'Open conversation', tone: 'accent' }}
                left={actions.length ? { label: actions.length === 1 ? actions[0].label : 'Conversation actions', tone: 'warning' } : null}
                onright={() => onOpenConversation(conversation.conversation_id)}
                onleft={() => { menuConversation = conversation; }} onmenu={actions.length ? () => { menuConversation = conversation; } : undefined}>
              <Button variant="ghost" size="inline" class={`${HOME_ROW} w-full`} onclick={() => onOpenConversation(conversation.conversation_id)}>
                <ActivityAvatar
                  name={conversation.agent_display_name ?? agent?.display_name ?? conversation.agent_id}
                  avatarUrl={conversation.agent_avatar_url ?? agent?.avatar_url ?? null}
                  state={conversationActivityState(conversation, {
                    backgroundWork,
                    open: conversation.conversation_id === openConversationId
                      || openConversationIds.includes(conversation.conversation_id),
                  })}
                  class="h-8 w-8"
                />
                <span class="min-w-0 flex-1" use:hscroll>
                  <span class="flex items-center gap-1.5">
                    <TopicIcon icon={conversation.icon} title={conversation.title} />
                    <span class="whitespace-nowrap text-sm font-medium text-strong">{conversation.title ?? 'Untitled conversation'}</span>
                  </span>
                  <span class="block whitespace-nowrap text-xs text-muted">
                    {#if state.label}<span class={tone[state.tone]} data-testid={`dashboard-conversation-state-${conversation.conversation_id}`}>{state.label}</span> · {/if}
                    {#if kept(conversation.conversation_id)}<span data-testid={`dashboard-conversation-pinned-${conversation.conversation_id}`}>Pinned</span> · {/if}
                    {#if conversation.project_name}{conversation.project_name} · {/if}
                    {formatActivityTime(conversation.last_message_at)}
                  </span>
                </span>
              </Button>
              </SwipeRow>
            </li>
          {/each}
        </ul>
        </ExpandableRows>
        {#if loadMoreError}
          <p class="border-t border-separator px-3 py-2 text-sm text-warning" role="alert">
            Could not load more conversations: {loadMoreError}
            <Button class="ml-2" size="sm" variant="secondary" onclick={onLoadMore}>Try again</Button>
          </p>
        {/if}
      {:else}
        <p class="px-3 py-3 text-sm text-muted">No conversations yet.</p>
      {/if}
    </Card>
  {/if}
</section>
