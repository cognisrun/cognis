<script lang="ts">
  import DeliverableIcon from '$lib/components/DeliverableIcon.svelte';
  import { fileKindIcons } from '$lib/components/library/file-kind-icons';
  import HomeSectionHeader from './HomeSectionHeader.svelte';
  import { linkPreviews } from '$lib/cognis-links';
  import { hscroll } from '$lib/dashboard/hscroll';
  import { RECENT_DOCUMENTS_MIN, resolveRecentDocuments } from '$lib/dashboard/home';
  import { recentItems } from '$lib/dashboard/recent-items';
  import { fileKind, formatLabel } from '$lib/library';
  import type { LinkPreviewItem, PackageConfigurationSummary } from '$lib/types/api';

  const LIMIT = 12;

  /**
   * The documents opened lately on this device, as one small row of tiles. Apps are not repeated here:
   * the Apps strip always shows them. Hidden until there are two: a lone tile looks broken.
   */
  let { apps = [], class: className = '' } = $props<{ apps?: PackageConfigurationSummary[]; class?: string }>();

  // Titles, icons and access come from the link-preview lookup (one batched request, cached).
  let previews = $state(new Map<string, LinkPreviewItem>());
  const links = $derived($recentItems.slice(0, 12));
  $effect(() => {
    const current = links;
    let live = true;
    for (const { href } of current) {
      linkPreviews.resolve(href).then((item) => {
        if (live) previews = new Map(previews).set(href, item);
      }, () => undefined);
    }
    return () => { live = false; };
  });
  const documents = $derived(resolveRecentDocuments(links, previews, apps).slice(0, LIMIT));
</script>

{#if documents.length >= RECENT_DOCUMENTS_MIN}
  <section class={`min-w-0 ${className}`} aria-label="Recently opened" data-testid="dashboard-recent-documents">
    <HomeSectionHeader title="Recently opened" />
    <div class="flex min-w-0 gap-3 py-1" use:hscroll>
      {#each documents as entry (entry.key)}
        {@const KindIcon = fileKindIcons[fileKind({ kind: entry.document.kind, format: entry.document.format, title: entry.document.title })]}
        <a href={entry.openHref} data-workspace-launch data-testid="dashboard-recent-document" title={`${entry.title} · ${formatLabel(entry.document.format)}`}
          class="flex w-40 shrink-0 flex-col items-center gap-1.5 rounded-xl p-1.5 text-center hover:bg-raised/60 focus-visible:outline focus-visible:outline-accent">
          <span class="flex h-12 w-12 items-center justify-center rounded-2xl bg-inset text-accent" aria-hidden="true">
            <DeliverableIcon icon={entry.document.icon ?? null} size="fill">
              {#snippet fallback()}<KindIcon size={20} />{/snippet}
            </DeliverableIcon>
          </span>
          <span class="line-clamp-2 w-full break-words text-xs leading-snug text-secondary">{entry.title}</span>
        </a>
      {/each}
    </div>
  </section>
{/if}
