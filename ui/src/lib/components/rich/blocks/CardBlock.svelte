<script lang="ts">
  import { renderInlineMarkdown, renderInlineMarkdownNoLinks, renderMarkdown } from '$lib/markdown';
  import {
    blockChildren,
    blockMedia,
    blockText,
    blockTitle,
    safeUrl,
    type RichBlock,
    type RichMediaUrlFor,
  } from '$lib/rich-deliverable';
  import { blockSpan, blockSurface, blockTone } from '../block-helpers';
  import ExternalLinkMark from '$lib/components/ExternalLinkMark.svelte';
  import RichBlockList from '../RichBlockList.svelte';
  import RichIcon from '../RichIcon.svelte';
  import RichMedia from '../RichMedia.svelte';
  import { getActionsContext } from '../actions';
  import { byline, editionLanguage } from '../edition';
  const cs = editionLanguage();
  const actionState = getActionsContext()?.state;

  export let block: RichBlock;
  export let sources: Record<string, unknown>[] = [];
  export let mediaUrlFor: RichMediaUrlFor = () => '';
  // Standalone block types that reuse the card visual treatment (e.g.
  // `action`) pass their own type through so debugging/contract assertions
  // that key off `data-rich-block-type` still see the authored type.
  export let dataBlockType = 'card';

  $: children = blockChildren(block);
  $: tone = blockTone(block);
  $: surface = blockSurface(block);
  $: span = blockSpan(block);
  $: variant = ['editorial', 'feature', 'status', 'action', 'metric', 'compact', 'visual'].includes(String(block.variant))
    ? String(block.variant) : 'editorial';
  $: href = typeof block.run === 'string' ? '' : safeUrl(block.href);
  $: summary = blockText(block, 'summary') || blockText(block, 'dek');
  $: media = blockMedia(block);
  // Read-only signal from RichMedia: true only once an image source exists
  // and has not failed to load. Starts false and updates asynchronously
  // once the browser resolves (or fails to resolve) the image.
  let mediaVisible = false;
  function fitPicture(node: HTMLElement) {
    function loaded(event: Event) {
      const img = event.target;
      if (img instanceof HTMLImageElement && img.naturalWidth) {
        img.style.objectFit = img.naturalWidth <= img.naturalHeight ? 'contain' : 'cover';
      }
    }
    node.addEventListener('load', loaded, true);
    return { destroy: () => node.removeEventListener('load', loaded, true) };
  }
  // `visual` is an image-forward treatment: a full-width cover image above
  // the header/summary/body that opens the shared lightbox. Without a
  // resolvable image (no media authored, an unresolvable source, or a failed
  // load) it degrades to the same flat card layout as every other variant.
  $: isVisualMedia = variant === 'visual' && mediaVisible;
</script>

