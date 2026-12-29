<script lang="ts">
  /**
   * Who has an item now, and who it waits on when that is someone else: `holder → waiting on`.
   * A person shows as a round initials avatar, an agent as a rounded square with the agent glyph;
   * the names are always written out, so nothing depends on colour or shape alone.
   */
  import Bot from 'lucide-svelte/icons/bot';
  import ArrowRight from 'lucide-svelte/icons/arrow-right';
  import type { ItemCopy } from '$lib/items/copy';
  import { holderLine, initials, type Holder } from '$lib/items/holder';

  let { holder, copy }: { holder: Holder; copy: ItemCopy } = $props();
  const line = $derived(holderLine(holder));
</script>

{#if line}
  <span class="owner-chip" data-owner-chip data-holder-kind={line.kind || null}
    aria-label={line.waitingOn ? `${copy.holder}: ${line.holder}, ${copy.waitingOn} ${line.waitingOn}` : `${copy.holder}: ${line.holder}`}>
    <span class="owner-avatar" class:agent={line.kind === 'agent'} aria-hidden="true">
      {#if line.kind === 'agent'}<Bot size={11} strokeWidth={2.5} />{:else}{initials(line.holder)}{/if}
    </span>
    <span class="owner-name" aria-hidden="true">{line.holder}</span>
    {#if line.waitingOn}
      <ArrowRight size={12} aria-hidden="true" />
      <span class="owner-avatar" aria-hidden="true">{initials(line.waitingOn)}</span>
      <span class="owner-name" aria-hidden="true">{line.waitingOn}</span>
    {/if}
  </span>
{/if}

<style>
  .owner-chip {
    display: inline-flex; align-items: center; gap: .3rem; max-width: 18rem; min-width: 0;
    padding: .0625rem .5rem .0625rem .125rem; border-radius: 999px;
    background: color-mix(in srgb, var(--item-text, rgb(var(--color-foreground))) 7%, transparent);
    color: var(--item-text, rgb(var(--color-foreground))); font-weight: 550;
  }
  .owner-avatar {
    flex: none; display: inline-grid; place-items: center; width: 1.125rem; height: 1.125rem; border-radius: 50%;
    background: var(--item-text, rgb(var(--color-foreground))); color: var(--item-surface, rgb(var(--color-surface)));
    font-size: .5625rem; font-weight: 700; letter-spacing: -.02em;
  }
  .owner-avatar.agent { border-radius: .3rem; background: var(--item-accent, rgb(var(--color-accent))); color: rgb(var(--color-on-accent)); }
  .owner-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
