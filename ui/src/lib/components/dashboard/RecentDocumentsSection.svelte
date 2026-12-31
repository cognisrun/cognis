<script lang="ts" module>
  /** The segment last shown, kept while the app runs so coming back to the dashboard does not reset it. */
  let lastSegment: 'updated' | 'opened' | null = null;
</script>

<script lang="ts">
  import { onMount, untrack } from 'svelte';

  import Card from '$lib/components/ui/Card.svelte';
  import SegmentedControl from '$lib/components/ui/SegmentedControl.svelte';
  import ResourceThumb from '$lib/components/library/ResourceThumb.svelte';
  import HomeSectionHeader from './HomeSectionHeader.svelte';
  import { api } from '$lib/api/client';
  import { linkPreviews } from '$lib/cognis-links';
  import { formatActivityTime } from '$lib/dashboard/activity-time';
  import {
    RECENT_DOCUMENTS_LIMIT, documentByline, recentlyUpdatedDocuments, resolveRecentDocuments,
  } from '$lib/dashboard/home';
  import { hscroll } from '$lib/dashboard/hscroll';
  import { recentItems } from '$lib/dashboard/recent-items';
  import { HOME_ROW } from '$lib/dashboard/row-style';
  import { readSnapshot, trackInitialLoad, writeSnapshot } from '$lib/dashboard/snapshot';
  import { federationAvailable, isSharedDocumentHref, sharedDocumentPreview } from '$lib/federation';
  import { formatLabel, libraryHref, type LibraryItem } from '$lib/library';
  import { auth } from '$lib/stores/auth';
  import { now } from '$lib/stores/now';
  import type { LinkPreviewItem, PackageConfigurationSummary } from '$lib/types/api';

  type Segment = 'updated' | 'opened';
  const PAGE_SIZE = 12;
  /** Files the reader cannot display are left out, so the first page can come up short: read on, a few pages at most. */
  const MAX_PAGES = 3;
  const REFRESH_AFTER_MS = 30_000;
  /** Opened links looked up: some resolve to apps, files the reader cannot show or documents that are gone. */
  const OPENED_LOOKUP = 12;

  /**
   * The documents and files the person can pick up again, in one card with two segments: what was
   * Updated (created or changed lately by the person or their agents, the Library's own newest-first
   * listing, so it is the same on every device) and what was Opened (this device's own history).
   * Only what the reader can display is listed, and apps are not repeated: the Apps strip has them.
   * A row opens like every other dashboard element: a window on a desktop or tablet, a page of the
   * dashboard's context on a phone.
   */
  let { projectId = '', apps = [], class: className = '' } = $props<{
    projectId?: string;
    apps?: PackageConfigurationSummary[];
    class?: string;
  }>();

  const email = auth.getSnapshot().user?.email;
  const remembered = readSnapshot<{ scope: string; items: LibraryItem[] }>(email, 'recent-updated');
  const known = untrack(() => (remembered && remembered.scope === projectId ? remembered : null));
  let loaded = $state<LibraryItem[]>(known?.items ?? []);
  let failed = $state(false);
  let loadedAt = 0;
  let generation = 0;
  let segment = $state<Segment>(lastSegment ?? ($recentItems.length ? 'opened' : 'updated'));

  const updated = $derived(recentlyUpdatedDocuments(loaded, apps).slice(0, RECENT_DOCUMENTS_LIMIT));

  async function readUpdated(scope: string): Promise<LibraryItem[]> {
    const filters = { sort: 'updated' as const, ...(scope ? { project_id: scope } : {}) };
    let items: LibraryItem[] = [];
    let cursor: string | undefined;
    for (let page = 0; page < MAX_PAGES; page += 1) {
      const result = await api.library.list(filters, cursor, PAGE_SIZE);
      items = [...items, ...result.items];
      if (!result.next_cursor || recentlyUpdatedDocuments(items, untrack(() => apps)).length >= RECENT_DOCUMENTS_LIMIT) break;
      cursor = result.next_cursor;
    }
    return items;
  }

  function refresh(scope: string, first = false): void {
    const request = ++generation;
    loadedAt = Date.now();
    const read = readUpdated(scope).then((items) => {
      if (request !== generation) return;
      loaded = items;
      failed = false;
      writeSnapshot(auth.getSnapshot().user?.email, 'recent-updated', { scope, items });
    }).catch(() => {
      // Keep what is shown; the card only says so when there is nothing else to show.
      if (request === generation) failed = true;
    });
    if (first) trackInitialLoad(read);
  }

  let firstRead = true;
  $effect(() => {
    const scope = projectId;
    if (!(firstRead && known && scope === known.scope)) loaded = [];
    refresh(scope, firstRead);
    firstRead = false;
  });

  // A resumed app or a tab brought back shows what changed while it was away.
  onMount(() => {
    const visible = () => {
      if (document.visibilityState === 'visible' && Date.now() - loadedAt > REFRESH_AFTER_MS) refresh(projectId);
    };
    document.addEventListener('visibilitychange', visible);
    return () => document.removeEventListener('visibilitychange', visible);
  });

  // Titles, icons and access of what was opened come from the link-preview lookup (one batched request, cached).
  let previews = $state(new Map<string, LinkPreviewItem>());
  const links = $derived($recentItems.slice(0, OPENED_LOOKUP));
  $effect(() => {
    const current = links;
    let live = true;
    // Of a document of another instance only the person's own list knows something.
    if ($federationAvailable && current.some(({ href }) => isSharedDocumentHref(href))) {
      void api.federation.items({ status: ['accepted'], kind: 'document', limit: 100 }).then((page) => {
        if (!live) return;
        const found = page.items.map(sharedDocumentPreview);
        previews = new Map([...previews, ...found.map((item) => [item.link, item] as const)]);
      }, () => undefined);
    }
    for (const { href } of current) {
      if (isSharedDocumentHref(href)) continue;
      linkPreviews.resolve(href).then((item) => {
        if (live) previews = new Map(previews).set(href, item);
      }, () => undefined);
    }
    return () => { live = false; };
  });
  const opened = $derived(resolveRecentDocuments(links, previews, apps).slice(0, RECENT_DOCUMENTS_LIMIT));

  function choose(next: Segment): void {
    segment = next;
    lastSegment = next;
  }
