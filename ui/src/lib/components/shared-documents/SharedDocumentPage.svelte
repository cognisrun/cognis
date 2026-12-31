<script lang="ts">
  import { untrack } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import { chosenPanel } from '$lib/components/document/panel-preferences';
  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import { ApiError } from '$lib/api/client';
  import { apiUrl } from '$lib/config';
  import { phonePageDocument } from '$lib/dashboard/phone-dock';
  import { documentReturn, documentReturnHref, documentReturnLabel, leaveDocument } from '$lib/navigation/document-return';
  import { auth } from '$lib/stores/auth';
  import { accessEnded, isAnswerFile, SharedDocumentClient, type SharedSource } from '$lib/shared-documents';
  import type { IncomingItem } from '$lib/types/api';
  import SharedDocumentReader from './SharedDocumentReader.svelte';
  import SharedDocumentStar from './SharedDocumentStar.svelte';

  /**
   * One document that a person on another Cognis instance shared with the reader: a page, or `windowed`
   * the content of a dashboard window, which hears the `onTitle` of its document. It shows the `revision` that is
   * asked for, or the current one, and `onRevision` hears which one the reader wants instead.
   */
  let { itemId, revision = null, onRevision, windowed = false, onTitle, sidebarOpen = false, onSidebarChange }: {
    itemId: string; revision?: string | null; onRevision: (contentRef: string | null) => void;
    windowed?: boolean; onTitle?: (title: string) => void;
    /** The window owns the state of the side panel. A page opens it as the reader left it in the last document. */
    sidebarOpen?: boolean; onSidebarChange?: (open: boolean) => void;
  } = $props();
  let pagePanelOpen = $state(chosenPanel('details') ?? false);
  let item = $state<IncomingItem | null>(null);
  let source = $state<SharedSource | null>(null);
  let problem = $state<{ kind: 'ended' | 'unavailable' | 'unusable' | 'missing' | 'revision'; message: string } | null>(null);
  let busy = $state(false);
  let retry = $state(0);
  let epoch = 0;

  // A window hands over a new object with the same ID whenever it moves or gets a title. Only another ID is another document.
  const id = $derived(itemId);
  const wanted = $derived(revision);
  const client = $derived(new SharedDocumentClient(id, () => { void ended(); }, wanted));
  const canAccept = $derived($auth.user?.role !== 'viewer');
  const owner = $derived(item?.owner);
  const title = $derived(source?.title || item?.title || 'Shared document');
  const back = $derived(documentReturnHref($documentReturn, '/library'));

  $effect(() => {
    if (!item) return;
    if (windowed) {
      const name = title;
      untrack(() => onTitle?.(name));
      return;
    }
    // The page's document names the phone bar's open item for it.
    phonePageDocument.set({ pathname: page.url.pathname, title, icon: null, appConfigurationId: null });
    return () => phonePageDocument.set(null);
  });

  async function ended() {
    const current = epoch;
    source = null;
    problem = { kind: 'ended', message: '' };
    // The title and owner stay as they were known last.
    const latest = await client.open().catch(() => null);
    if (current === epoch && latest) item = latest;
  }

  async function load(reader: SharedDocumentClient) {
    const current = ++epoch;
    problem = null;
    try {
      const opened = await reader.open();
      if (current !== epoch) return;
      item = opened;
      if (opened.kind !== 'document') { problem = { kind: 'missing', message: '' }; return; }
      if (opened.status === 'pending') return;
      if (opened.status !== 'accepted') { problem = { kind: 'ended', message: '' }; return; }
      if (!opened.available) { problem = { kind: 'unavailable', message: '' }; return; }
      const read = await reader.source();
      if (current !== epoch) return;
      // It is the current one, so the page follows the document as it does without an address of its own.
      if (wanted && read.is_latest) { onRevision(null); return; }
      source = read;
    } catch (caught) {
      if (current !== epoch || accessEnded(caught)) return;
      const status = caught instanceof ApiError ? caught.status : 0;
      const message = caught instanceof Error ? caught.message : '';
      problem = { kind: status === 404 ? wanted && item ? 'revision' : 'missing' : status === 502 ? 'unusable' : 'unavailable', message };
    }
  }

  $effect(() => {
    const reader = client;
    void retry;
    untrack(() => { source = null; void load(reader); });
    return () => { epoch++; };
  });

  async function accept() {
    busy = true;
    try {
      await client.accept();
      retry++;
    } catch (caught) {
      problem = { kind: accessEnded(caught) ? 'ended' : 'unavailable', message: caught instanceof Error ? caught.message : '' };
    } finally { busy = false; }
  }
