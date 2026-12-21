<script lang="ts">
  /**
   * The whole item: quick actions, key facts, its source, attached work, the note (editable
   * when the list declares how) and its history. A side sheet on a wide screen, a bottom
   * sheet on a phone.
   */
  import Check from 'lucide-svelte/icons/check';
  import Clock from 'lucide-svelte/icons/clock';
  import Pencil from 'lucide-svelte/icons/pencil';
  import UserRoundPlus from 'lucide-svelte/icons/user-round-plus';
  import MessageCircle from 'lucide-svelte/icons/message-circle';
  import ExternalLink from 'lucide-svelte/icons/external-link';
  import Trash2 from 'lucide-svelte/icons/trash-2';
  import Scale from 'lucide-svelte/icons/scale';
  import type { Snippet } from 'svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { namedIcon } from '$lib/components/rich/rich-icons';
  import type { ItemCopy } from '$lib/items/copy';
  import type { ItemSlotName, ItemView } from '$lib/items/types';

  export interface HistoryEntry { at: string; actor: string; text: string }

  let {
    open, item, copy, fields = [], note = null, history = [], labels = {}, onpick, onsavenote, onclose, work,
  }: {
    open: boolean;
    item: ItemView | null;
    copy: ItemCopy;
    fields?: Array<{ label: string; value: string }>;
    /** The row's note, and whether saving it is possible. */
    note?: { value: string; editable: boolean } | null;
    history?: HistoryEntry[];
    labels?: Partial<Record<ItemSlotName, string>>;
    onpick: (slot: ItemSlotName, anchor: HTMLElement) => void;
    onsavenote: (text: string) => void;
    onclose: () => void;
    work?: Snippet<[string[]]>;
  } = $props();

  const ICONS = { done: Check, snooze: Clock, edit: Pencil, decide: Scale, delegate: UserRoundPlus, ask: MessageCircle, open: ExternalLink, drop: Trash2 };
  const QUICK: ItemSlotName[] = ['done', 'snooze', 'delegate', 'ask', 'edit', 'open', 'drop'];
  let wide = $state(typeof window !== 'undefined' && window.innerWidth >= 720);
  let draft = $state('');
  let noteKey = '';
  $effect(() => {
    // A new item (or a changed saved note) starts the draft from the row.
    const key = `${item?.key}\u0000${note?.value ?? ''}`;
    if (open && key !== noteKey) { noteKey = key; draft = note?.value ?? ''; }
    if (open) wide = window.innerWidth >= 720;
  });
  const KindIcon = $derived(namedIcon(item?.kind?.icon));
  const quick = $derived(QUICK.filter((slot) => item?.slots.includes(slot)));
</script>

