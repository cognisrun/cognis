<script lang="ts">
  import { untrack } from 'svelte';

  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import ResourceThumb from '$lib/components/library/ResourceThumb.svelte';
  import ExpandableRows from './ExpandableRows.svelte';
  import HomeSectionHeader from './HomeSectionHeader.svelte';
  import { api, asApiError } from '$lib/api/client';
  import { readSnapshot, trackInitialLoad, writeSnapshot } from '$lib/dashboard/snapshot';
  import { auth } from '$lib/stores/auth';
  import { formatActivityTime } from '$lib/dashboard/activity-time';
  import { isDockAppDocument } from '$lib/dashboard/home';
  import { hscroll } from '$lib/dashboard/hscroll';
  import { desktopLists } from '$lib/dashboard/desktop-lists';
  import { canExpandList, listRows } from '$lib/dashboard/list-bound';
  import { HOME_ROW } from '$lib/dashboard/row-style';
  import { federationAvailable, sharedDocumentPreview } from '$lib/federation';
  import { formatLabel, libraryHref, type LibraryItem } from '$lib/library';
  import type { IncomingItem, PackageConfigurationSummary } from '$lib/types/api';

  const FIRST_PAGE = 5;
  const DESKTOP_ROWS = 6;
  const NEXT_PAGE = 10;
  /** Pages fetched on their own to fill the folded list when dock apps took the first page's rows. */
  const FILL_PAGES = 3;

  /**
   * The newest Library favourites, with the icons the Library shows. Apps are not repeated here: an app's
   * own document is shown by the Apps dock. Hidden while there are none; "Show more" scrolls the rest.
   * Starred documents of other instances come first; they belong to the person and to no project.
   */
  let { projectId = '', apps = [], class: className = '' } = $props<{
    projectId?: string;
    apps?: PackageConfigurationSummary[];
    class?: string;
  }>();

  // The last visit's first page paints at once; the read below revalidates it.
  const remembered = readSnapshot<{ scope: string; items: LibraryItem[]; cursor: string | null }>(
    auth.getSnapshot().user?.email, 'starred',
  );
  const known = untrack(() => (remembered && remembered.scope === projectId ? remembered : null));
  let loaded = $state<LibraryItem[]>(known?.items ?? []);
  let cursor = $state<string | null>(known?.cursor ?? null);
  let loadingMore = $state(false);
  let moreError = $state<string | null>(null);
  let expanded = $state(false);
  let generation = 0;
  let fillPages = $state(0);

  const filters = (scope: string) => ({ favorites: true, sort: 'updated' as const, ...(scope ? { project_id: scope } : {}) });
  const items = $derived(loaded.filter((item) => !isDockAppDocument(item, apps)));
  // On a desktop layout the card scrolls its rows in place at once; the count says there are more than fit.
  let shared = $state<IncomingItem[]>([]);
  const count = $derived(items.length + shared.length);
  const visibleShared = $derived(listRows(shared, FIRST_PAGE, expanded || $desktopLists));
  const visible = $derived(listRows(items, Math.max(0, FIRST_PAGE - shared.length), expanded || $desktopLists));
  let scrolls = $state(false);
  const showCount = $derived($desktopLists && (scrolls || cursor !== null));

  $effect(() => {
    const scope = projectId;
    const request = ++generation;
    // The old scope's cursor must not page the new scope.
    // The first run keeps the remembered rows and their cursor; a changed scope starts over.
    if (!(known && scope === known.scope && request === 1)) cursor = null;
    fillPages = 0;
    const read = api.library.list(filters(scope), undefined, FIRST_PAGE)
      .then((page) => {
        if (request !== generation) return;
        loaded = page.items;
        cursor = page.next_cursor;
        moreError = null;
        writeSnapshot(auth.getSnapshot().user?.email, 'starred', { scope, items: page.items, cursor: page.next_cursor });
      })
      // Starred is a convenience: a failed read keeps the previous rows instead of an error on home.
      .catch(() => undefined);
    if (request === 1) trackInitialLoad(read);
  });

  $effect(() => {
    if (projectId || !$federationAvailable) { shared = []; return; }
    let live = true;
    void api.federation.items({ status: ['accepted'], kind: 'document', starred: true, limit: 100 })
      .then((page) => { if (live) shared = page.items; }, () => undefined);
    return () => { live = false; };
  });

  // Documents the Apps dock already shows are left out, so a page can come up short: fetch on, a few pages
  // at most, until the first rows are full or the Library has no more. Show more goes on from there.
  $effect(() => {
    if (cursor && !loadingMore && !moreError && items.length < FIRST_PAGE && fillPages < FILL_PAGES) {
      fillPages += 1;
      void showMore();
    }
  });

  async function showMore(): Promise<void> {
    if (!cursor || loadingMore) return;
    const request = generation;
    loadingMore = true;
    moreError = null;
    try {
      const page = await api.library.list(filters(projectId), cursor, NEXT_PAGE);
      if (request !== generation) return;
      const known = new Set(loaded.map((item) => `${item.kind}:${item.id}`));
      loaded = [...loaded, ...page.items.filter((item) => !known.has(`${item.kind}:${item.id}`))];
      cursor = page.next_cursor;
    } catch (caught) {
      if (request === generation) moreError = asApiError(caught).message || 'Could not load more.';
    } finally {
      loadingMore = false;
    }
  }