</script>

{#if updated.length || opened.length || failed}
  <section class={`min-w-0 ${className}`} aria-label="Recent documents" data-testid="dashboard-recent-documents">
    <HomeSectionHeader title="Recent documents">
      <SegmentedControl label="Show recent documents" value={segment} onchange={choose}
        options={[{ value: 'updated', label: 'Updated' }, { value: 'opened', label: 'Opened' }]} />
    </HomeSectionHeader>
    <Card class="min-w-0 overflow-hidden">
      {#if segment === 'updated'}
        {#if updated.length}
          <ul class="divide-y divide-separator" data-testid="dashboard-updated-documents">
            {#each updated as item (`${item.kind}:${item.id}`)}
              <li>
                <a href={libraryHref(item)} data-workspace-launch class={HOME_ROW} data-testid="dashboard-updated-document">
                  <ResourceThumb {item} compact />
                  <span class="min-w-0 flex-1" use:hscroll>
                    <span class="block whitespace-nowrap text-sm font-medium text-strong" data-testid="recent-document-title">{item.title ?? 'Untitled'}</span>
                    <span class="block whitespace-nowrap text-xs text-muted">{documentByline(item, $auth.user?.email, $now)}</span>
                  </span>
                </a>
              </li>
            {/each}
          </ul>
        {:else if failed}
          <p class="px-3 py-4 text-sm text-warning" role="alert">Could not load the latest documents.</p>
        {:else}
          <p class="px-3 py-4 text-sm text-muted">Nothing was created or updated lately.</p>
        {/if}
      {:else if opened.length}
        <ul class="divide-y divide-separator" data-testid="dashboard-opened-documents">
          {#each opened as entry (entry.key)}
            <li>
              <a href={entry.openHref} data-workspace-launch class={HOME_ROW} data-testid="dashboard-recent-document">
                <ResourceThumb item={{ ...entry.document, size_bytes: 0 }} compact />
                <span class="min-w-0 flex-1" use:hscroll>
                  <span class="block whitespace-nowrap text-sm font-medium text-strong" data-testid="recent-document-title">{entry.title}</span>
                  <span class="block whitespace-nowrap text-xs text-muted">Opened {formatActivityTime(entry.at, { now: $now })} · {formatLabel(entry.document.format)}</span>
                </span>
              </a>
            </li>
          {/each}
        </ul>
      {:else}
        <p class="px-3 py-4 text-sm text-muted">Documents you open on this device appear here.</p>
      {/if}
      <a href="/library?sort=updated" class="block border-t border-separator px-3 py-3 text-sm text-accent hover:bg-raised/50 focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent"
        data-testid="dashboard-recent-documents-library">Show more in Library</a>
    </Card>
  </section>
{/if}
