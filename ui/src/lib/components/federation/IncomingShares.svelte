<script lang="ts">
  import { tick, untrack } from 'svelte';
  import Bot from 'lucide-svelte/icons/bot';
  import FileText from 'lucide-svelte/icons/file-text';
  import Folder from 'lucide-svelte/icons/folder';
  import MessageSquare from 'lucide-svelte/icons/message-square';

  import { api, asApiError } from '$lib/api/client';
  import { openQuickChat } from '$lib/chat/quick-chat';
  import Badge from '$lib/components/ui/Badge.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import SharedDocumentStar from '$lib/components/shared-documents/SharedDocumentStar.svelte';
  import { INCOMING_KIND_LABELS, incomingHref, incomingTitle } from '$lib/federation';
  import { auth } from '$lib/stores/auth';
  import { confirmAction } from '$lib/stores/confirm';
  import { formatRelativeTime } from '$lib/time';
  import type { IncomingItem, IncomingItemPage } from '$lib/types/api';
  import RemoteIdentity from './RemoteIdentity.svelte';
  import { onSharesChanged } from './shares-changed';

  /**
   * "From other instances" in Shared with me. Mount it only while federation is active.
   * It lists; it never opens an item, because opening one tells its sender.
   */

  /** A just declined item, with the offer to also block who sent it. */
  interface Declined {
    item: IncomingItem;
    blocked: 'person' | 'instance' | null;
  }

  const PAGE = 50;
  const ICONS = { document: FileText, channel: MessageSquare, agent: Bot, project: Folder };
  const uid = $props.id();

  let waiting = $state<IncomingItem[]>([]);
  let others = $state<IncomingItem[]>([]);
  let cursor = $state<string | null>(null);
  let loaded = $state(false);
  let loadError = $state('');
  let loadingMore = $state(false);
  let declined = $state<Declined[]>([]);
  // One decision at a time per item; errors stay next to the item they belong to.
  let busy = $state<Record<string, boolean>>({});
  let errors = $state<Record<string, string>>({});
  let announcement = $state('');
  let root = $state<HTMLElement>();
  let generation = 0;

  const accepted = $derived(others.filter((item) => item.status === 'accepted'));
  const ended = $derived(others.filter((item) => item.status !== 'accepted'));
  const empty = $derived(loaded && !waiting.length && !others.length && !declined.length);

  const history = (next: string | null, limit = PAGE): Promise<IncomingItemPage> =>
    api.federation.items({ status: ['accepted', 'revoked', 'ended'], limit, cursor: next });

  async function load(): Promise<void> {
    const current = ++generation;
    loadingMore = false;
    try {
      // Waiting items are read on their own, so that none hides on a later page.
      const [pending, rest] = await Promise.all([
        api.federation.items({ status: ['pending'], limit: 100 }),
        // A refresh keeps as much of the list as is on the screen.
        history(null, Math.min(100, Math.max(PAGE, others.length)))
      ]);
      if (current !== generation) return;
      waiting = pending.items;
      others = rest.items;
      cursor = rest.next_cursor;
      loaded = true;
      loadError = '';
    } catch (caught) {
      if (current === generation) loadError = asApiError(caught).message;
    }
  }

  async function showMore(): Promise<void> {
    if (!cursor || loadingMore) return;
    const current = generation;
    loadingMore = true;
    try {
      const page = await history(cursor);
      if (current !== generation) return;
      others = [...others, ...page.items];
      cursor = page.next_cursor;
      loadingMore = false;
    } catch (caught) {
      if (current !== generation) return;
      loadError = asApiError(caught).message;
      loadingMore = false;
    }
  }

  $effect(() => {
    untrack(() => void load());
    const stop = onSharesChanged(() => void load());
    return () => {
      generation += 1;
      stop();
    };
  });

  async function focus(selector: string): Promise<void> {
    await tick();
    root?.querySelector<HTMLElement>(selector)?.focus();
  }

  async function decide(item: IncomingItem, decision: () => Promise<void>): Promise<void> {
    if (busy[item.item_id]) return;
    // Null after a click in browsers that do not focus buttons, which leaves focus alone.
    const control = root?.contains(document.activeElement) ? (document.activeElement as HTMLElement) : null;
    busy[item.item_id] = true;
    delete errors[item.item_id];
    announcement = '';
    try {
      await decision();
      delete busy[item.item_id];
    } catch (caught) {
      const reason = asApiError(caught).message;
      errors[item.item_id] = reason;
      // What the list says may be old: the sender can end a share at any time.
      await load();
      delete busy[item.item_id];
      await tick();
      // The pressed control was disabled meanwhile, or left with its share.
      if (control?.isConnected && !control.matches(':disabled')) control.focus();
      else if (control) await focus('[data-heading]');
      // A share that left the list has no place that shows the reason.
      const id = item.item_id;
      if (!root?.querySelector(`[data-item="${id}"] [role="alert"], [data-declined="${id}"] [role="alert"]`)) announcement = reason;
    }
  }

  function accept(item: IncomingItem): Promise<void> {
    return decide(item, async () => {
      const after = waiting.findIndex((entry) => entry.item_id === item.item_id);
      const updated = await api.federation.acceptItem(item.item_id);
      generation += 1;
      waiting = waiting.filter((entry) => entry.item_id !== item.item_id);
      others = [updated, ...others.filter((entry) => entry.item_id !== item.item_id)];
      announcement = `Accepted “${incomingTitle(item)}”.`;
      // Focus goes to the next decision, or to what was just accepted.
      const next = waiting[after] ?? waiting[0];
      await focus(next ? `[data-item="${next.item_id}"] [data-accept]` : `[data-item="${item.item_id}"] [data-title]`);
      void load();
    });
  }

  function decline(item: IncomingItem): Promise<void> {
    return decide(item, async () => {
      await api.federation.declineItem(item.item_id);
      generation += 1;
      waiting = waiting.filter((entry) => entry.item_id !== item.item_id);
      others = others.filter((entry) => entry.item_id !== item.item_id);
      declined = [{ item, blocked: null }, ...declined];
      announcement = `Declined “${incomingTitle(item)}”.`;
      await focus(`[data-declined="${item.item_id}"]`);
      // The offer to block is usable while the list is read again.
      void load();
    });
  }

  async function remove(item: IncomingItem): Promise<void> {
    const confirmed = await confirmAction({
      title: `Remove “${incomingTitle(item)}”?`,
      message: item.kind === 'channel'
        ? `The conversation ends, and its messages can no longer be read here. ${item.owner.display_name} (${item.owner.handle}) sees that you ended it.`
        : `It leaves your list, and ${item.owner.display_name} (${item.owner.handle}) sees that you declined it. To get it back, they have to share it again.`,
      confirmLabel: 'Remove'
    });
    if (confirmed) await decline(item);
  }

  function block(entry: Declined, scope: 'person' | 'instance'): Promise<void> {
    const { item } = entry;
    return decide(item, async () => {
      await api.federation.addBlock(scope === 'person' ? item.owner.handle : item.owner.instance);
      declined = declined.map((other) => (other.item.item_id === item.item_id ? { item, blocked: scope } : other));
      announcement = scope === 'person' ? `Blocked ${item.owner.handle}.` : `Blocked ${item.owner.instance}.`;
      await focus(`[data-declined="${item.item_id}"]`);
      void load();
    });
  }

  function dismiss(entry: Declined): void {
    declined = declined.filter((other) => other.item.item_id !== entry.item.item_id);
    void focus('[data-heading]');
  }
