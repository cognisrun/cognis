<script lang="ts">
  /**
   * Quick capture: free text, read for a date and time while typing ("zítra v 9", "on Friday")
   * and shown as chips before Enter. Enter adds, Shift+Enter adds and opens the new item, Esc
   * clears. The action validates what it receives again.
   */
  import Plus from 'lucide-svelte/icons/plus';
  import Clock from 'lucide-svelte/icons/clock';
  import X from 'lucide-svelte/icons/x';
  import Tag from 'lucide-svelte/icons/tag';
  import List from 'lucide-svelte/icons/list';
  import Button from '$lib/components/ui/Button.svelte';
  import { parseWhen } from '$lib/items/parse-when';
  import { timeZone } from '$lib/rich-chart-time';
  import type { ItemCopy, ItemLanguage } from '$lib/items/copy';

  let {
    copy, language, zone, morning, evening, placeholder = '', kind = '', destination = '', busy = false, now = () => Date.now(), onsubmit,
  }: {
    copy: ItemCopy;
    language: ItemLanguage;
    zone: string;
    morning: number;
    evening: number;
    placeholder?: string;
    /** The kind new items get, as the list labels it. */
    kind?: string;
    /** Where new items go (the capture action's label). */
    destination?: string;
    busy?: boolean;
    now?: () => number;
    onsubmit: (entry: { title: string; at: number | null; open: boolean }) => Promise<boolean>;
  } = $props();

  let text = $state('');
  let ignoreTime = $state(false);
  let input = $state<HTMLInputElement>();
  // The full example only where it fits; a phone-width card shows the short one.
  let cardWidth = $state(0);
  const example = $derived(cardWidth >= 480 ? copy.capturePlaceholder : copy.capturePlaceholderShort);
  const parsed = $derived(text.trim() ? parseWhen(text, { now: now(), zone, morning, evening }) : null);
  const at = $derived(ignoreTime ? null : parsed?.at ?? null);
  const whenLabel = $derived(at === null ? '' : new Intl.DateTimeFormat(language === 'cs' ? 'cs-CZ' : 'en-GB', {
    timeZone: timeZone(zone), weekday: 'short', day: 'numeric', month: 'numeric', hour: 'numeric', minute: '2-digit', hourCycle: 'h23',
  }).format(at).replace(/,/g, '').replace(/(\S)\s+(\d+:\d\d)$/, language === 'cs' ? '$1 v $2' : '$1 $2'));
  $effect(() => { if (!text.trim()) ignoreTime = false; });

  export function focus() { input?.focus(); }

  async function submit(open: boolean) {
    const title = (ignoreTime ? text.trim() : parsed?.title || text.trim()).slice(0, 500);
    if (!title || busy) return;
    if (await onsubmit({ title, at, open })) text = '';
  }
  function keydown(event: KeyboardEvent) {
    if (event.key === 'Enter' && !event.isComposing) { event.preventDefault(); void submit(event.shiftKey); }
    else if (event.key === 'Escape') { event.preventDefault(); text = ''; input?.blur(); }
  }
</script>

<div class="item-capture" class:active={!!text.trim()} bind:clientWidth={cardWidth} data-testid="item-capture">
  <span class="item-capture-plus" aria-hidden="true"><Plus size={16} /></span>
  <input bind:this={input} bind:value={text} class="item-capture-input" type="text" maxlength="500" enterkeyhint="done"
    aria-label={copy.add} placeholder={placeholder || example} onkeydown={keydown} disabled={busy} />
  {#if !text.trim()}<kbd class="item-capture-key" aria-hidden="true">n</kbd>{/if}
  {#if text.trim()}
    <div class="item-capture-chips" aria-live="polite">
      {#if kind}<span class="item-capture-chip accent"><Tag size={13} aria-hidden="true" />{kind}</span>{/if}
      {#if at !== null}
        <span class="item-capture-chip when"><Clock size={13} aria-hidden="true" /><span data-testid="capture-when">{whenLabel}</span>
          <Button variant="ghost" size="inline" class="item-capture-unset" aria-label={copy.removeWhen} onclick={() => { ignoreTime = true; input?.focus(); }}><X size={12} /></Button>
        </span>
      {/if}
      {#if destination}<span class="item-capture-chip"><List size={13} aria-hidden="true" />{destination}</span>{/if}
    </div>
    <p class="item-capture-hint">{copy.captureHint}</p>
  {/if}
</div>

<style>
  .item-capture {
    display: flex; flex-wrap: wrap; align-items: center; gap: .375rem .625rem; margin-bottom: .75rem; padding: .5rem .75rem;
    border-radius: var(--rich-radius-card, .875rem); background: var(--rich-surface-solid, rgb(var(--color-surface)));
    box-shadow: var(--rich-shadow-surface, var(--shadow-surface)); color: var(--rich-text, rgb(var(--color-foreground)));
    font-family: var(--rich-font-sans, inherit);
  }
  .item-capture:focus-within { outline: 2px solid color-mix(in srgb, var(--rich-accent, rgb(var(--color-accent))) 55%, transparent); }
  .item-capture-plus {
    display: grid; place-items: center; width: 1.75rem; height: 1.75rem; flex: none; border-radius: 50%;
    background: color-mix(in srgb, var(--rich-accent, rgb(var(--color-accent))) 14%, transparent); color: var(--rich-accent, rgb(var(--color-accent)));
  }
  .item-capture-input {
    flex: 1; min-width: 0; min-height: 2.25rem; border: 0; outline: none; background: transparent; color: inherit;
    font: inherit; font-size: max(1rem, 16px);
  }
  /* The whole capture card shows focus (focus-within above); one ring, not two. */
  .item-capture-input:focus-visible { outline: none; box-shadow: none; }
  .item-capture-input::placeholder { color: var(--rich-muted, rgb(var(--color-muted))); }
  .item-capture-key {
    padding: 0 .35rem; border-radius: .3rem; font: inherit; font-size: .75rem; font-weight: 600; color: var(--rich-muted, rgb(var(--color-muted)));
    background: color-mix(in srgb, var(--rich-text, rgb(var(--color-foreground))) 8%, transparent);
  }
  @media not ((hover: hover) and (pointer: fine)) { .item-capture-key { display: none; } }
  .item-capture-chips, .item-capture-hint { flex-basis: 100%; padding-left: 2.375rem; }
  .item-capture-chips { display: flex; flex-wrap: wrap; gap: .375rem; }
  .item-capture-chip {
    display: inline-flex; align-items: center; gap: .3rem; padding: .2rem .6rem; border-radius: 999px; white-space: nowrap;
    font-size: .8rem; font-weight: 550; color: var(--rich-text-secondary, rgb(var(--color-secondary)));
    background: color-mix(in srgb, var(--rich-text, rgb(var(--color-foreground))) 7%, transparent);
  }
  .item-capture-chip.accent { color: var(--rich-accent, rgb(var(--color-accent))); background: color-mix(in srgb, var(--rich-accent, rgb(var(--color-accent))) 13%, transparent); }
  .item-capture-chip.when { color: var(--rich-tone-info-fg, rgb(var(--color-info))); background: var(--rich-tone-info-bg, color-mix(in srgb, rgb(var(--color-info)) 13%, transparent)); }
  .item-capture-chip :global(.item-capture-unset) { color: inherit; opacity: .7; }
  .item-capture-hint { margin: 0; font-size: .75rem; color: var(--rich-muted, rgb(var(--color-muted))); }
</style>
