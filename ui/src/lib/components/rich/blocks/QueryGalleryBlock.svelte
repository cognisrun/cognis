<script lang="ts">
  import ImageIcon from 'lucide-svelte/icons/image';
  import Button from '$lib/components/ui/Button.svelte';
  import {
    blockTitle, richMediaDisplayUrl, type RichBlock, type RichGalleryFallbackImage, type RichMediaUrlFor,
  } from '$lib/rich-deliverable';
  import { statusTone } from '$lib/rich-value-tone';
  import { cropRegion, type Crop } from '../image-crop';
  import RegionOutlines from '../RegionOutlines.svelte';
  import { LIGHTBOX_LOAD_ERROR, lightboxOwner, type LightboxImage } from '../lightbox';
  import { getLiveContext, linkTarget } from '../live-data';
  import { getRichViewerContext } from '../viewer-context';

  /**
   * A gallery of data rows: large picture cards. A card sets the block's link param, or
   * without a link enlarges its picture in the shared viewer.
   */
  let { block, mediaUrlFor }: { block: RichBlock; mediaUrlFor: RichMediaUrlFor } = $props();
  const live = getLiveContext();
  const liveState = live?.state;
  const viewer = getRichViewerContext();
  const openLightbox = lightboxOwner();

  type Card = {
    title: string; caption: string; badges: { label: string; tone: string | null }[];
    src: string; target: string | number | null; image: LightboxImage | null; regions: Crop[];
  };
  const text = (value: unknown) => typeof value === 'string' ? value.trim() : '';
  const czech = $derived((viewer?.language() ?? '').toLowerCase().startsWith('cs'));
  const link = $derived(block.link && typeof block.link === 'object' && !Array.isArray(block.link)
    ? block.link as { param?: unknown; value?: unknown; page?: string } : null);
  const title = $derived(blockTitle(block));
  // The authored picture for rows without one (an authorized media key), else the icon placeholder.
  const fallbackKey = $derived.by(() => {
    const media = block.fallback_image as RichGalleryFallbackImage | null | undefined;
    return media && typeof media === 'object' && typeof media.key === 'string' ? media.key : '';
  });
  const fallbackSrc = $derived(fallbackKey ? mediaUrlFor(fallbackKey) : '');
  // Only images the evaluation authorized have a media URL; anything else shows the placeholder.
  const cards = $derived.by((): Card[] => (Array.isArray(block.items) ? block.items : []).flatMap((row) => {
    if (!row || typeof row !== 'object') return [];
    const values = row as Record<string, unknown>;
    const name = text(values.title);
    if (!name) return [];
    const ref = text(values.image);
    const src = /^art_[0-9a-f]{32}$/.test(ref) ? mediaUrlFor(`media_${ref.slice(4)}`) : '';
    const caption = text(values.caption);
    const target = link && typeof link.param === 'string' && typeof link.value === 'string'
      ? linkTarget($liveState, link.param, values[link.value]) : null;
    const regions = (Array.isArray(values.regions) ? values.regions : [])
      .map(cropRegion).filter(region => region !== null);
    return [{
      title: name, caption, src, target, regions,
      badges: (Array.isArray(values.badges) ? values.badges : [{ label: values.badge, tone: values.tone }])
        .map(b => ({ label: text(b?.label), tone: statusTone(b?.tone) })).filter(b => b.label),
      image: src ? { src, alt: name, caption: caption ? `${name} · ${caption}` : name, regions } : null,
    }];
  }));
  const images = $derived(cards.flatMap(card => card.image ? [card.image] : []));
  let failed = $state<Record<string, true>>({});
  // Natural sizes of the loaded pictures. Kept for every picture, not only those with regions:
  // a live update can add regions to an image that stays in place and so loads no more.
  let sizes = $state<Record<string, [number, number]>>({});
  function measure(src: string, event: Event) {
    const { naturalWidth, naturalHeight } = event.currentTarget as HTMLImageElement;
    if (naturalWidth && naturalHeight) sizes[src] = [naturalWidth, naturalHeight];
  }
  let previewError = $state('');
  const label = (card: Card) => [card.title, ...card.badges.map(b => b.label), card.caption].filter(Boolean).join(', ');

  function select(card: Card) {
    if (!link || typeof link.param !== 'string' || card.target === null) return;
    if (link.page) viewer?.openPage?.(link.page, { [link.param]: card.target });
    else live?.change(link.param, card.target);
  }
  async function enlarge(card: Card, event: Event) {
    if (!card.image) return;
    previewError = '';
    try {
      await openLightbox(images, images.indexOf(card.image), {
        label: title || card.title, returnFocus: event.currentTarget as HTMLElement,
      });
    } catch {
      previewError = LIGHTBOX_LOAD_ERROR;
    }
  }
