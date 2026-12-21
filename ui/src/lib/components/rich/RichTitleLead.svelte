<script lang="ts">
  import Newspaper from 'lucide-svelte/icons/newspaper';
  import { getContext } from 'svelte';
  const loadIcon = getContext<(() => Promise<typeof import('./RichAppIcon.svelte')>) | undefined>('reader-app-icon');
  import DeliverableIcon from '../DeliverableIcon.svelte';
  import type { TitleIcon } from './title-icon';

  /** The document icon as a rounded tile exactly one line of the title tall (`1lh`), at the start of the title. */
  let { lead, entry }: { lead?: TitleIcon; entry?: string } = $props();
</script>

{#if entry && loadIcon}
  {#await loadIcon() then icon}
    <icon.default {entry} />
  {/await}
{:else if lead}
<span class="rich-title-lead" data-testid="rich-header-icon">
  <!-- Decorative next to the title, which already names the document. -->
  <DeliverableIcon icon={{ ...lead.icon, alt: '' }} src={lead.src} size="fill">
    {#snippet fallback()}<Newspaper size={15} aria-hidden="true" />{/snippet}
  </DeliverableIcon>
</span>
{/if}

<style>
  .rich-title-lead {
    display: inline-flex; flex: none; box-sizing: border-box; width: 1lh; height: 1lh; overflow: hidden;
    border-radius: .28lh;
  }
</style>