</script>

<svelte:head>{#if !windowed}<title>{item?.title || 'Shared document'} · Library · Cognis</title>{/if}</svelte:head>

{#snippet card(title: string, text: string, actions?: import('svelte').Snippet)}
  <div class="mx-auto mt-6 w-full max-w-lg" data-testid="shared-document-state" role={actions ? undefined : 'status'}><Card class="p-6">
    <h1 class="break-words text-lg font-semibold text-foreground">{title}</h1>
    <p class="mt-2 break-words text-sm leading-6 text-secondary">{text}</p>
    {#if actions}<div class="mt-4 flex flex-wrap gap-2">{@render actions()}</div>{/if}
  </Card></div>
{/snippet}
{#snippet tryAgain()}<Button onclick={() => retry++}>Try again</Button>{/snippet}
{#snippet currentRevision()}<Button onclick={() => onRevision(null)}>Open the current one</Button>{/snippet}
{#snippet acceptance()}
  {#if canAccept}<Button disabled={busy} onclick={() => void accept()}>{busy ? 'Accepting…' : 'Accept'}</Button>{/if}
  {#if !windowed}<Button variant="secondary" onclick={() => void goto('/library')}>Not now</Button>{/if}
{/snippet}

<section class="mx-auto flex h-full min-h-0 w-full max-w-[1500px] flex-col" data-testid="shared-document-page">
  <div class={`flex min-h-11 flex-wrap items-center gap-x-4 gap-y-1 py-1 ${windowed ? 'px-4' : 'pr-1'}`}>
    {#if !windowed}
      <a href={back} data-testid="document-return" class="inline-flex min-h-10 items-center text-sm text-accent hover:underline"
        onclick={(event) => {
          if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          leaveDocument({});
        }}>← {documentReturnLabel(back)}</a>
    {/if}
    {#if item?.status === 'accepted' && !isAnswerFile(item.item_id)}<span class="order-last ml-auto"><SharedDocumentStar {item} onChange={value => { item = value; }} /></span>{/if}
    {#if owner}
      <p class="flex min-w-0 flex-1 basis-60 items-center gap-2 text-sm text-secondary" data-testid="shared-document-origin">
        <span aria-hidden="true" class="shrink-0"><AgentAvatar name={owner.display_name} avatarUrl={owner.avatar_url ? apiUrl(owner.avatar_url) : null} draggable={false} class="h-6 w-6 rounded-full text-xs" /></span>
        <span class="min-w-0 break-words">Shared by <span class="text-foreground">{owner.display_name}</span> <span class="break-all">{owner.handle}</span></span>
      </p>
    {/if}
  </div>
  {#if problem?.kind === 'ended'}
    {@render card('No longer shared', item?.status === 'declined'
      ? `You declined “${item.title}”. Ask ${owner?.display_name ?? 'its owner'} to share it again if you need it.`
      : `${owner?.display_name ?? 'The owner'} stopped sharing “${item?.title || 'this document'}” with you.`)}
  {:else if problem?.kind === 'missing'}
    {@render card('Document not found', 'Check the address, or ask the person who shared it.')}
  {:else if problem?.kind === 'revision'}
    {@render card('Revision not available', `${owner?.display_name ?? 'The owner'} removed this revision of the document.`, currentRevision)}
  {:else if problem?.kind === 'unusable'}
    {@render card('This document cannot be shown', problem.message, tryAgain)}
  {:else if problem}
    {@render card('Not available right now', `${owner ? `No answer from ${owner.instance}, or sharing with it is paused.` : problem.message || 'The document could not be loaded.'} Try again later.`, tryAgain)}
  {:else if item?.status === 'pending'}
    {@render card(item.title || 'Shared document', `${owner?.display_name ?? 'Somebody'} on ${owner?.instance ?? 'another Cognis'} shared this document with you. Accept it to open it.`, acceptance)}
  {:else if source && item}
    <div class="min-h-0 flex-1">
      {#key client}<SharedDocumentReader {client} {item} {source} pinned={wanted !== null} onReload={() => retry++} {onRevision}
        bind:detailsOpen={() => windowed ? sidebarOpen : pagePanelOpen, open => { if (windowed) onSidebarChange?.(open); else pagePanelOpen = open; }} />{/key}
    </div>
  {:else}<p role="status" class="py-10 text-sm text-muted">Loading document…</p>{/if}
</section>