</script>

{#snippet face(card: Card)}
  <span class="qg-frame">
    {#if card.src && !failed[card.src]}
      <!-- A picture with regions is shown whole, so cropping never hides an outline. -->
      <img src={richMediaDisplayUrl(card.src, 960)} alt="" loading="lazy" decoding="async"
        class:whole={card.regions.length > 0}
        onload={(event) => measure(card.src, event)}
        onerror={() => failed = { ...failed, [card.src]: true }} />
      {#if card.regions.length && sizes[card.src]}
        <RegionOutlines regions={card.regions} width={sizes[card.src][0]} height={sizes[card.src][1]} />
      {/if}
    {:else if fallbackSrc && !failed[fallbackSrc]}
      <img src={richMediaDisplayUrl(fallbackSrc, 960)} alt="" loading="lazy" decoding="async" data-gallery-fallback
        onerror={() => failed = { ...failed, [fallbackSrc]: true }} />
    {:else}
      <span class="qg-placeholder" data-gallery-placeholder><ImageIcon size={32} aria-hidden="true" /></span>
    {/if}
    {#if card.badges.length}
      <span class="qg-badges">
        {#each card.badges as badge}
          <span class="qg-badge" data-tone={badge.tone ?? 'neutral'}>{badge.label}</span>
        {/each}
      </span>
    {/if}
  </span>
  <span class="qg-text">
    <span class="qg-title">{card.title}</span>
    {#if card.caption}<span class="qg-caption">{card.caption}</span>{/if}
  </span>
{/snippet}

<section class="qg" class:hero={block.size === 'hero'} data-rich-block-type="gallery" aria-label={title || (czech ? 'Galerie' : 'Gallery')}>
  {#if title}<h4 class="qg-heading">{title}</h4>{/if}
  {#if block.__data_status === 'loading'}
    <ul class="qg-grid" role="status" aria-label={czech ? 'Načítání' : 'Loading'}>
      {#each [0, 1, 2] as index (index)}<li class="qg-card qg-skeleton"><span class="qg-frame"></span></li>{/each}
    </ul>
  {:else if block.__data_status === 'failed' || block.__data_status === 'unavailable'}
    <p class="qg-note" role="status">{czech ? 'Obrázky se nepodařilo načíst.' : 'The pictures could not be loaded.'}</p>
  {:else if !cards.length}
    <p class="qg-note">{text(block.empty) || (czech ? 'Zatím tu nic není.' : 'Nothing here yet.')}</p>
  {:else}
    <ul class="qg-grid">
      {#each cards as card, index (index)}
        <li>
          {#if link ? card.target !== null : !!card.image}
            <Button class="qg-card qg-action" variant="ghost" size="inline" aria-label={label(card)}
              onclick={(event: MouseEvent) => link ? select(card) : enlarge(card, event)}>
              {@render face(card)}
            </Button>
          {:else}
            <div class="qg-card">{@render face(card)}</div>
          {/if}
        </li>
      {/each}
    </ul>
  {/if}
  {#if previewError}<p class="qg-note" role="status">{previewError}</p>{/if}
</section>

<style>
  .qg { display: flex; min-width: 0; max-width: 100%; flex-direction: column; gap: var(--rich-space-3, .75rem); }
  .qg-heading { margin: 0; }
  .qg-note { margin: 0; color: var(--rich-text-secondary); font-size: var(--rich-fs-sm, .875rem); }
  /* One column on phones, then as many 17rem+ columns as fit. */
  .qg-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 17rem), 1fr));
    gap: var(--rich-space-4, 1rem); margin: 0; padding: 0; list-style: none;
  }
  .qg-grid > li { display: flex; min-width: 0; }
  .qg-grid :global(.qg-card) {
    display: flex; width: 100%; min-width: 0; flex-direction: column; align-items: stretch; justify-content: flex-start;
    gap: 0; padding: 0; overflow: hidden; border: 1px solid var(--rich-line); border-radius: var(--rich-radius-md, .5rem);
    background: var(--rich-surface-raised); color: var(--rich-text); text-align: start; white-space: normal;
  }
  .qg-grid :global(.qg-action) { cursor: pointer; }
  .qg-grid :global(.qg-action:hover) { border-color: var(--rich-accent); }
  .qg-grid :global(.qg-action:focus-visible) { outline: 2px solid var(--rich-accent); outline-offset: 2px; }
  /* A fixed 4:3 frame, so pictures loading in never move the layout. */
  .qg-frame { position: relative; display: block; width: 100%; aspect-ratio: 4 / 3; background: var(--rich-surface-wash); }
  .qg-frame img { display: block; width: 100%; height: 100%; object-fit: cover; }
  .qg-frame img.whole { object-fit: contain; }
  .hero .qg-grid { grid-template-columns: minmax(0, 1fr); }
  .hero .qg-frame { max-height: 480px; }
  .hero .qg-frame:has(img) { aspect-ratio: auto; }
  .hero .qg-frame img { height: auto; max-height: 480px; }
  .qg-placeholder { display: grid; width: 100%; height: 100%; place-items: center; color: var(--rich-muted); }
  .qg-skeleton .qg-frame { animation: qg-pulse 1.4s ease-in-out infinite; }
  @keyframes qg-pulse { 50% { opacity: .55; } }
  @media (prefers-reduced-motion: reduce) { .qg-skeleton .qg-frame { animation: none; } }
  .qg-badges {
    position: absolute; top: var(--rich-space-2, .5rem); left: var(--rich-space-2, .5rem); max-width: calc(100% - 1rem);
    display: flex; gap: .25rem; flex-wrap: wrap;
  }
  .qg-badge {
    max-width: 100%;
    overflow: hidden; padding: .2rem .6rem; border: 1px solid var(--rich-line); border-radius: 999px;
    background: var(--rich-surface-raised); color: var(--rich-text); font-size: var(--rich-fs-xs, .75rem);
    font-weight: var(--rich-fw-semibold, 600); text-overflow: ellipsis; white-space: nowrap;
  }
  /* Tone washes are translucent in dark themes: lay them over the opaque surface so the
     pill stays readable on any picture. */
  .qg-badge[data-tone='positive'] { border-color: var(--rich-tone-success-border); background: linear-gradient(var(--rich-tone-success-bg), var(--rich-tone-success-bg)), var(--rich-surface-raised); color: var(--rich-tone-success-fg); }
  .qg-badge[data-tone='warning'] { border-color: var(--rich-tone-warning-border); background: linear-gradient(var(--rich-tone-warning-bg), var(--rich-tone-warning-bg)), var(--rich-surface-raised); color: var(--rich-tone-warning-fg); }
  .qg-badge[data-tone='critical'] { border-color: var(--rich-tone-danger-border); background: linear-gradient(var(--rich-tone-danger-bg), var(--rich-tone-danger-bg)), var(--rich-surface-raised); color: var(--rich-tone-danger-fg); }
  .qg-badge[data-tone='info'] { border-color: var(--rich-tone-info-border); background: linear-gradient(var(--rich-tone-info-bg), var(--rich-tone-info-bg)), var(--rich-surface-raised); color: var(--rich-tone-info-fg); }
  .qg-text { display: flex; min-width: 0; flex-direction: column; gap: .2rem; padding: var(--rich-space-3, .75rem); }
  /* Explicit sizes: a linked card is a Button, an unlinked one a plain box; both read alike. */
  .qg-title { font-size: var(--rich-fs-md, 1rem); font-weight: var(--rich-fw-semibold, 600); line-height: var(--rich-lh-snug, 1.3); overflow-wrap: anywhere; }
  .qg-caption { color: var(--rich-text-secondary); font-size: var(--rich-fs-sm, .875rem); line-height: var(--rich-lh-snug, 1.3); overflow-wrap: anywhere; }
</style>
