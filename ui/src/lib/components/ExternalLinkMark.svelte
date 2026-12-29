<script lang="ts">
  // Marks a link that leaves Cognis. Renders nothing for an in-app link, so callers pass any href.
  // Styling lives in markdown.css with the Markdown renderer's copy of the same marker.
  import { externalLinkLabel, isExternalUrl } from '$lib/external-link';

  export let href: string | null | undefined;
  /** Edition or viewer language: a BCP 47 tag, or true for Czech. Defaults to the page language. */
  export let language: string | boolean | undefined = undefined;
</script>

{#if isExternalUrl(href)}<span class="external-link-mark" role="img" aria-label={externalLinkLabel(language)}></span>{/if}
