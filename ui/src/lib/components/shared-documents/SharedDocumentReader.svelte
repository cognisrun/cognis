<script lang="ts">
  import { onMount, setContext, tick, untrack, type Snippet } from 'svelte';
  import { beforeNavigate } from '$app/navigation';
  import { toStore, writable } from 'svelte/store';
  import { api, ApiError } from '$lib/api/client';
  import Info from 'lucide-svelte/icons/info';
  import Search from 'lucide-svelte/icons/search';
  import { portal } from '$lib/actions/portal';
  import ArtifactPreviewContent from '$lib/components/ArtifactPreviewContent.svelte';
  import AttachmentSaveButton from '$lib/components/AttachmentSaveButton.svelte';
  import CompactHeaderActions from '$lib/components/CompactHeaderActions.svelte';
  import DeliverableAudio from '$lib/components/DeliverableAudio.svelte';
  import DocumentToolbar from '$lib/components/document/DocumentToolbar.svelte';
  import { getHostedWindow } from '$lib/components/document/hosted-window';
  import { rememberPanel } from '$lib/components/document/panel-preferences';
  import { provideContentsBridge } from '$lib/components/document/toolbar-bridge';
  import FeedbackComments from '$lib/components/feedback/FeedbackComments.svelte';
  import FeedbackIndicator from '$lib/components/feedback/FeedbackIndicator.svelte';
  import FeedbackInline from '$lib/components/feedback/FeedbackInline.svelte';
  import FeedbackSourceProvider from '$lib/components/feedback/FeedbackSourceProvider.svelte';
  import FeedbackWorkspace from '$lib/components/feedback/FeedbackWorkspace.svelte';
  import DocumentSidebar from '$lib/components/library/DocumentSidebar.svelte';
  import RevisionSwitcher from '$lib/components/RevisionSwitcher.svelte';
  import RichDeliverable from '$lib/components/rich/RichDeliverable.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { DOCUMENT_ACTION_CLIENT, type DocumentActionClient } from '$lib/components/rich/actions';
  import { DOCUMENT_CHAT_CLIENT, type DocumentChatClient, type DocumentChatDock } from '$lib/components/rich/document-chat';
  import { DOCUMENT_DATA_CLIENT, type DocumentChange, type DocumentDataClient } from '$lib/components/rich/live-data';
  import { previewKind, type AttachmentPreviewKind } from '$lib/attachments/preview';
  import { withoutDocumentChatV2 } from '$lib/document-sharing-context';
  import { revisionLabel } from '$lib/deliverable-revisions';
  import { requestFind } from '$lib/find';
  import { surfaceIdentity } from '$lib/feedback/annotations/surface-identity';
  import { locateThread, NOT_LOCATED, readDiscussions, sameSource, threadHighlights } from '$lib/feedback/discussions';
  import type { FeedbackPresentationPort, FeedbackPresentationState } from '$lib/feedback/presentation';
  import { FeedbackPresenterSession, registerPresenterAdapter } from '$lib/feedback/presenter-session';
  import { Replies, type ReplyDrafts } from '$lib/feedback/replies';
  import { createScopedTextResolver } from '$lib/feedback/scoped-text';
  import type {
    FeedbackAnchor, FeedbackAnchorCandidate, FeedbackAnnotationAdapter, FeedbackMode, FeedbackSurfaceBinding, FeedbackThread, ResolvedFeedbackSource,
  } from '$lib/feedback/types';
  import { formatLabel } from '$lib/library';
  import { FOREIGN_VIEW_CONSENT, type ForeignViewConsent } from '$lib/rich-custom/foreign';
  import { registerPageLeaveGuard } from '$lib/navigation/document-return';
  import { isAnswerFile, sharedDocumentHref, type SharedDocumentClient, type SharedSource } from '$lib/shared-documents';
  import { isRichPhoneViewport } from '$lib/stores/viewport';
  import type { IncomingItem } from '$lib/types/api';
  import ForeignHtmlPreview from './ForeignHtmlPreview.svelte';

  /** The normal document viewer over the routes for one shared item, with its discussions and chat. */
  let { client, item, source: shown, pinned, detailsOpen = $bindable(false), onReload, onRevision }: {
    client: SharedDocumentClient; item: IncomingItem; source: SharedSource;
    /** Whether the reader asked for this revision. Otherwise the page follows the current one. */
    pinned: boolean;
    /** Whether the side panel with the details, the comments and the chat is open. */
    detailsOpen?: boolean; onReload: () => void;
    /** Open an older revision, or with null the current one. */
    onRevision: (contentRef: string | null) => void;
  } = $props();
  let root = $state<HTMLElement>();
  const contents = provideContentsBridge();
  const rich = $derived(shown.format === 'rich' && !!shown.rich_payload);
  const title = $derived(shown.title);
  const kind = $derived.by((): AttachmentPreviewKind | 'image' | null => {
    if (shown.format === 'image' || shown.format === 'pdf' || shown.format === 'html') return shown.format;
    if (shown.format === 'binary' || shown.content === null) return null;
    if (shown.format === 'markdown') return 'markdown';
    const known = previewKind({ filename: title, mime_type: shown.mime_type });
    return known === 'markdown' || known === 'csv' || known === 'mermaid' ? known : 'text';
  });
  const searchable = $derived(!rich && ['text', 'markdown', 'csv', 'mermaid', 'pdf'].includes(kind ?? ''));
  // Deliverables are exported; a file is saved as it is.
  const exported = $derived(shown.content_ref.startsWith('dlv_'));

  // --- The viewer's clients: nothing in it may ask this instance for a document by the owner's ID. ---
  const data = untrack(() => client.data()); // The page makes a new reader for another item.
  /** The revision on the page, and its place in the history. A live document moves on to the next one by itself. */
  let displayed = $state.raw(untrack(() => shown.content_ref));
  let place = $state.raw(untrack(() => ({ id: shown.content_ref, revision: shown.revision, latest: shown.latest_revision })));
  /** Discussions are about the revision that the reader sees, also when there is a newer one meanwhile. */
  const about = () => client.at(displayed);
  /** Tells a viewer that follows the document to read it again, and when it last heard something. */
  let announce: ((event: DocumentChange) => void) | null = null;
  let lastNews = 0;
  setContext<DocumentDataClient>(DOCUMENT_DATA_CLIENT, {
    ...data,
    watch: changed => {
      announce = changed;
      lastNews = Date.now();
      const stop = data.watch(event => { lastNews = Date.now(); changed(event); });
      return () => { announce = null; stop(); };
    },
  });
  /** The viewer shows another revision now, so comments must point into that one. */
  async function follow(ref: string) {
    if (ref === displayed) return;
    displayed = ref;
    void resolve();
    const all = await client.revisions().catch(() => []);
    const here = all.find(revision => revision.content_ref === ref);
    if (here && ref === displayed) place = { id: ref, revision: here.revision, latest: all[0].revision };
  }
  setContext<DocumentActionClient>(DOCUMENT_ACTION_CLIENT, untrack(() => client.actions()));
  const audio = untrack(() => client.audio());
  setContext<DocumentChatClient>(DOCUMENT_CHAT_CLIENT, untrack(() => client.chat()));
  // The app's own chat renderer reads conversations of this instance, and this one is not here.
  withoutDocumentChatV2();

  // --- Custom views: what the reader started once starts by itself, on every device. ---
  const consented = writable(untrack(() => item.custom_views_allowed));
  setContext<ForeignViewConsent>(FOREIGN_VIEW_CONSENT, {
    given: consented,
    give: () => {
      if (!item.custom_views_allowed) void api.federation.updateItem(item.item_id, { custom_views_allowed: true }).catch(() => {
        // Not remembered, so the reader is asked again next time.
      });
      consented.set(true);
    },
  });

  // --- Comments ---
  const presenter = new FeedbackPresenterSession();
  const presentation = presenter.state;
  const adapters = new Map<string, FeedbackAnnotationAdapter>();
  let source = $state.raw<ResolvedFeedbackSource | null>(null);
  /** The newest proof of the source, for what is sent. `source` keeps the one that open lists and marks began with. */
  let proof = '';
  let resolveText = $state<FeedbackSurfaceBinding['resolveTextScope'] | null>(null);
  let threads = $state<FeedbackThread[]>([]);
  let next = $state<string | null>(null);
  let mode = $state<FeedbackMode>('view');
  let candidate = $state<FeedbackAnchorCandidate | null>(null);
  /** The source on which the comment was begun. It is about that one, also when the page has moved on meanwhile. */
  let begun = $state.raw<ResolvedFeedbackSource | null>(null);
  /** Whether the place of the comment is one on the page. Two revisions can have the same content. */
  const placed = $derived(begun?.source.kind === 'document' && source?.source.kind === 'document' && begun.source.content_ref === source.source.content_ref);
  /** Whether the source is the revision that the page shows. It follows a moment later when the document moves on. */
  const current = $derived(source?.source.kind === 'document' && source.source.content_ref === displayed);
  /** The reader wants to comment on the document, and its source is not `current` yet. */
  let waiting = false;
  let selected = $state<string | null>(null);
  let body = $state('');
  let replyDrafts = $state.raw<ReplyDrafts>({});
  // What was sent and not confirmed. It is repeated unchanged, so a lost answer stores nothing twice.
  let pending = $state<{ key: string; revision: string; anchor: FeedbackAnchor; body: string } | null>(null);
  const replies = new Replies({
    post: (thread, key, value) => client.reply(thread, key, value),
    refresh: () => showSaved(),
    changed: drafts => { replyDrafts = drafts; },
    fail: text => { error = text; },
  });
  const unsent = $derived(!!(body || pending || Object.keys(replyDrafts).length));
  let opened = $state(false);
  let view = $state<FeedbackPresentationState['view']>('threads');
  let saving = $state(false);
  let error = $state('');
  let disposed = false;
  // Discussions in which somebody else wrote last.
  const answered = $derived(threads.filter(thread => thread.state === 'open' && thread.entries.at(-1)?.author.is_self === false).length);
  const canComment = $derived(source?.capabilities.comment === true);
  const context = { kind: 'standalone' as const };
  const message = (caught: unknown, fallback: string) => caught instanceof Error ? caught.message : fallback;
  function assertCurrent() { if (disposed || !source) throw new Error('This document is no longer open.'); }

  /** Another source closes what was open about the one before. This is done when the reader has their list or input back. */
  let reopened: Promise<void> = Promise.resolve();
  /** Whether the owner removed the revision on the page. On return to it the page says what there is instead. */
  let removed = false;
  async function resolve() {
    const ref = displayed, asked = about();
    try {
      const value = await asked.resolve();
      await reopened;
      if (disposed || ref !== displayed) return;
      // Pages of an HTML file are shown without scripts, so nothing in them can be pointed at.
      const permitted = value.permitted_locator_kinds.filter(name => name !== 'html');
      const resolved = { ...value, context, permitted_locator_kinds: permitted };
      proof = value.source_token;
      if (!sameSource(source, resolved)) {
        resolveText = createScopedTextResolver({ source: value.source, context, content_digest: value.content_digest },
          () => source && { source: source.source, context, content_digest: source.content_digest },
          wanted => asked.text(wanted), assertCurrent);
        const { surface, composer } = $presentation, moved = !!source && value.capabilities.comment;
        source = resolved;
        if (moved) reopened = tick().then(() => {
          if (composer) presenter.compose(); else if (surface && surface !== 'compose') presenter.open(surface);
        });
      }
      await reopened;
      error = ''; removed = false;
      if (waiting) {
        waiting = false;
        if (current) port.commentWhole?.();
      }
      if (value.capabilities.comment) await refresh();
    } catch (caught) {
      if (disposed || ref !== displayed) return;
      waiting = false;
      removed = caught instanceof ApiError && caught.code === 'revision_not_found';
      error = message(caught, 'Comments are not available right now.');
    }
  }
  let reading = 0;
  async function refresh() {
    const own = ++reading;
    const asked = about();
    const found = await readDiscussions(cursor => asked.threads(cursor), threads.length);
    // A read that began later knows more.
    if (disposed || own !== reading) return;
    threads = found.threads;
    next = found.next;
  }
  async function more() {
    if (!next) return;
    const own = ++reading;
    const page = await about().threads(next);
    if (disposed || own !== reading) return;
    threads = [...threads, ...page.items];
    next = page.next_cursor;
  }
  /** On return to the tab: whether the access still holds, and whether there is something newer. */
  async function revalidate() {
    // Without an answer the file stays as it is.
    if (isAnswerFile(item.item_id)) { await client.recheck().catch(() => undefined); return; }
    await resolve();
    if (disposed) return;
    // Only here, at the reader's own pace: else the other instance could have the page read without an end.
    if (removed && !unsent) { onReload(); return; }
    if (pinned || source?.source.kind !== 'document') return;
    const newest = source.latest_content_ref ?? displayed;
    if (announce) {
      // After a while without news there may be no stream, so what is there now is read.
      if (newest === displayed && Date.now() - lastNews < 60_000) return;
      lastNews = Date.now();
      announce({ head_id: newest, heads: { '': `returned:${lastNews}` } });
    } else if (newest !== displayed && !unsent) onReload();
  }
  onMount(() => {
    window.addEventListener('focus', revalidate);
    let stop = () => {};
    // Nobody can comment on a file of an answer.
    if (!isAnswerFile(item.item_id)) {
      void resolve();
      // Without an answer the list stays as it is. The next change or a return to the page reads it again.
      stop = client.watch(event => {
        if (!event.comments_changed) return;
        if (canComment) void refresh().catch(() => undefined);
        // Who may not read them hears of them when this has changed.
        else void resolve();
      });
    }
    return () => { disposed = true; stop(); window.removeEventListener('focus', revalidate); presenter.invalidate(); adapters.clear(); };
  });

  async function save() {
    const subject = begun;
    if (subject?.source.kind !== 'document' || saving || (!body.trim() && !pending)) return;
    saving = true; error = '';
    try {
      if (!pending) {
        const revision = subject.source.content_ref, written = body;
        const locator = $state.snapshot(candidate?.locator) ?? { kind: 'whole' as const };
        // Only the proof of the revision on the page is kept fresh.
        const source_token = placed ? proof : (await client.at(revision).resolve()).source_token;
        pending = { key: crypto.randomUUID(), body: written, revision,
          anchor: { schema_version: 1, source_token, content_digest: subject.content_digest, locator } };
      }
      const sent = $state.snapshot(pending);
      const stored = await client.at(sent.revision).comment(sent.key, sent.anchor, sent.body);
      pending = null;
      if (body === sent.body) { body = ''; candidate = null; begun = null; }
      selected = stored.thread_id;
      await showSaved();
    } catch (caught) { error = message(caught, 'The comment was not saved. Your draft is kept.'); }
    finally { saving = false; }
  }
  /** Read the discussions after a change. It is saved, also when they cannot be read now. */
  async function showSaved() {
    try { await refresh(); }
    catch { if (!disposed) error = 'This was saved, but the comments could not be read again.'; }
  }
  async function change(request: () => Promise<unknown>) {
    error = '';
    try { await request(); await showSaved(); }
    catch (caught) { error = message(caught, 'The change was not saved.'); }
  }

  const binding = $derived.by((): FeedbackSurfaceBinding | null => source && resolveText ? {
    source, context, mode, completeness: 'available', supported_locator_kinds: source.permitted_locator_kinds,
    selected_thread_id: selected, tool: $presentation.tool, accepted_candidate: placed ? candidate : null, resolveTextScope: resolveText,
    onTargetChange: value => {
      assertCurrent();
      if (mode !== 'view' && canComment && (!value || value.surface_id === surfaceIdentity(binding))) presenter.publish(value);
    },
    highlights: threadHighlights(threads, source),
    onAnchorCandidate: value => {
      assertCurrent();
      if (mode === 'view' || !canComment || !source?.permitted_locator_kinds.includes(value.locator.kind)) return;
      if (!body && !pending) {
        if (!current) return;
        candidate = value; begun = source;
      }
      presenter.compose();
    },
    onSelectThread: id => { selected = id; if (id) presenter.open('thread'); },
    onInteractionChange: () => undefined,
    registerAdapter: (id, adapter) => registerPresenterAdapter(adapters, presenter, id, adapter),
  } : null);
  const snapshot = $derived<FeedbackPresentationState>({
    source, threads, mode, selected, candidate, draft: body, saving, pending_body: pending?.body ?? null,
    reply_drafts: replyDrafts, error, loading: !source && !error, next_cursor: next, open: opened, view,
  });
  const port: FeedbackPresentationPort = {
    state: toStore(() => snapshot), session: presenter, context,
    binding: () => binding, accept: value => binding?.onAnchorCandidate(value),
    authority: () => { assertCurrent(); return item.item_id; },
    setMode: value => { presenter.close(false); mode = value; },
    setDraft: value => { body = value; },
    setReplyDraft: (threadId, value) => replies.setDraft(threadId, value),
    canEdit: entry => canComment && entry.author.is_self,
    discard: async () => { if (!pending && !saving) { body = ''; candidate = null; begun = null; presenter.close(); } },
    save,
    closeRail: () => { opened = waiting = false; presenter.close(); if (mode === 'comment') mode = 'view'; },
    openRail: value => { view = value ?? 'threads'; opened = true; presenter.open(view === 'threads' ? 'comments' : view); },
    commentWhole: () => {
      if (!canComment) return;
      if (!current && !body && !pending) { waiting = true; void resolve(); return; }
      if (mode === 'view') mode = 'comment';
      binding?.onAnchorCandidate({ locator: { kind: 'whole' } });
    },
    select: id => { selected = id; if (id) presenter.open('thread'); },
    geometry: value => {
      if (value === candidate && !placed) return null;
      for (const adapter of adapters.values()) { const found = adapter.targetGeometry?.(value.locator); if (found) return found; }
      return null;
    },
    reveal: async value => {
      if (value === candidate && !placed) return;
      for (const adapter of adapters.values()) {
        const result = await adapter.locate(value.locator);
        assertCurrent();
        if (result.status === 'exact' || result.status === 'remapped') return;
      }
    },
    expose: async (value, visible) => {
      for (const adapter of adapters.values()) {
        if (!adapter.targetGeometry?.(value.locator)?.rects.length) continue;
        await adapter.exposeTarget?.(value.locator, visible);
        return;
      }
    },
    locate: async thread => {
      if (!await locateThread(adapters.values(), thread, source, assertCurrent)) { error = NOT_LOCATED; return; }
      error = ''; selected = thread.thread_id;
      presenter.open('thread');
    },
    more,
    reload: () => refresh(),
    reply: (thread, value) => replies.send(thread, value),
    revisionHref: contentRef => sharedDocumentHref(item.item_id, contentRef),
    // The owner sends comments to agents, and that stays on their instance.
    showsDelivery: false,
    offersReply: true,
    resolve: thread => change(() => client.setState(thread, thread.state === 'open' ? 'resolved' : 'open')),
    moderate: (thread, reason) => change(() => client.remove(thread, reason)),
    edit: async (entry, value) => {
      try { await client.edit(entry, value); await showSaved(); }
      catch (caught) { error = message(caught, 'The change was not saved.'); throw caught; }
    },
  };

  async function loadRevisions() {
    return (await client.revisions()).map(({ content_ref: id, author: note, ...revision }) => ({ ...revision, id, note }));
  }
  const mayLeave = () => !unsent || confirm('Leave this page? What you wrote and did not send is lost.');
  // Who has agreed already is not asked again when the page is left.
  let agreed = false;
  beforeNavigate(navigation => {
    if (agreed) { agreed = false; return; }
    if (!mayLeave()) navigation.cancel();
  });
  // The phone bar's Close asks before it takes the document out of the open ones.
  const inWindow = !!getHostedWindow();
  $effect(() => inWindow ? undefined : registerPageLeaveGuard(() => agreed = mayLeave()));
  function openRevision(revision: { id: string; is_latest: boolean }) {
    if (!mayLeave()) return;
    // The page is about the current one, and shows what was the current one when it was opened.
    if (revision.is_latest && !pinned) { onReload(); return; }
    agreed = !inWindow;
    onRevision(revision.is_latest ? null : revision.id);
  }

  // --- The side panel, as in the reader of this instance's own documents. ---
  /** Whether it shows the comments, so that they do not float over the document. */
  let docked = $state(false);
  let detailsReveal = $state(0);
  function toggleDetails() {
    detailsOpen = !detailsOpen;
    if (!inWindow) rememberPanel('details', detailsOpen);
  }
  function showLiveStatus() {
    if (!detailsOpen) detailsReveal += 1;
    toggleDetails();
  }

  function searchDocument(event: MouseEvent) {
    const details = event.currentTarget instanceof Element ? event.currentTarget.closest('details') : null;
    if (details) { details.open = false; details.querySelector('summary')?.focus(); }
    const scope = root?.querySelector<HTMLElement>('[data-find-scope]');
    if (scope) requestFind(scope);
  }
