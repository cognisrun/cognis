<script lang="ts">
  import { sectionLinkHref } from '$lib/rich-deliverable';

  /** A section's trailing action link, `{label, href}`, as authored. */
  export let link: unknown;

  $: record = link && typeof link === 'object' ? (link as Record<string, unknown>) : null;
  $: href = sectionLinkHref(record?.href);
  $: label = typeof record?.label === 'string' ? record.label : '';
</script>

{#if href && label}<a class="rich-section-link" {href}>{label}</a>{/if}
