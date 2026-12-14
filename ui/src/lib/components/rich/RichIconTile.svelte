<script lang="ts">
  // A rounded tile that holds an icon. The tone colours it from the document's tone tokens; without
  // one it uses the document accent. Shared by the focus callout, list rows and empty states.
  import type { Snippet } from 'svelte';
  import { statusTone } from '$lib/rich-value-tone';

  let { tone = '', size = 'md', children }: { tone?: unknown; size?: 'sm' | 'md'; children: Snippet } = $props();
  // Unknown and neutral tones keep the neutral tile; only a real status tone gets its colour.
  const canonical = $derived(statusTone(tone));
</script>

<span class="rich-icon-tile {size}" class:accent={tone === 'accent'}
  class:tone-positive={canonical === 'positive'} class:tone-warning={canonical === 'warning'}
  class:tone-critical={canonical === 'critical'} class:tone-info={canonical === 'info'}
  class:tone-neutral={!canonical && tone !== 'accent'} aria-hidden="true">{@render children()}</span>

<style>
  .rich-icon-tile {
    display: inline-grid;
    flex: none;
    place-items: center;
    border-radius: var(--rich-radius-lg);
    background: var(--rich-tone-bg);
    color: var(--rich-tone-fg);
  }
  .rich-icon-tile.md { width: 2.75rem; height: 2.75rem; }
  .rich-icon-tile.sm { width: 2.25rem; height: 2.25rem; border-radius: var(--rich-radius-md); }
  .rich-icon-tile.accent {
    background: color-mix(in srgb, var(--rich-accent) 14%, var(--rich-surface-raised));
    color: var(--rich-accent);
  }
</style>
