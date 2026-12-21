<script lang="ts">
  import ChevronRight from 'lucide-svelte/icons/chevron-right';
  import Link2Off from 'lucide-svelte/icons/link-2-off';
  import { linkSubtitle } from '$lib/cognis-links';
  import DeliverableIcon from '$lib/components/DeliverableIcon.svelte';
  import { fileKindIcons } from '$lib/components/library/file-kind-icons';
  import AppIcon from '$lib/components/packages/AppIcon.svelte';
  import { fileKind } from '$lib/library';
  import type { LinkPreviewItem } from '$lib/types/api';

  /**
   * A Cognis link in a message: an app opens like its tile in Apps (icon, name, the link's own words),
   * a document shows its kind and title, and a target the reader cannot open stays visible but muted.
   */
  let { item, text }: { item: LinkPreviewItem; text: string } = $props();

  const subtitle = $derived(item.available ? linkSubtitle(item, text) : null);
  const name = $derived(item.app?.title ?? item.document?.title ?? '');
  const KindIcon = $derived(item.document ? fileKindIcons[fileKind({ kind: item.document.kind, format: item.document.format, title: item.document.title })] : null);
</script>

{#if item.available && item.open_href}
  <a href={item.open_href} class="cognis-link-chip" class:app={item.kind === 'app'} data-testid="cognis-link-chip" data-kind={item.kind}
    aria-label={subtitle ? `${name}, ${subtitle}` : name}>
    {#if item.app}
      <AppIcon app={item.app.app} src={item.app.icon_url} class="h-9 w-9" />
    {:else if item.document?.icon}
      <span class="kind-icon"><DeliverableIcon icon={item.document.icon} size="fill">
        {#snippet fallback()}{#if KindIcon}<KindIcon size={16} aria-hidden="true" />{/if}{/snippet}
      </DeliverableIcon></span>
    {:else if KindIcon}
      <span class="kind-icon"><KindIcon size={16} aria-hidden="true" /></span>
    {/if}
    <span class="cognis-link-chip-text">
      <span class="cognis-link-chip-name">{name}</span>
      {#if subtitle}<span class="cognis-link-chip-subtitle">{subtitle}</span>{/if}
    </span>
    <ChevronRight size={16} class="cognis-link-chip-chevron" aria-hidden="true" />
  </a>
{:else}
  <span class="cognis-link-chip unavailable" data-testid="cognis-link-chip" data-kind="unavailable">
    <span class="kind-icon"><Link2Off size={16} aria-hidden="true" /></span>
    <span class="cognis-link-chip-text">
      <span class="cognis-link-chip-name">Unavailable</span>
      {#if text && !/^(?:https?:\/\/|\/)/.test(text)}<span class="cognis-link-chip-subtitle">{text}</span>{/if}
    </span>
  </span>
{/if}

<style>
  .cognis-link-chip {
    display: inline-flex; align-items: center; gap: 0.625rem; max-width: 100%; min-height: 44px;
    margin: 0.125rem 0; padding: 0.25rem 0.5rem 0.25rem 0.375rem; vertical-align: middle;
    border: 1px solid rgb(var(--color-control-border)); border-radius: 0.75rem; background: rgb(var(--color-surface));
    color: rgb(var(--color-foreground)); text-decoration: none; line-height: 1.25; transition: border-color 120ms, background-color 120ms;
  }
  /* Prose links (a user's bubble underlines and recolours them) must not restyle the chip. */
  a.cognis-link-chip.cognis-link-chip { color: rgb(var(--color-foreground)); text-decoration: none; }
  .cognis-link-chip:not(.app) { min-height: 2.25rem; gap: 0.5rem; padding-left: 0.5rem; }
  a.cognis-link-chip:hover { border-color: rgb(var(--color-border-strong)); background: rgb(var(--color-raised)); text-decoration: none; }
  a.cognis-link-chip:focus-visible { outline: 2px solid rgb(var(--color-accent)); outline-offset: 2px; }
  .cognis-link-chip.unavailable { color: rgb(var(--color-muted)); border-style: dashed; background: transparent; }
  .kind-icon { display: inline-flex; width: 1.25rem; height: 1.25rem; flex-shrink: 0; align-items: center; justify-content: center; color: rgb(var(--color-accent)); }
  .unavailable .kind-icon { color: inherit; }
  .cognis-link-chip-text { display: flex; min-width: 0; flex-direction: column; }
  .cognis-link-chip-name { overflow: hidden; font-size: 0.875rem; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
  .cognis-link-chip-subtitle { overflow: hidden; color: rgb(var(--color-secondary)); font-size: 0.75rem; text-overflow: ellipsis; white-space: nowrap; }
  .unavailable .cognis-link-chip-subtitle { color: inherit; }
  .cognis-link-chip :global(.cognis-link-chip-chevron) { flex-shrink: 0; margin-left: 0.125rem; color: rgb(var(--color-muted)); }
</style>