{#if block.variant === 'news'}
  <article use:fitPicture class="story" class:lead={!!block.lead} class:hero={block.size === 'hero'} class:row={!!block.compact} class:bare={!mediaVisible} data-rich-block-type="card" data-rich-card-variant="news">
    <RichMedia {media} {mediaUrlFor} fallbackAlt={blockTitle(block)} placementOverride="cover" displayWidth={960} bind:hasVisibleMedia={mediaVisible} />
    {#if block.initial && !mediaVisible}<span class="masthead" aria-hidden="true">{block.initial}</span>{/if}
    <div>
      <small>{byline(block, cs())}<ExternalLinkMark {href} language={cs()} /></small>
      <h3><a href={href || undefined} target="_blank" rel="noreferrer">{blockTitle(block)}</a></h3>
      {#if block.content}<p>{blockText(block)}</p>{/if}
    </div>
  </article>
{:else}
<article
  class="rich-card rich-card-{variant} tone-{tone}"
  class:has-media={isVisualMedia}
  data-rich-block-type={dataBlockType}
  data-rich-card-variant={variant}
  data-rich-surface={surface}
  style:grid-column={span ? `span ${span}` : undefined}
>
  <RichMedia
    {media}
    fallbackAlt={blockTitle(block)}
    {mediaUrlFor}
    placementOverride={variant === 'visual' ? 'cover' : ''}
    zoomable={variant === 'visual'}
    caption={blockTitle(block)}
    displayWidth={960}
    bind:hasVisibleMedia={mediaVisible}
  />
  <div class="rich-card-body">
    <div class="rich-card-header">
      {#if block.icon && variant !== 'visual'}<RichIcon icon={block.icon} label={blockText(block, 'icon_label')} />{/if}
      <div>
        {#if blockText(block, 'eyebrow')}<span class="rich-eyebrow">{@html renderInlineMarkdown(blockText(block, 'eyebrow'))}</span>{/if}
        {#if blockTitle(block)}
          {#if href}<h4><a href={href} target="_blank" rel="noreferrer">{@html renderInlineMarkdownNoLinks(blockTitle(block))}<ExternalLinkMark {href} language={cs()} /></a></h4>
          {:else}<h4>{@html renderInlineMarkdown(blockTitle(block))}</h4>{/if}
        {/if}
      </div>
    </div>
    {#if summary}<p class="rich-card-summary">{@html renderInlineMarkdown(summary)}</p>{/if}
    {#if blockText(block)}<div class="rich-markdown">{@html renderMarkdown(blockText(block))}</div>{/if}
    {#if children.length > 0}<RichBlockList blocks={children} {sources} {mediaUrlFor} />{/if}
    {#if typeof block.run === 'string' && $actionState?.interactive}
      {#await import('../ActionControl.svelte') then module}<svelte:component this={module.default} name={block.run} />{/await}
    {/if}
  </div>
</article>
{/if}

<style>
  .story { overflow:hidden; background:var(--rich-surface); border-radius:var(--rich-radius-sm-plus); color:var(--rich-text); overflow-wrap:anywhere; }
  .story > div { padding:1.25rem; }
  /* A story without an image is a smaller text card, not an empty picture frame. */
  .story.bare:not(.row) { border-top:3px solid color-mix(in srgb,var(--rich-accent) 55%,transparent); }
  .story.bare:not(.row) > div { padding:1rem 1.25rem; }
  .story.bare:not(.row) h3 { font-size:1.2rem; }
  .lead.bare { display:block; }
  .lead.bare h3 { font-size:1.5rem; }
  .story :global(.rich-media) { margin:0; width:100%; }
  .story :global(.rich-media img) { width:100%; height:auto; aspect-ratio:2.4; max-height:18rem; object-fit:cover; }
  .story small { font-size:var(--rich-fs-label); color:var(--rich-text-secondary); font-weight:550; }
  .story h3 { margin:.5rem 0; font-size:1.4rem; line-height:1.16; text-wrap:balance; }
  .story h3 a { color:inherit; display:block; text-decoration:none; }
  .story a:hover { text-decoration:underline; }
  .story p { margin:0; font-size:max(1rem,16px); line-height:1.5; color:var(--rich-text-secondary); }
  .lead { display:grid; grid-template-columns:42% 1fr; align-items:center; }
  .lead :global(.rich-media img) { aspect-ratio:1.6; }
  .lead h3 { font-size:1.9rem; }
  .hero :global(.rich-media img) { aspect-ratio:2.2; max-height:26rem; }
  .hero h3 { font-size:2.1rem; }
  .masthead { flex:0 0 3.5rem; height:3.5rem; display:grid; place-items:center; border-radius:.65rem; background:color-mix(in srgb,var(--rich-text) 9%,transparent); color:var(--rich-text-secondary); font-size:1.5rem; font-weight:650; }
  .story.row { background:none; max-width:48rem; }
  .row > div { padding:0; display:flex; flex-wrap:wrap; align-items:center; gap:.75rem; }
  .row h3 { order:-1; font-size:1.125rem; margin:0; }
  @media(max-width: 700px) {
    .lead { display:block; }
    .story > div { padding:1rem; }
    .story h3 a { min-height:44px; display:flex; align-items:center; }
    .story.row > div { display:block; padding:0; }
  }
</style>