</script>

{#snippet kindLine(item: IncomingItem, when: string)}
  {@const Icon = ICONS[item.kind]}
  <span class="flex items-center gap-1.5 text-xs text-muted">
    <Icon size={14} class="shrink-0" aria-hidden="true" />
    <span>{INCOMING_KIND_LABELS[item.kind]} · {formatRelativeTime(when)}</span>
  </span>
{/snippet}

<section bind:this={root} class="space-y-4" aria-labelledby={`${uid}-heading`} data-testid="incoming-shares">
  <h2 id={`${uid}-heading`} class="text-lg font-semibold text-strong focus-visible:outline-none" tabindex="-1" data-heading>From other instances</h2>
  <p role="status" class="sr-only">{announcement}</p>

  {#if loadError}
    <div class="flex flex-wrap items-center gap-3">
      <p role="alert" class="text-sm text-danger">Could not load what other instances shared: {loadError}</p>
      <Button variant="secondary" size="sm" onclick={load}>Try again</Button>
    </div>
  {:else if !loaded}
    <p role="status" class="text-sm text-muted">Loading…</p>
  {/if}

  {#each declined as entry (entry.item.item_id)}
    {@const item = entry.item}
    <div role="group" aria-label={`Declined “${incomingTitle(item)}”`} tabindex="-1" data-declined={item.item_id}
      class="space-y-3 rounded-xl border border-separator bg-inset p-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent">
      <p class="line-clamp-3 text-sm font-medium text-foreground [overflow-wrap:anywhere]">Declined “<bdi>{incomingTitle(item)}</bdi>”</p>
      <RemoteIdentity person={item.owner} />
      {#if entry.blocked}
        <p class="text-sm text-secondary">
          {#if entry.blocked === 'person'}This person is blocked.{:else}Everyone on <span class="font-medium [overflow-wrap:anywhere]">{item.owner.instance}</span> is blocked.{/if}
          Nothing more reaches you from there. You can undo this in
          <a class="font-medium text-accent underline underline-offset-2" href="/settings?tab=account">your account settings</a>.
        </p>
        <Button variant="secondary" size="sm" onclick={() => dismiss(entry)}>Done</Button>
      {:else}
        <p id={`${uid}-${item.item_id}-block`} class="text-sm text-secondary">
          Blocking declines everything you have from them, and nothing new reaches you. Blocking
          <span class="[overflow-wrap:anywhere]">{item.owner.instance}</span> does the same for everyone there.
        </p>
        <div class="flex flex-wrap gap-2">
          <Button variant="danger" size="sm" disabled={busy[item.item_id]} aria-describedby={`${uid}-${item.item_id}-block`}
            onclick={() => void block(entry, 'person')}>Block person</Button>
          <Button variant="danger" size="sm" disabled={busy[item.item_id]} aria-describedby={`${uid}-${item.item_id}-block`}
            onclick={() => void block(entry, 'instance')}>Block instance</Button>
          <Button variant="ghost" size="sm" disabled={busy[item.item_id]} onclick={() => dismiss(entry)}>Done</Button>
        </div>
      {/if}
      {#if errors[item.item_id]}<p role="alert" class="text-sm text-danger">{errors[item.item_id]}</p>{/if}
    </div>
  {/each}

  {#if waiting.length}
    <div class="space-y-2">
      <h3 class="text-sm font-semibold text-foreground">Waiting for you <span class="font-normal tabular-nums text-muted">{waiting.length}</span></h3>
      <ul class="grid gap-3 lg:grid-cols-2" aria-label="Waiting for you">
        {#each waiting as item (item.item_id)}
          {@const title = `${uid}-${item.item_id}-title`}
          {@const sender = `${uid}-${item.item_id}-sender`}
          {@const note = `${uid}-${item.item_id}-note`}
          <li class="min-w-0" data-item={item.item_id}>
            <Card class="flex h-full flex-col gap-3 p-4">
            <div class="space-y-1">
              {@render kindLine(item, item.created_at)}
              <!-- Whole, because the person decides about it here. -->
              <h4 id={title} class="text-base font-semibold text-strong [overflow-wrap:anywhere]"><bdi>{incomingTitle(item)}</bdi></h4>
            </div>
            <RemoteIdentity id={sender} person={item.owner} />
            {#if !item.available}
              <p id={note} class="flex flex-wrap items-center gap-2 text-sm text-secondary">
                <Badge class="border-warning-border bg-warning-subtle text-warning">Unavailable</Badge>
                <span class="[overflow-wrap:anywhere]">You can accept it once sharing with {item.owner.instance} resumes.</span>
              </p>
            {/if}
            <div class="mt-auto grid grid-cols-2 gap-2 sm:flex">
              <Button variant="secondary" data-accept disabled={busy[item.item_id] || !item.available}
                aria-describedby={`${title} ${sender}${item.available ? '' : ` ${note}`}`} onclick={() => void accept(item)}>Accept</Button>
              <Button variant="ghost" disabled={busy[item.item_id]} aria-describedby={`${title} ${sender}`} onclick={() => void decline(item)}>Decline</Button>
            </div>
            {#if errors[item.item_id]}<p role="alert" class="text-sm text-danger">{errors[item.item_id]}</p>{/if}
            </Card>
          </li>
        {/each}
      </ul>
    </div>
  {/if}

  {#if accepted.length}
    <div class="space-y-2">
      <h3 class="text-sm font-semibold text-foreground">Accepted</h3>
      <Card class="overflow-hidden">
      <ul class="divide-y divide-separator" aria-label="Accepted">
        {#each accepted as item (item.item_id)}
          {@const title = `${uid}-${item.item_id}-title`}
          {@const sender = `${uid}-${item.item_id}-sender`}
          {@const href = item.available ? incomingHref(item) : null}
          <li class="min-w-0 space-y-2 p-4" data-item={item.item_id}>
            <div class="flex items-start gap-2">
              <div class="min-w-0 flex-1 space-y-1">
                {@render kindLine(item, item.updated_at)}
                <h4 id={title} class="line-clamp-3 text-sm font-semibold [overflow-wrap:anywhere]">
                  {#if href}
                    <!-- Not preloaded on hover: opening the item tells its sender. -->
                    <a data-title {href} data-sveltekit-preload-data="off" class="text-accent underline-offset-2 hover:underline"><bdi>{incomingTitle(item)}</bdi></a>
                  {:else}
                    <span data-title tabindex="-1" class={item.available ? 'text-strong' : 'text-muted'}><bdi>{incomingTitle(item)}</bdi></span>
                  {/if}
                </h4>
              </div>
              <span class="-mr-2 -mt-2 flex shrink-0 items-center">
                {#if item.kind === 'document'}<SharedDocumentStar {item} onChange={(changed) => { others = others.map((entry) => (entry.item_id === changed.item_id ? changed : entry)); }} />{/if}
                <Button variant="ghost" size="sm" disabled={busy[item.item_id]} aria-describedby={`${title} ${sender}`}
                  onclick={() => void remove(item)}>Remove</Button>
              </span>
            </div>
            <RemoteIdentity id={sender} person={item.owner} />
            {#if item.agent_id && item.available && $auth.user?.role !== 'viewer'}
              <Button variant="secondary" size="sm" aria-describedby={`${title} ${sender}`}
                onclick={() => openQuickChat({ agentId: item.agent_id ?? undefined, projectId: null })}>Start a chat</Button>
            {/if}
            {#if !item.available}
              <p class="flex flex-wrap items-center gap-2 text-sm text-secondary">
                <Badge class="border-warning-border bg-warning-subtle text-warning">Unavailable</Badge>
                <span class="[overflow-wrap:anywhere]">Sharing with {item.owner.instance} is paused here. It comes back when sharing resumes.</span>
              </p>
            {/if}
            {#if errors[item.item_id]}<p role="alert" class="text-sm text-danger">{errors[item.item_id]}</p>{/if}
          </li>
        {/each}
      </ul>
      </Card>
    </div>
  {/if}

  {#if ended.length}
    <div class="space-y-2">
      <h3 class="text-sm font-semibold text-muted">No longer shared</h3>
      <ul class="divide-y divide-separator rounded-xl border border-dashed border-separator" aria-label="No longer shared">
        {#each ended as item (item.item_id)}
          <li class="min-w-0 space-y-1 px-4 py-3 text-muted" data-item={item.item_id}>
            {@render kindLine(item, item.updated_at)}
            <h4 class="line-clamp-2 text-sm [overflow-wrap:anywhere]"><bdi>{incomingTitle(item)}</bdi></h4>
            <p class="text-xs">
              {item.status === 'revoked' ? 'Sharing stopped by' : 'Ended, was shared by'} <bdi class="[overflow-wrap:anywhere]">{item.owner.display_name}</bdi>
              <span class="[overflow-wrap:anywhere]">({item.owner.handle})</span>
            </p>
            {#if errors[item.item_id]}<p role="alert" class="text-sm text-danger">{errors[item.item_id]}</p>{/if}
          </li>
        {/each}
      </ul>
    </div>
  {/if}

  {#if cursor}
    <Button variant="secondary" size="sm" disabled={loadingMore} onclick={showMore}>{loadingMore ? 'Loading…' : 'Show more'}</Button>
  {/if}

  {#if empty && !loadError}
    <p class="rounded-xl border border-dashed border-separator px-4 py-6 text-center text-sm text-muted">
      Nothing from other instances. What people on another Cognis share with you appears here.
    </p>
  {/if}
</section>