</script>

<!-- Hidden while there is nothing to show, but not when more favourites or a failed page await the person. -->
{#if count || moreError !== null || (cursor !== null && fillPages >= FILL_PAGES && !loadingMore)}
  <section class={`min-w-0 ${className}`} aria-label="Starred documents" data-testid="dashboard-starred">
    <HomeSectionHeader title="Starred documents" count={showCount ? count : null} countMore={cursor !== null} href="/library?favorites=true" linkLabel="All starred" linkTestId="dashboard-starred-library" />
    <Card class="min-w-0 overflow-hidden">
      <ExpandableRows bind:expanded bind:overflowing={scrolls} canExpand={canExpandList(count, FIRST_PAGE, cursor !== null)} hasMore={cursor !== null} {loadingMore} stalled={moreError !== null}
        onNearEnd={() => void showMore()} label="All starred documents" testId="dashboard-starred-more" rows={DESKTOP_ROWS}>
        <ul class="divide-y divide-separator">
          {#each visibleShared as item (item.item_id)}
            {@const preview = sharedDocumentPreview(item)}
            <li>
              <!-- Not preloaded on hover: opening the item tells its sender. -->
              <a href={preview.open_href} data-workspace-launch data-sveltekit-preload-data="off" class={HOME_ROW} data-testid="dashboard-starred-shared">
                <ResourceThumb item={{ ...preview.document!, size_bytes: 0 }} compact />
                <span class="min-w-0 flex-1" use:hscroll>
                  <span class="block whitespace-nowrap text-sm font-medium text-strong"><bdi>{preview.document!.title}</bdi></span>
                  <span class="block whitespace-nowrap text-xs text-muted">Shared by <bdi>{item.owner.display_name}</bdi> <bdi>{item.owner.handle}</bdi></span>
                </span>
              </a>
            </li>
          {/each}
          {#each visible as item (`${item.kind}:${item.id}`)}
            <li>
              <a href={libraryHref(item)} data-workspace-launch class={HOME_ROW} data-testid="dashboard-starred-item">
                <ResourceThumb {item} compact />
                <span class="min-w-0 flex-1" use:hscroll>
                  <span class="block whitespace-nowrap text-sm font-medium text-strong">{item.title ?? 'Untitled'}</span>
                  <span class="block whitespace-nowrap text-xs text-muted">{formatLabel(item.format)} · {formatActivityTime(item.updated_at)}</span>
                </span>
              </a>
            </li>
          {/each}
        </ul>
      </ExpandableRows>
      {#if moreError}
        <p class="border-t border-separator px-3 py-2 text-sm text-warning" role="alert">
          Could not load more: {moreError}
          <Button class="ml-2" size="sm" variant="secondary" onclick={() => void showMore()}>Try again</Button>
        </p>
      {/if}
    </Card>
  </section>
{/if}
