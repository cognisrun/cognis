<script lang="ts">
  import { namedIcon } from './rich-icons';

  export let icon: unknown;
  export let label = '';

  $: value = typeof icon === 'string' ? icon.trim() : '';
  $: named = namedIcon(value);
  // Emoji and Unicode symbols are rendered as text. Named icons are intentionally
  // limited to the UI's vendored Lucide set; arbitrary markup is never accepted.
  $: symbol = !named && value && !/^[a-z0-9 _-]+$/i.test(value) ? value : '';
</script>

{#if named}
  <span class="rich-icon" aria-label={label || undefined} title={label || undefined} data-rich-icon={value}>
    <svelte:component this={named} size={18} strokeWidth={2} aria-hidden={!label} />
  </span>
{:else if symbol}
  <span class="rich-icon rich-icon-symbol" aria-label={label || undefined} title={label || undefined} data-rich-icon={symbol} aria-hidden={!label}>{symbol}</span>
{/if}

<style>
  .rich-icon {
    display: inline-grid;
    width: 2rem;
    height: 2rem;
    flex: 0 0 auto;
    place-items: center;
    border-radius: .7rem;
    background: color-mix(in srgb, var(--rich-accent) 12%, transparent);
    color: var(--rich-accent-soft);
  }

  .rich-icon-symbol {
    font-size: 1.1rem;
    line-height: 1;
  }
</style>
