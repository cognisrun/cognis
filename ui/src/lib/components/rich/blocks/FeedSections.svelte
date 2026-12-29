<script lang="ts">
  // Rows written by other sources (an app's feeds): Markdown through the sanitizing renderer, links only http(s).
  // Lazy so the critical path carries none of it.
  import ExternalLinkMark from '$lib/components/ExternalLinkMark.svelte';
  import { safeUrl } from '$lib/rich-deliverable';
  import { renderInlineMarkdownNoLinks, renderMarkdown } from '$lib/markdown';

  export let rows: Record<string, unknown>[];

  $: headings = [...new Set(rows.map(row => String(row.section_heading ?? '')))];
</script>

<div class="feed-sections">
  {#each headings as heading}
    <section>
      {#if heading}<h4>{heading}</h4>{/if}
      {#each rows.filter(row => String(row.section_heading ?? '') === heading) as item}
        {@const href = typeof item.url === 'string' ? safeUrl(item.url) : ''}
        <article>
          {#if item.item}
            {#if href}<a class="feed-title" {href} target="_blank" rel="noopener noreferrer">{@html renderInlineMarkdownNoLinks(String(item.item))}<ExternalLinkMark {href} /></a>
            {:else}<strong class="feed-title">{@html renderInlineMarkdownNoLinks(String(item.item))}</strong>{/if}
          {/if}
          {#if item.body_md}<div class="feed-body">{@html renderMarkdown(String(item.body_md))}</div>{/if}
          {#if item.source_label}<small>{item.source_label}</small>{/if}
        </article>
      {/each}
    </section>
  {/each}
</div>

<style>
  .feed-sections { display:grid; gap:1.4rem; }
  .feed-sections h4 { margin:0 0 .35rem; }
  .feed-sections article { padding:.6rem 0; border-bottom:1px solid color-mix(in srgb,var(--rich-text) 12%,transparent); overflow-wrap:anywhere; }
  .feed-title { font-weight:600; color:var(--rich-text); }
  a.feed-title { text-decoration:underline; text-decoration-color:color-mix(in srgb,var(--rich-accent) 55%,transparent); text-underline-offset:.2em; }
  .feed-body :global(p) { margin:.3rem 0; line-height:1.5; }
  .feed-body :global(ul) { margin:.3rem 0; padding-inline-start:1.2rem; }
  .feed-sections small { display:block; font-size:var(--rich-fs-label); color:var(--rich-text-secondary); }
</style>
