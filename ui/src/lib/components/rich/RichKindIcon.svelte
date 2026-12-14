<script lang="ts">
  // A small rounded tile holding a named icon in one of the theme's hue tokens: the mark of a kind of item
  // in a list heading or row. Without a hue it uses the document accent. Decorative unless it has a label.
  import './rich-chart-hues.css';
  import { CHART_HUE_TOKENS } from '$lib/rich-chart-colors';
  import { namedIcon } from './rich-icons';

  let { icon, hue = '', label = '', size = 'md' }: { icon: unknown; hue?: unknown; label?: string; size?: 'sm' | 'md' } = $props();
  const Icon = $derived(namedIcon(icon));
  const token = $derived(typeof hue === 'string' && (CHART_HUE_TOKENS as readonly string[]).includes(hue) ? hue : '');
</script>

{#if Icon}
  <span class="kind-icon {size}" style:--kind-hue={token ? `rgb(var(--chart-hue-${token}))` : null}
    role={label ? 'img' : undefined} aria-label={label || undefined} title={label || undefined} aria-hidden={label ? undefined : 'true'}>
    <Icon size={size === 'sm' ? 16 : 18} strokeWidth={2} aria-hidden="true" />
  </span>
{/if}

<style>
  .kind-icon {
    --hue: var(--kind-hue, var(--rich-accent));
    display: inline-grid; flex: none; place-items: center;
    background: color-mix(in srgb, var(--hue) 16%, var(--rich-surface-raised));
    color: var(--hue);
  }
  .kind-icon.sm { width: 1.75rem; height: 1.75rem; border-radius: var(--rich-radius-md); }
  .kind-icon.md { width: 2.25rem; height: 2.25rem; border-radius: var(--rich-radius-md); }
</style>