<Sheet open={open && !!item} onClose={onclose} side={wide ? 'right' : 'bottom'} label={item?.title ?? copy.details} class="item-detail-panel">
  {#snippet header()}
    {#if item}
      <div class="item-detail-head" data-testid="item-detail">
        <h2 class="item-detail-title">{item.title}</h2>
        <div class="item-detail-meta">
          {#if item.kind}<span style:color={item.kind.hue ? `rgb(var(--chart-hue-${item.kind.hue}))` : null}>{#if KindIcon}<KindIcon size={14} aria-hidden="true" />{/if}{item.kind.label}</span>{/if}
          {#if item.due}<span class="due {item.due.tone}"><Clock size={14} aria-hidden="true" />{item.due.text}</span>{/if}
        </div>
      </div>
    {/if}
  {/snippet}
  {#if item}
    <div class="item-detail">
      {#if quick.length}
        <div class="item-detail-actions">
          {#each quick as slot (slot)}
            {@const Icon = ICONS[slot]}
            <Button variant={slot === 'done' ? 'primary' : 'secondary'} size="sm" class="item-detail-action" data-item-slot={slot}
              onclick={(event) => onpick(slot, event.currentTarget as HTMLElement)}><Icon size={15} aria-hidden="true" />{labels[slot] ?? copy[slot]}</Button>
          {/each}
        </div>
      {/if}
      {#if fields.length}
        <dl class="item-detail-fields">
          {#each fields as field (field.label)}<div><dt>{field.label}</dt><dd>{field.value}</dd></div>{/each}
        </dl>
      {/if}
      {#if item.source}
        <section class="item-detail-section" aria-label={copy.source}>
          <h3>{copy.source}</h3>
          <p class="item-detail-source">
            {#if item.source.url}<a href={item.source.url} target="_blank" rel="noopener noreferrer">{item.source.label}<ExternalLink size={14} aria-hidden="true" /></a>
            {:else}{item.source.label}{/if}
          </p>
        </section>
      {/if}
      {#if item.work.length}
        <section class="item-detail-section" aria-label={copy.work}>
          <h3>{copy.work}</h3>
          {#if work}{@render work(item.work)}{:else}<p class="item-detail-muted" data-work-items={item.work.join(' ')}>{copy.workPending} · {item.work.length}</p>{/if}
        </section>
      {/if}
      {#if note}
        <section class="item-detail-section">
          <h3><label for="item-detail-note">{copy.note}</label></h3>
          {#if note.editable}
            <textarea id="item-detail-note" class="item-detail-note" rows="3" maxlength="4000" bind:value={draft}></textarea>
            {#if draft !== note.value}
              <div class="item-detail-note-actions"><Button size="sm" onclick={() => onsavenote(draft)}>{copy.saveNote}</Button></div>
            {/if}
          {:else}<p id="item-detail-note" class="item-detail-text">{note.value || '—'}</p>{/if}
        </section>
      {/if}
      {#if history.length}
        <section class="item-detail-section" aria-label={copy.history}>
          <h3>{copy.history}</h3>
          <ol class="item-detail-history">
            {#each history as entry, index (index)}
              <li><span class="when">{entry.at}</span><span>{entry.actor ? `${entry.actor}: ` : ''}{entry.text}</span></li>
            {/each}
          </ol>
        </section>
      {/if}
    </div>
  {/if}
</Sheet>

<style>
  .item-detail-head { min-width: 0; }
  .item-detail-title { margin: 0; font-size: 1.125rem; font-weight: 650; line-height: 1.3; overflow-wrap: anywhere; }
  .item-detail-meta { display: flex; flex-wrap: wrap; gap: .25rem .75rem; margin-top: .25rem; color: rgb(var(--color-muted)); font-size: .8125rem; }
  .item-detail-meta span { display: inline-flex; align-items: center; gap: .25rem; }
  .item-detail-meta .due.late { color: rgb(var(--color-danger)); font-weight: 600; }
  .item-detail-meta .due.today { color: rgb(var(--color-warning)); font-weight: 600; }
  .item-detail { display: flex; flex-direction: column; gap: 1.25rem; }
  .item-detail-actions { display: flex; flex-wrap: wrap; gap: .5rem; }
  .item-detail-actions :global(.item-detail-action) { gap: .375rem; min-height: 44px; }
  .item-detail-fields { display: grid; gap: .5rem; margin: 0; }
  .item-detail-fields div { display: grid; grid-template-columns: minmax(6rem, 35%) 1fr; gap: .75rem; font-size: .875rem; }
  .item-detail-fields dt { color: rgb(var(--color-secondary)); font-weight: 550; }
  .item-detail-fields dd { margin: 0; overflow-wrap: anywhere; }
  .item-detail-section h3 { margin: 0 0 .375rem; font-size: .875rem; font-weight: 550; color: rgb(var(--color-secondary)); }
  .item-detail-source a { display: inline-flex; align-items: center; gap: .3rem; color: rgb(var(--color-accent)); }
  .item-detail-muted, .item-detail-text { margin: 0; color: rgb(var(--color-muted)); font-size: .875rem; white-space: pre-wrap; }
  .item-detail-note {
    width: 100%; padding: .5rem .75rem; border-radius: .625rem; border: 1px solid rgb(var(--color-control-border));
    background: rgb(var(--color-surface)); color: inherit; font: inherit; resize: vertical;
  }
  .item-detail-note-actions { display: flex; justify-content: flex-end; margin-top: .5rem; }
  .item-detail-history { display: flex; flex-direction: column; gap: .5rem; margin: 0; padding: 0; list-style: none; font-size: .875rem; }
  .item-detail-history li { display: grid; grid-template-columns: auto 1fr; gap: .75rem; }
  .item-detail-history .when { color: rgb(var(--color-muted)); font-variant-numeric: tabular-nums; }
</style>
