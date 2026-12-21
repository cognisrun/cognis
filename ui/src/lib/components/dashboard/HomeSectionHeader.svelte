<script lang="ts">
  import type { Snippet } from 'svelte';

  import Button from '$lib/components/ui/Button.svelte';
  import { HOME_HEADER_ACTION } from '$lib/dashboard/row-style';

  /** Sentence-case section title with an optional count and a quiet link on the right. */
  let { title, count = null, countMore = false, href = null, linkLabel = '', linkTestId = undefined, onLink = undefined, children }: {
    title: string;
    count?: number | null;
    /** There are more than `count` (the server has further pages): shown as `count+`. */
    countMore?: boolean;
    href?: string | null;
    linkLabel?: string;
    linkTestId?: string;
    onLink?: () => void;
    children?: Snippet;
  } = $props();
</script>

<div class="mb-2 flex min-w-0 items-baseline justify-between gap-3">
  <h2 class="flex min-w-0 items-baseline gap-2 text-base font-semibold text-strong">
    {title}
    {#if count !== null && count > 0}<span class="text-sm font-normal tabular-nums text-muted" data-testid="home-section-count">{count}{countMore ? '+' : ''}</span>{/if}
  </h2>
  {#if children}{@render children()}{/if}
  {#if href}
    <a {href} class={`${HOME_HEADER_ACTION} text-accent hover:text-accent-hover`} data-testid={linkTestId}>{linkLabel}</a>
  {:else if onLink}
    <Button variant="link" size="inline" class={HOME_HEADER_ACTION} data-testid={linkTestId} onclick={onLink}>{linkLabel}</Button>
  {/if}
</div>
