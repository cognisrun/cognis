<script lang="ts">
  /** The `?` sheet: the reader's keys in their profile, and the shortcuts this document adds. */
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import { isMobile } from '$lib/stores/viewport';
  import { keymapProfile, shortcutRows, type DeclaredShortcut } from '$lib/rich/keymap';

  let { shortcuts, language, onclose }: {
    shortcuts: readonly DeclaredShortcut[];
    language: 'cs' | 'en';
    onclose: () => void;
  } = $props();

  const rows = $derived(shortcutRows($keymapProfile, language, shortcuts));
  const own = $derived(rows.filter((row) => row.declared));
  const standard = $derived(rows.filter((row) => !row.declared));
  const text = $derived(language === 'cs'
    ? { title: 'Klávesové zkratky', app: 'Tato aplikace', all: $keymapProfile === 'vim' ? 'Všude (Vim)' : 'Všude', or: 'nebo' }
    : { title: 'Keyboard shortcuts', app: 'This app', all: $keymapProfile === 'vim' ? 'Everywhere (Vim)' : 'Everywhere', or: 'or' });
</script>

{#snippet list(entries: typeof rows)}
  <dl class="shortcut-list">
    {#each entries as row (row.label)}
      <div class="shortcut-row" data-shortcut-row={row.declared ? 'declared' : 'standard'}>
        <dt>{row.label}</dt>
        <dd>{#each row.keys as key, index (key)}{#if index}<span class="shortcut-or">{text.or}</span>{/if}{#each key.split(' ') as cap, capIndex (capIndex)}<kbd>{cap}</kbd>{/each}{/each}</dd>
      </div>
    {/each}
  </dl>
{/snippet}

<Sheet open={true} onClose={onclose} side={$isMobile ? 'bottom' : 'right'} label={text.title} class="shortcut-sheet">
  <div class="shortcut-body" data-testid="shortcut-sheet">
    {#if own.length}
      <h3>{text.app}</h3>
      {@render list(own)}
    {/if}
    <h3>{text.all}</h3>
    {@render list(standard)}
  </div>
</Sheet>

<style>
  .shortcut-body { padding: 0 1rem 1rem; }
  h3 { margin: 1rem 0 .25rem; font-size: .8125rem; font-weight: 600; color: rgb(var(--color-muted)); text-transform: none; }
  .shortcut-list { margin: 0; border-radius: .75rem; background: rgb(var(--color-surface)); }
  .shortcut-row {
    display: flex; align-items: center; justify-content: space-between; gap: 1rem; min-height: 44px; padding: 0 .875rem;
  }
  .shortcut-row + .shortcut-row { border-top: 1px solid rgb(var(--color-separator)); }
  dt { font-size: .9375rem; }
  dd { margin: 0; display: flex; align-items: center; gap: .25rem; flex: none; }
  kbd {
    min-width: 1.5rem; padding: .1rem .4rem; border-radius: .375rem; text-align: center;
    font: inherit; font-size: .8125rem; font-weight: 600;
    background: color-mix(in srgb, rgb(var(--color-foreground)) 8%, transparent);
  }
  .shortcut-or { color: rgb(var(--color-muted)); font-size: .75rem; padding: 0 .125rem; }
</style>