</script>

{#snippet panel()}<FeedbackComments {port} />{/snippet}
{#snippet revisionControls(menu = false)}
  {#if place.latest > 1 && !isAnswerFile(item.item_id)}
    <RevisionSwitcher {menu} testid="shared-revision" currentId={place.id} label={revisionLabel(place.revision, place.latest)}
      load={loadRevisions} onSelect={openRevision} />
  {/if}
{/snippet}
{#snippet detailsAction(size: 'inline' | 'sm')}
  <span class="contents" data-menu-close><Button variant="ghost" {size} type="button" class="details-menu-item" aria-pressed={detailsOpen} onclick={toggleDetails}><Info size={18} />{detailsOpen ? 'Hide details' : 'Show details'}</Button></span>
{/snippet}
{#snippet sidebar(insight?: Snippet<[() => void]>, chat?: DocumentChatDock)}
  <DocumentSidebar bind:open={detailsOpen} {chat} reveal={detailsReveal} hideClose={inWindow || rich}
    onUserClose={() => { if (!inWindow) rememberPanel('details', false); }}>
    {#snippet details()}
      <dl class="space-y-4 text-xs">
        {#if !isAnswerFile(item.item_id)}
          <div><dt class="text-quiet">Revision</dt><dd class="mt-1 text-secondary">{#if place.latest > 1}{@render revisionControls()}{:else}Revision {place.revision}{/if}</dd></div>
        {/if}
        <div><dt class="text-quiet">Format</dt><dd class="mt-1 text-secondary">{formatLabel(exported ? shown.format : shown.mime_type)}</dd></div>
        <div><dt class="text-quiet">Shared with you</dt><dd class="mt-1 text-secondary">{new Date(item.created_at).toLocaleString()}</dd></div>
      </dl>
      {@render insight?.(() => { detailsOpen = false; })}
    {/snippet}
  </DocumentSidebar>
{/snippet}
{#snippet sidePanel(insight?: Snippet<[() => void]>, chat?: DocumentChatDock)}
  <!-- On a phone it is a sheet over the whole app, and the document around it would cut it off. -->
  {#if $isRichPhoneViewport}<div use:portal class="relative z-[80]">{@render sidebar(insight, chat)}</div>
  {:else}{@render sidebar(insight, chat)}{/if}
{/snippet}

<FeedbackSourceProvider {binding} panel={canComment ? panel : undefined} available={canComment} commentCount={answered} layout={$presentation.layout}
  onDockChange={value => { docked = value; }}
  onBoundsChange={port.session.setBounds.bind(port.session)} open={Boolean($presentation.surface)} railOpen={opened}
  onOpen={() => port.openRail()} onClose={port.closeRail}
  onShow={() => { if (opened) { port.closeRail(); return; } port.openRail(); if (mode === 'view') mode = 'comment'; }}
  onWhole={() => port.commentWhole?.()} onResume={body || pending || candidate ? () => presenter.compose() : undefined}
  onMode={value => { port.setMode(value); presenter.setTool(value === 'draw' ? 'draw' : value === 'area' ? 'area' : 'text'); }}
  onCommenting={enabled => port.setMode(enabled ? 'comment' : 'view')}>
  <section bind:this={root} class="flex h-full min-h-0 min-w-0 flex-col bg-canvas" data-testid="shared-document-reader" data-unsent={unsent || undefined} data-foreign-instance={item.owner.instance} data-find-container>
    <div class="relative flex min-h-0 min-w-0 flex-1">
    <main class="flex min-h-0 min-w-0 flex-1 flex-col overflow-auto [container-type:size]" aria-label="Document preview">
      {#if !rich}
        <DocumentToolbar {title} hostable toc={!!$contents} tocOpen={$contents?.open ?? false} onToggleToc={$contents?.toggle}
          showProgress={!['pdf', 'html'].includes(kind ?? '')} contents={$contents?.items ?? []} onNavigateContents={$contents?.navigate}>
          <FeedbackIndicator />
          {#if !isAnswerFile(item.item_id)}<DeliverableAudio sourceRef={shown.content_ref} client={audio} rich />{/if}
          <CompactHeaderActions menuOnly>
            {#snippet children()}
              {#if searchable}<Button variant="ghost" size="inline" data-menu-close onclick={searchDocument}><Search size={18} />Search in document</Button>{/if}
              {@render revisionControls()}
              {#if !inWindow}{@render detailsAction('inline')}{/if}
              <AttachmentSaveButton filename={exported && !title.endsWith('.md') ? `${title}.md` : title} class="" label="Download"
                resolveUrl={async () => client.downloadUrl(exported ? 'markdown' : 'original')} />
            {/snippet}
          </CompactHeaderActions>
        </DocumentToolbar>
      {/if}
      <div class="min-h-0 flex-1">
        <FeedbackWorkspace>
          {#if rich}
            <RichDeliverable payload={shown.rich_payload} content="" {title} instanceId={shown.content_ref} foreignInstance={item.owner.instance}
              liveMode={pinned ? 'pinned' : 'follow'} onFollow={ref => void follow(ref)} {revisionControls} surface="embedded" hosted showHostedHeader conversational inLibrary mediaUrlFor={key => client.mediaUrl(key)} audioClient={audio}
              pdfUrl={client.downloadUrl('pdf')} htmlUrl={client.downloadUrl('html')} markdownUrl={client.downloadUrl('markdown')}
              {sidePanel} details={{ open: detailsOpen, onToggle: toggleDetails, onLive: showLiveStatus }}>
              {#snippet menuActions()}{#if !inWindow}{@render detailsAction('sm')}{/if}{/snippet}
            </RichDeliverable>
          {:else if kind === 'html' && shown.content !== null}
            <ForeignHtmlPreview html={shown.content} {title} />
          {:else if kind === null}
            <p class="p-6 text-sm text-secondary">{shown.format === 'binary' ? 'This kind of file has no preview.' : 'This document is too long to show here.'} Use Download to open it.</p>
          {:else}
            <ArtifactPreviewContent {kind} filename={title} mime={shown.mime_type} content={shown.content ?? ''} foreignInstance={item.owner.instance}
              mediaUrl={['image', 'pdf'].includes(kind) ? client.bytesUrl() : null} />
          {/if}
        </FeedbackWorkspace>
      </div>
    </main>
    {#if !rich}{@render sidePanel()}{/if}
    </div>
  </section>
</FeedbackSourceProvider>
{#if source && canComment}<FeedbackInline {port} comments={panel} {docked} />{/if}
