<script lang="ts" module>
  /**
   * Revisions that the reader picked in a history. An older one of a live document then stays as it was; one that
   * is opened by its address follows to the current revision.
   */
  const picked = new Set<string>();
</script>

<script lang="ts">
  import { documentLink } from '$lib/share-links';
  import FeedbackHost from '$lib/components/feedback/FeedbackHost.svelte';
  import FeedbackContinuity from '$lib/components/feedback/FeedbackContinuity.svelte';
  import FeedbackIndicator from '$lib/components/feedback/FeedbackIndicator.svelte';
  import FeedbackWorkspace from '$lib/components/feedback/FeedbackWorkspace.svelte';
  import { resolveHtmlPreviewUrl } from '$lib/attachments/html-preview-private';
  import type { SignedHtmlPreview } from '$lib/attachments/html-preview';
  import { documentCoordination, type DocumentLease } from '$lib/document-coordination';
  import { provideDocumentSharing } from '$lib/document-sharing-context';
  import { onMount, untrack } from 'svelte';
  import type { Snippet } from 'svelte';
  import { beforeNavigate } from '$app/navigation';
  import { api } from '$lib/api/client';
  import { auth } from '$lib/stores/auth';
  import Button from '$lib/components/ui/Button.svelte';
  import BlockingDialog from '$lib/components/ui/BlockingDialog.svelte';
  import AttachmentSaveButton from '$lib/components/AttachmentSaveButton.svelte';
  import CompactHeaderActions from '$lib/components/CompactHeaderActions.svelte';
  import Trash2 from 'lucide-svelte/icons/trash-2';
  import DeleteResourceDialog from './DeleteResourceDialog.svelte';
  import { announceTrashed } from '$lib/library-trash';
  import type { TrashScope } from '$lib/library';
  import RevisionSwitcher from '$lib/components/RevisionSwitcher.svelte';
  import DocumentLinkActions from '$lib/components/rich/DocumentLinkActions.svelte';
  import DocumentFavoriteButton from '$lib/components/DocumentFavoriteButton.svelte';
  import DeliverableAudio from '$lib/components/DeliverableAudio.svelte';
  import { appDocumentAudioClient } from '$lib/app-document-audio';
  import DeliverableRevisionBar from '$lib/components/DeliverableRevisionBar.svelte';
  import { goto } from '$app/navigation';
  import { closeDocument, registerPageLeaveGuard } from '$lib/navigation/document-return';
  import TextDocument from '$lib/components/TextDocument.svelte';
  import ArtifactPreviewContent from '$lib/components/ArtifactPreviewContent.svelte';
  import { previewKind } from '$lib/attachments/preview';
  import DocumentAgents from './DocumentAgents.svelte';
  import ProjectAvatar from '$lib/components/projects/ProjectAvatar.svelte';
  import DocumentConversation from './DocumentConversation.svelte';
  import DocumentSidebar from './DocumentSidebar.svelte';
  import type { DocumentChatDock } from '$lib/components/rich/document-chat';
  import { loadViewerChrome } from '$lib/components/rich/viewer-chrome';
  import RecordingViewer from './RecordingViewer.svelte';
  import { isRichPhoneViewport } from '$lib/stores/viewport';
  import { phoneDockPage } from '$lib/dashboard/phone-dock';
  import DocumentToolbar from '$lib/components/document/DocumentToolbar.svelte';
  import { provideContentsBridge } from '$lib/components/document/toolbar-bridge';
  import { getHostedWindow } from '$lib/components/document/hosted-window';
  import { chosenPanel, rememberPanel } from '$lib/components/document/panel-preferences';
  import Eye from 'lucide-svelte/icons/eye';
  import Pencil from 'lucide-svelte/icons/pencil';
  import Info from 'lucide-svelte/icons/info';
  import AppWindow from 'lucide-svelte/icons/app-window';
  import X from 'lucide-svelte/icons/x';
  import Search from 'lucide-svelte/icons/search';
  import { requestFind } from '$lib/find';
  import { syntaxError, viewEligible } from '$lib/artifact-text';
  import { deliverablePresentation } from '$lib/deliverable-presentation';
  import { privateDeliverableMediaUrl } from '$lib/rich-deliverable';
  import { hasRevisionHistory } from '$lib/deliverable-revisions';
  import { artifactViewKind, formatLabel, libraryHref, originLabel, type LibraryItem } from '$lib/library';
  import { formatBytes } from '$lib/knowledge/format';
  import DocumentLabels from './DocumentLabels.svelte';
  import type { Deliverable } from '$lib/types/api';
  import type { ShareLinkOptions } from '$lib/components/rich/share-options';
  import '$lib/components/rich/document-actions.css';

  let { item, onRevision, onDirtyChange, onBusyChange, onClose, onTrashed, sidebarOpen, onSidebarChange, onRichPayload, fullscreen = false }: {
    item: LibraryItem; onRevision?: (item: LibraryItem) => void;
    /** The document moved to Trash or came back from it (Undo); lists showing it reload. */
    onTrashed?: () => void;
    onDirtyChange?: (dirty: boolean) => void; onBusyChange?: (busy: boolean) => void;
    onClose?: () => void;
    /** The host opens this Rich document edge to edge (see `readerPresentation`); a phone always does. */
    fullscreen?: boolean;
    /** In a workspace window the window owns the sidebar's state and its toggle; undefined until the user chooses. */
    sidebarOpen?: boolean; onSidebarChange?: (open: boolean) => void;
    /** The Rich payload the reader shows once loaded (null when it shows none), so a window can size for it. */
    onRichPayload?: (payload: unknown) => void;
  } = $props();
  // The window's title bar carries the document controls, the sidebar toggle and the one close button.
  const inWindow = !!getHostedWindow();
  // A document page with the phone's dock bar under it: the reader stays above the bar and its × is the bar's Close.
  const docked = $derived(!inWindow && !onClose && $phoneDockPage);
  let mediaUrl = $state('');
  let htmlSource = $state<SignedHtmlPreview | null>(null);
  let editHtmlLease = $state<DocumentLease | null>(null);
  let text = $state('');
  let truncated = $state(false);
  let richPayload = $state<unknown>(null);
  let error = $state('');
  // Nothing is shown until the item's content loads: the host hears of no payload before that.
  let loading = $state(true);
  let revisions = $state<{ id: string; revision: number; is_latest: boolean; created_at: string | null; author_email?: string | null; author_disabled?: boolean; author_agent_id?: string | null }[]>([]);
  let deliverable = $state<Deliverable | null>(null);
  /** Whether the reader picked this revision, and whether it is an older one, which then stays. */
  let chosen = $state(false);
  const pinned = $derived(chosen && deliverable?.is_latest === false);
  /** The revision that a live document moved on to, for its history. */
  let followed = $state.raw<Deliverable | null>(null);
  async function follow(id: string) {
    const opened = deliverable;
    const history = (await api.deliverables.revisions(id).catch(() => null))?.revisions ?? [];
    const here = history.find(revision => revision.deliverable_id === id);
    if (!here || !opened || deliverable !== opened || pinned) return;
    followed = { ...opened, deliverable_id: id, revision: here.revision, is_latest: here.is_latest,
      revision_count: history.length, latest_revision: history[0].revision, latest_deliverable_id: history[0].deliverable_id };
  }
  let RichView = $state<typeof import('$lib/components/rich/RichDeliverable.svelte')['default'] | null>(null);
  let editing = $state(false);
  let preview = $state(false);
  let displayed = $state('');
  let original = $state('');
  let filename = $state('');
  let busy = $state(false);
  let feedbackBusy = $state(false);
  let detailsOpen = $state(false);
  let detailsReveal = $state(0);
  let deleting = $state<TrashScope | null>(null);
  // An older revision can go on its own; the current one only with its document.
  const olderRevision = $derived(revisions.some((revision) => revision.id === item.id && !revision.is_latest));
  let reader = $state<HTMLElement>();
  // Docked, the page itself says it is loading, under the bar.
  const statusShell = $derived(fullscreen && !docked && item.kind === 'deliverable' && (loading || (!!error && !deliverable)));
  // A window or modal host closes the reader; a document page returns to where it was opened from.
  const leaveFullscreen = () => { if (onClose) onClose(); else closeDocument(item); };
  const contents = provideContentsBridge();
  function searchDocument(event?: MouseEvent) {
    const details = event?.currentTarget instanceof Element ? event.currentTarget.closest('details') : null;
    if (details) { details.open = false; details.querySelector('summary')?.focus(); }
    const scope = reader?.querySelector<HTMLElement>('[data-find-scope]');
    if (scope) requestFind(scope);
  }
  // What this reader can show of a file is decided by `artifactViewKind`; lists offering documents use the same rule.
  const viewKind = $derived(artifactViewKind(item));
  const isImage = $derived(viewKind === 'image');
  const kind = $derived(isImage ? null : viewKind);
  const isHTML = $derived(kind === 'html');
  const isText = $derived(['text', 'markdown', 'csv', 'mermaid'].includes(kind ?? ''));
  const searchable = $derived(!loading && !editing && (item.kind === 'deliverable' || isText || ['html', 'pdf'].includes(kind ?? '')));
  const canMutate = $derived(!item.is_readonly && $auth.user?.role !== 'viewer');
  // The owner reads a document in the conversation that wrote it. The server verifies the
  // conversation is the caller's own; the owner's own documents do not need it.
  const accessorConversationId = $derived(item.kind === 'deliverable' && !item.is_readonly ? item.conversation_id ?? '' : '');
  provideDocumentSharing({
    get contentRef() { return item.kind === 'artifact' || item.kind === 'deliverable' ? item.id : null; },
    get canManage() { return canMutate && !!$auth.user?.email; },
    capture: () => documentCoordination().capture(),
    loadPeople: () => import('../rich/DocumentPeopleAccess.svelte'),
  });
  const canEdit = $derived(canMutate && item.kind === 'artifact' && (item.size_bytes == null || item.size_bytes <= 1024 * 1024) && (isText || isHTML));
  // Only the owner's own Rich document can become an app; one that already is shows App details instead.
  const canMakeApp = $derived(canMutate && item.kind === 'deliverable' && item.format === 'rich' && !item.app_configuration_id
    && !!$auth.user?.email && item.owner_email === $auth.user.email);
  let MakeAppDialog = $state<typeof import('$lib/components/packages/MakeAppDialog.svelte')['default'] | null>(null);
  let makingApp = $state(false);
  async function openMakeApp(): Promise<void> {
    try {
      MakeAppDialog ??= (await import('$lib/components/packages/MakeAppDialog.svelte')).default;
      makingApp = true;
    } catch { error = 'Could not open Make this an app. Try again.'; }
  }
  const dirty = $derived(editing && (displayed !== original || filename !== item.title));
  const validation = $derived(editing ? syntaxError(displayed, item.format, filename) : '');
  const downloadBase = $derived(`/api/v1/deliverables/${encodeURIComponent(item.id)}`);
  const downloadQuery = $derived(accessorConversationId ? `?${new URLSearchParams({ accessor_conversation_id: accessorConversationId })}` : '');
  $effect(() => { onDirtyChange?.(dirty); onBusyChange?.(busy || feedbackBusy); });
  $effect(() => {
    if (loading) return;
    const payload = deliverable ? deliverablePresentation(deliverable) : richPayload;
    untrack(() => onRichPayload?.(payload ?? null));
  });
  $effect(() => { if (!editing) displayed = text; });
  const mayLeave = (): boolean => !busy && (!dirty || confirm('Discard unsaved artifact changes?'))
    && (!feedbackBusy || confirm('Leave this revision? Its private feedback draft is saved separately.'));
  // A Close the reader already confirmed is not asked again when its page is left.
  let leaveConfirmed = false;
  beforeNavigate((navigation) => {
    if (leaveConfirmed) { leaveConfirmed = false; return; }
    if (!mayLeave()) navigation.cancel();
  });
  // On a document page, a Close (its ×, the phone bar's Close) asks before it takes the item out of the open set.
  $effect(() => {
    if (inWindow || onClose) return;
    return registerPageLeaveGuard(() => {
      if (!mayLeave()) return false;
      leaveConfirmed = true;
      return true;
    });
  });
  // Details open collapsed at every width. Only what the reader chose is remembered: in a window by the window
  // itself, elsewhere by the reader's last explicit toggle. The collapsed default is never reported or stored.
  let detailsReady = false;
  onMount(() => {
    detailsOpen = sidebarOpen ?? (inWindow ? false : chosenPanel('details') ?? false);
    detailsReady = true;
  });
  $effect(() => { if (inWindow && sidebarOpen !== undefined) detailsOpen = sidebarOpen; });
  // The callback is read untracked: the host passes a fresh closure on every render.
  $effect(() => {
    const open = detailsOpen;
    if (inWindow && detailsReady && open !== (untrack(() => sidebarOpen) ?? false)) untrack(() => onSidebarChange?.(open));
  });
  function toggleDetails() {
    detailsOpen = !detailsOpen;
    if (!inWindow) rememberPanel('details', detailsOpen);
  }

  async function startEdit() {
    busy = true; error = '';
    try {
      const lease = isHTML ? documentCoordination().capture() : null;
      const result = await api.artifactDocuments.source(item.id);
      await lease?.validate();
      editHtmlLease = lease;
      displayed = result.content; original = result.content; filename = result.filename;
      editing = true; preview = false;
    } catch (caught) { error = caught instanceof Error ? caught.message : 'Could not load editable source.'; }
    finally { busy = false; }
  }
  async function saveEdit() {
    if (validation) return;
    busy = true; error = '';
    try {
      const created = await api.artifactDocuments.revise(item.id, { filename, mime_type: item.format, content: displayed });
      editing = false; preview = false; busy = false;
      if (onRevision) onRevision(created); else item = created;
    } catch (caught) { error = caught instanceof Error ? caught.message : 'Could not save. Your draft is preserved.'; }
    finally { busy = false; }
  }
  async function selectRevision(id: string) {
    if (!id || id === (followed?.deliverable_id ?? item.id) || busy) return;
    picked.add(id);
    // The page was opened with this revision, which was the current one then, and has moved on.
    if (id === item.id && deliverable && followed) {
      const { revision_count, latest_revision, latest_deliverable_id } = followed;
      deliverable = { ...deliverable, is_latest: false, revision_count, latest_revision, latest_deliverable_id };
      chosen = true; followed = null;
      return;
    }
    busy = true; error = '';
    try {
      const selected = await api.library.item(item.kind, id);
      if (onRevision) onRevision(selected); else item = selected;
    } catch (caught) { error = caught instanceof Error ? caught.message : 'Could not open that revision.'; }
    finally { busy = false; }
  }
  async function createPublicLink(options: ShareLinkOptions): Promise<string> {
    return (await api.artifactDocuments.publicLink(item.kind, item.id, { ...options, mode: options.mode ?? 'view' })).url;
  }

  $effect(() => {
    const current = item;
    const controller = new AbortController();
    let cancelled = false;
    error = ''; mediaUrl = ''; htmlSource = null; text = ''; richPayload = null; deliverable = null; revisions = [];
    chosen = picked.has(current.id); followed = null;
    editing = false; preview = false; loading = true;
    // A recording loads its own view; its artifact bytes are only a manifest.
    if (current.recording) { loading = false; return; }
    if (current.kind === 'deliverable') {
      void Promise.all([
        api.library.content(current.id), api.deliverables.revisions(current.id).catch(() => {
          if (!cancelled) error = 'Revision history is unavailable. You can still read this document.';
          return { revisions: [] };
        }),
        import('$lib/components/rich/RichDeliverable.svelte'),
        // The toolbar and page bar render with the first frame instead of pushing it down.
        loadViewerChrome(),
      ]).then(([value, history, module]) => {
        if (cancelled) return;
        deliverable = value; RichView = module.default;
        revisions = history.revisions.map(r => ({ ...r, id: r.deliverable_id }));
      }).catch(caught => { if (!cancelled) error = caught instanceof Error ? caught.message : 'Could not load deliverable.'; })
        .finally(() => { if (!cancelled) loading = false; });
    } else {
      const currentKind = previewKind({ filename: current.title ?? '', mime_type: current.format });
      const textual = ['text', 'markdown', 'csv', 'mermaid'].includes(currentKind ?? '');
      void Promise.all([
        currentKind === 'html'
          ? resolveHtmlPreviewUrl(current.id, controller.signal)
          : api.artifacts.signedUrl(current.id, 3600, currentKind === 'pdf' ? 'view' : 'download'),
        textual ? api.artifacts.textPreview(current.id) : Promise.resolve(null),
        api.artifacts.revisions(current.id).catch(() => {
          if (!cancelled) error = 'Revision history is unavailable. You can still read this document.';
          return { revisions: [] };
        }),
      ]).then(([url, content, history]) => {
        if (cancelled) return;
        htmlSource = 'lease' in url ? url as SignedHtmlPreview : null;
        mediaUrl = url.url; text = content?.content ?? ''; truncated = content?.truncated ?? false;
        richPayload = content?.rich_payload ?? null;
        revisions = history.revisions.map(r => ({ ...r, id: r.artifact_id }));
      }).catch(caught => { if (!cancelled) error = caught instanceof Error ? caught.message : 'Could not load file.'; })
        .finally(() => { if (!cancelled) loading = false; });
    }
    return () => { cancelled = true; controller.abort(); };
  });
