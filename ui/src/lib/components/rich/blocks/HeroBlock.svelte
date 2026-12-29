<script lang="ts">
  import { renderInlineMarkdown } from '$lib/markdown';
  import {
    blockChildren,
    blockMedia,
    blockText,
    blockTitle,
    type RichBlock,
    type RichMediaUrlFor,
  } from '$lib/rich-deliverable';
  import { heroBadges } from '../hero-badges';
  import RichBlockList from '../RichBlockList.svelte';
  import RichMedia from '../RichMedia.svelte';
  import RichTitleLead from '../RichTitleLead.svelte';
  import { getTitleIcon } from '../title-icon';

  const titleIcon = getTitleIcon();
  export let block: RichBlock;
  export let sources: Record<string, unknown>[] = [];
  export let mediaUrlFor: RichMediaUrlFor = () => '';

  $: children = blockChildren(block);
  $: tags = heroBadges(block.badges ?? block.tags);
  $: media = blockMedia(block);
  // An `aside` image sits beside the title on a wide screen and is hidden on a phone; any other hero image is the background.
  $: aside = Boolean(media) && (media as Record<string, unknown>).placement === 'aside';
  $: hasMedia = Boolean(media) && !aside;
  // Only the document's own title block is tagged with a heading level (1 on its own page, 2 inside a host).
  $: lead = block.__document_heading_level === 1 || block.__document_heading_level === 2 ? $titleIcon : null;
  // Persisted authored dashboards also use `dek` for the hero summary.
  $: subtitle = blockText(block, 'subtitle') || blockText(block, 'dek');
</script>

<section class="rich-hero" class:has-media={hasMedia} class:has-aside={aside} data-rich-block-type="hero">
  {#if hasMedia}
    <!-- A hero image (e.g. an agent-generated banner) renders as a
         full-bleed background behind the identity block, with a legibility
         gradient so title/subtitle text stays readable over any photo. -->
    <RichMedia media={media} fallbackAlt={blockTitle(block)} {mediaUrlFor} placementOverride="background"
      loading="eager" displayWidth={1920} />
  {/if}
  <div class="rich-hero-content">
    {#if tags.length > 0}
      <div class="rich-chip-row rich-hero-badges">{#each tags as tag}<span class={`tone-${tag.tone}`}>{@html renderInlineMarkdown(tag.label)}</span>{/each}</div>
    {/if}
    {#if blockText(block, 'eyebrow')}<div class="rich-eyebrow">{@html renderInlineMarkdown(blockText(block, 'eyebrow'))}</div>{/if}
    {#if blockTitle(block)}
      {#if block.__document_heading_level === 1}<h1 class:has-title-icon={!!lead}>{#if lead}<RichTitleLead {lead} /><span class="rich-title-text">{@html renderInlineMarkdown(blockTitle(block))}</span>{:else}{@html renderInlineMarkdown(blockTitle(block))}{/if}</h1>{:else}<h2 class:has-title-icon={!!lead}>{#if lead}<RichTitleLead {lead} /><span class="rich-title-text">{@html renderInlineMarkdown(blockTitle(block))}</span>{:else}{@html renderInlineMarkdown(blockTitle(block))}{/if}</h2>{/if}
    {/if}
    {#if subtitle}<p class="rich-lede">{@html renderInlineMarkdown(subtitle)}</p>
    {:else if block.__data_status === 'loading' && Array.isArray(block.__pending_fields) && block.__pending_fields.some((key) => key === 'subtitle' || key === 'dek')}
      <!-- A summary bound to data keeps its line while the data loads, so the page does not move down when it arrives. -->
      <p class="rich-lede" aria-hidden="true">&nbsp;</p>
    {/if}
    {#if children.length > 0}<div class="rich-stack"><RichBlockList blocks={children} {sources} {mediaUrlFor} /></div>{/if}
  </div>
  {#if aside}
    <div class="rich-hero-aside">
      <RichMedia {media} fallbackAlt={blockTitle(block)} {mediaUrlFor} placementOverride="cover" loading="eager" displayWidth={640} />
    </div>
  {/if}
</section>