</script>

{#snippet revisionControls()}
  {#if revisions.length > 1}
    {#key item.id}
      <RevisionSwitcher testid="library-revision" currentId={item.id}
        label={`Revision ${revisions.find(revision => revision.id === item.id)?.revision ?? item.revision ?? 1} of ${Math.max(...revisions.map(revision => revision.revision))}`}
        load={async () => revisions}
        onSelect={revision => void selectRevision(revision.id)} />
    {/key}
  {/if}
{/snippet}

{#snippet deleteActions(size: 'inline' | 'sm')}
  {#if item.can_trash && $auth.user?.role !== 'viewer' && !editing}
    {#if olderRevision}
      <span class="contents" data-menu-close><Button variant="ghost" {size} type="button" class="details-menu-item text-danger" onclick={() => { deleting = 'revision'; }}><Trash2 size={18} />Delete this revision</Button></span>
    {/if}
    <span class="contents" data-menu-close><Button variant="ghost" {size} type="button" class="details-menu-item text-danger" data-testid="reader-delete" onclick={() => { deleting = 'document'; }}><Trash2 size={18} />Delete</Button></span>
  {/if}
{/snippet}

{#snippet artifactActions()}
  <!-- Each mode is its own keyed block: swapping the edit buttons for the menu in one if/else lost the new branch in production builds. -->
  {#key editing}
  {#if !editing}<FeedbackIndicator />{/if}
  {#if !editing}<DeliverableAudio sourceRef={item.id} client={appDocumentAudioClient} rich />{/if}
  {#if editing}
    <Button variant="ghost" size="icon" class="document-icon-action" aria-label="Preview artifact" title={preview ? 'Return to source' : 'Preview artifact'} aria-pressed={preview} onclick={() => { preview = !preview; }} disabled={busy}><Eye size={18} /></Button>
    <Button variant="ghost" onclick={() => { editing = false; preview = false; }} disabled={busy}>Cancel</Button>
    <Button onclick={saveEdit} disabled={busy || !!validation || !filename.trim() || !dirty}>{busy ? 'Saving…' : 'Save changes'}</Button>
  {:else}
    <CompactHeaderActions menuOnly>
      {#snippet children()}
        {#if searchable}<Button variant="ghost" size="inline" data-menu-close onclick={searchDocument}><Search size={18} />Search in document</Button>{/if}
        {@render revisionControls()}
        {#if canEdit}<Button variant="ghost" size="inline" disabled={busy || loading} onclick={startEdit}><Pencil size={18} />Edit</Button>{/if}
        <DocumentFavoriteButton kind={item.kind} id={item.id} initial={item} showLabel />
        <AttachmentSaveButton filename={item.title || 'artifact'} resolveUrl={async () => (await api.artifacts.signedUrl(item.id, 3600, 'download')).url} class="" label="Download" />
        <DocumentLinkActions internalUrl={documentLink(item.id)} createLink={canMutate ? createPublicLink : undefined} defaultMode={viewEligible(item.format, item.title ?? '') ? 'view' : 'download'} shareLabel="Share link" />
        {#if !inWindow}<span class="contents" data-menu-close><Button variant="ghost" size="inline" aria-pressed={detailsOpen} onclick={toggleDetails}><Info size={18} />{detailsOpen ? 'Hide details' : 'Show details'}</Button></span>{/if}
        {@render deleteActions('inline')}
      {/snippet}
    </CompactHeaderActions>
  {/if}
  {#if onClose || docked}<Button variant="ghost" size="icon" class="document-icon-action" aria-label="Close resource" title="Close" disabled={busy} onclick={leaveFullscreen}><X size={18} /></Button>{/if}
  {/key}
{/snippet}

{#if makingApp && MakeAppDialog}
  <MakeAppDialog documentId={item.id} onClose={() => { makingApp = false; }}
    onMade={(configurationId) => { item = { ...item, app_configuration_id: configurationId }; }} />
{/if}

{#if deleting}
  {@const scope = deleting}
  <DeleteResourceDialog kind={item.kind} id={item.id} {scope} name={scope === 'revision' ? `revision ${item.revision ?? ''}`.trim() : item.title || 'this item'}
    onClose={() => { deleting = null; }}
    onDeleted={(result) => {
      // `scope` is derived from `deleting`: read it before clearing.
      const revisionOnly = scope === 'revision';
      deleting = null;
      if (revisionOnly) {
        const latest = revisions.find((revision) => revision.is_latest);
        announceTrashed(result);
        if (latest) void selectRevision(latest.id);
      } else {
        announceTrashed(result, () => onTrashed?.());
        onTrashed?.();
        leaveFullscreen();
      }
    }} />
{/if}

<svelte:window onbeforeunload={(event) => { if (dirty || busy || feedbackBusy) { event.preventDefault(); event.returnValue = ''; } }} />

<FeedbackHost live source={{ kind: 'document', content_ref: item.id }} onBusyChange={(value) => { feedbackBusy = value; }}>
{#if statusShell}
  <!-- A fullscreen Rich reader has no frame of its own until its content is in: loading and failure keep a small modal
       with the shared overlay lifecycle (Escape, focus containment, the page behind it blocked). -->
  <BlockingDialog label={item.title || 'Document'} onClose={leaveFullscreen} panelClass="max-w-sm">
    <div class="flex flex-col items-center gap-4 py-2 text-center" data-testid="resource-fullscreen-status">
      {#if error}<p role="alert" class="text-danger">{error}</p>{:else}<p role="status" class="text-sm text-muted">Loading document…</p>{/if}
      <Button variant="ghost" onclick={leaveFullscreen}>Close</Button>
    </div>
  </BlockingDialog>
{/if}
<section bind:this={reader} class="resource-reader flex h-full min-h-0 min-w-0 flex-col bg-canvas" data-testid="resource-reader" data-find-container>
  {#if editing}
    <div class="shrink-0 border-b border-separator px-4 py-3">
      <label class="flex items-center gap-3 text-xs text-muted">File name
        <input aria-label="Artifact name" bind:value={filename} disabled={busy} class="min-h-10 min-w-0 flex-1 rounded-lg border border-control-border bg-surface px-3 text-sm text-foreground focus:border-accent focus:outline-none" />
      </label>
    </div>
  {/if}
  {#if validation || error}<p role="alert" class="shrink-0 border-b border-separator px-5 py-3 text-sm text-danger">{validation || error}</p>{/if}
  <div class="relative flex min-h-0 min-w-0 flex-1">
    <!-- A size container: the document's side panel sizes itself to this scroll area (cqh). -->
    <main class="flex min-h-0 min-w-0 flex-1 flex-col overflow-auto [container-type:size]" aria-label="Document preview">
      {#if item.recording}
        <RecordingViewer {item} {canMutate} {detailsOpen} onClose={docked ? leaveFullscreen : onClose} onToggleDetails={toggleDetails} />
      {:else}
      {#if item.kind !== 'deliverable'}
        <DocumentToolbar title={item.title || 'Untitled document'} titleReady={!loading && !editing} showProgress={!['pdf', 'html'].includes(kind ?? '')} hostable
          toc={!!$contents} tocOpen={$contents?.open ?? false} onToggleToc={$contents?.toggle}
          contents={$contents?.items ?? []} onNavigateContents={$contents?.navigate}>
          {@render artifactActions()}
        </DocumentToolbar>
      {/if}
      <div class="min-h-0 flex-1">
      <FeedbackWorkspace>
      {#if loading}<p role="status" class="p-6 text-sm text-muted">Loading document…</p>
      {:else if item.kind === 'deliverable' && deliverable && RichView}
        <!-- The revision that the page was opened with can come back after a newer one. As any other revision it gets a new
             viewer, because the old one keeps its custom views closed for good. -->
        {#key pinned}
        <RichView payload={deliverablePresentation(deliverable)} content={deliverable.content ?? ''} title={deliverable.title ?? ''} instanceId={deliverable.deliverable_id} {accessorConversationId}
          liveMode={pinned ? 'pinned' : 'follow'} onFollow={id => void follow(id)} mediaUrlFor={(key, revisionId) => privateDeliverableMediaUrl(revisionId ?? item.id, key, accessorConversationId)}
          surface="embedded" hosted showHostedHeader conversational inLibrary
          fullscreenOnly={fullscreen || (!inWindow && $isRichPhoneViewport)}
          dockInset={docked}
          onCloseFullscreen={leaveFullscreen}
          onCloseViewer={leaveFullscreen}
          internalUrl={documentLink(item.id)}
          standaloneUrl={`${downloadBase}/view${accessorConversationId ? `?${new URLSearchParams({ accessor_conversation_id: accessorConversationId })}` : ''}`}
          pdfUrl={`${downloadBase}/download.pdf${downloadQuery}`} htmlUrl={`${downloadBase}/download.html${downloadQuery}`}
          markdownUrl={['rich', 'markdown'].includes(item.format) ? `${downloadBase}/download.md${downloadQuery}` : ''}
          shareLinkCallback={canMutate ? createPublicLink : null}
          audioClient={appDocumentAudioClient} sidePanel={sidebar} details={{ open: !!detailsOpen, onToggle: toggleDetails, onLive: () => { if (detailsOpen) toggleDetails(); else { detailsOpen = true; if (!inWindow) rememberPanel('details', true); detailsReveal += 1; } } }}>
          {#snippet revisionControls(menu = false)}
            {#if deliverable}
            <DeliverableRevisionBar part="switcher" {menu} current={followed ?? deliverable} anchorId={item.id} onSelect={(revision) => void selectRevision(revision.deliverable_id)} />
            {/if}
          {/snippet}
          {#snippet extraActions(showLabel = false)}<DocumentFavoriteButton kind={item.kind} id={item.id} initial={item} {showLabel} />{/snippet}
          {#snippet menuActions()}
            <!-- The toolbar's Details toggle is the control; this row is only for a phone's capsule, which drops it.
                 A window has neither: its title bar carries the one sidebar toggle. -->
            {#if !inWindow}<span class="contents" data-menu-close><Button variant="ghost" size="sm" type="button" class="details-menu-item" aria-pressed={detailsOpen} onclick={toggleDetails}><Info size={18} />{detailsOpen ? 'Hide details' : 'Show details'}</Button></span>{/if}
            <!-- The server names the configuration only for the entry document of an app the reader can open. -->
            {#if item.app_configuration_id}
              {@const appPage = `/apps/${encodeURIComponent(item.app_configuration_id)}`}
              <span class="contents" data-menu-close><Button variant="ghost" size="sm" type="button" data-testid="reader-app-details" onclick={() => void goto(appPage)}><AppWindow size={18} />App details</Button></span>
            {:else if canMakeApp}
              <span class="contents" data-menu-close><Button variant="ghost" size="sm" type="button" data-testid="reader-make-app" onclick={() => void openMakeApp()}><AppWindow size={18} />Make this an app</Button></span>
            {/if}
            {@render deleteActions('sm')}
          {/snippet}
        </RichView>
        {/key}
      {:else if item.kind === 'artifact'}
        {#if editing || (isText && !isHTML)}
          <TextDocument bind:text={displayed} mime={item.format} filename={editing ? filename : item.title ?? ''} {editing} {preview} {truncated} {richPayload} htmlLease={editHtmlLease} fill />
        {:else}
          <ArtifactPreviewContent kind={isImage ? 'image' : kind} filename={item.title ?? ''} mime={item.format} {mediaUrl} {htmlSource} />
        {/if}
      {/if}
      </FeedbackWorkspace>
      </div>
      {/if}
    </main>
    {#if item.kind !== 'deliverable'}{@render sidebar()}{/if}
  </div>
{#snippet sidebar(insight?: Snippet<[() => void]>, chat?: DocumentChatDock)}
    <DocumentSidebar bind:open={detailsOpen} {chat} reveal={detailsReveal} hideClose={inWindow || item.kind === 'deliverable'}
      onUserClose={() => { if (!inWindow) rememberPanel('details', false); }}>
      {#snippet details()}
        <DocumentAgents {item} canManage={canMutate} />
        <dl class="space-y-4 text-xs">
          <div data-testid="document-sidebar-revision"><dt class="text-quiet">Revision</dt><dd class="mt-1 text-secondary">
            {#if editing}Revision {item.revision ?? 1}
            {:else if item.kind === 'deliverable' && deliverable && hasRevisionHistory(deliverable)}
              <DeliverableRevisionBar part="switcher" current={deliverable} anchorId={item.id} onSelect={(revision) => void selectRevision(revision.deliverable_id)} />
            {:else if item.kind !== 'deliverable' && revisions.length > 1}{@render revisionControls()}
            {:else}Revision {item.revision ?? 1}{/if}
          </dd></div>
          {#if item.revision_count != null && item.lineage_original_bytes != null}
            <div data-testid="document-sidebar-storage"><dt class="text-quiet">All revisions</dt><dd class="mt-1 tabular-nums text-secondary">{item.revision_count.toLocaleString()} · {formatBytes(item.lineage_original_bytes)}</dd></div>
          {/if}
          <DocumentLabels {item} canEdit={canMutate} onSaved={(saved) => { item = { ...item, labels: saved.labels, labels_version: saved.labels_version }; }} />
          <div data-testid="document-sidebar-last-opened"><dt class="text-quiet">Last opened</dt><dd class="mt-1 text-secondary">{item.last_accessed_at ? new Date(item.last_accessed_at).toLocaleString() : '—'}</dd></div>
          <div><dt class="text-quiet">Source</dt><dd class="mt-1 text-secondary">{originLabel(item.origin)}</dd></div>
          <div><dt class="text-quiet">Project</dt><dd class="mt-1 text-secondary">{#if item.project_id}<a class="inline-flex min-w-0 items-center gap-2 text-accent hover:underline" href={`/projects/${encodeURIComponent(item.project_id)}`}>
            <ProjectAvatar name={item.project_name || 'Project'} avatarUrl={item.project_avatar_url} icon={item.project_icon} color={item.project_color} class="h-6 w-6" />
            <span class="truncate">{item.project_name || 'Project'}</span></a>{:else}No project{/if}</dd></div>
          <div><dt class="text-quiet">Conversation</dt><dd class="mt-1 break-words text-secondary">{#if item.conversation_id}<DocumentConversation {item} />{:else}Source unavailable{/if}</dd></div>
          {#if item.task_id}<div><dt class="text-quiet">Task</dt><dd class="mt-1 break-words"><a class="text-accent hover:underline" href={`/tasks?task_id=${encodeURIComponent(item.task_id)}`}>{item.task_title || 'Open task'}</a></dd></div>{/if}
          <div><dt class="text-quiet">Format</dt><dd class="mt-1 text-secondary">{formatLabel(item.format)}{#if item.size_bytes != null} · {new Intl.NumberFormat(undefined, { notation: 'compact' }).format(item.size_bytes)} B{item.format === 'rich' ? ' Markdown fallback' : ''}{/if}</dd></div>
          <div><dt class="text-quiet">Created</dt><dd class="mt-1 text-secondary">{new Date(item.created_at).toLocaleString()}</dd></div>
          <div><dt class="text-quiet">Updated</dt><dd class="mt-1 text-secondary">{new Date(item.updated_at).toLocaleString()}</dd></div>
        </dl>
        <FeedbackContinuity contentRef={item.id} />
        {@render insight?.(() => { detailsOpen = false; })}
      {/snippet}
    </DocumentSidebar>
{/snippet}
</section>
</FeedbackHost>
