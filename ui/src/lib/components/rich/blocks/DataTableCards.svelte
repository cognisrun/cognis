<script lang="ts">
  // The picture-card and list-row presentations of a data_table. DataTableBlock owns the rows,
  // paging, pending state and number formats; this only lays one page of them out.
  import Button from '../../ui/Button.svelte';
  import ImageIcon from 'lucide-svelte/icons/image';
  import Circle from 'lucide-svelte/icons/circle';
  import CircleCheck from 'lucide-svelte/icons/circle-check';
  import TriangleAlert from 'lucide-svelte/icons/triangle-alert';
  import OctagonAlert from 'lucide-svelte/icons/octagon-alert';
  import Info from 'lucide-svelte/icons/info';
  import { richMediaDisplayUrl } from '$lib/rich-deliverable';
  import { resolveNumberFormat, statusTone, toneLabel, type ResolvedNumberFormat } from '$lib/rich-value-tone';
  import { valueText, type ColumnDef } from '../block-helpers';
  import { ACTIVE_PENDING_PHASES, type PendingAction, type RowAction, type TableRowAction } from '../actions';
  import type { CardPlan } from '../table-cards';
  import RichIconTile from '../RichIconTile.svelte';
  import RowActionsCell from '../RowActionsCell.svelte';
  import DataTableCell from './DataTableCell.svelte';

  type Item = { id: string; row: Record<string, unknown>; pending: PendingAction | undefined };
  let { layout, items, plan, details, footers, rowKey, rowAction, rowActions, showActions, formats, numberFormat, openImage, refresh, discard }: {
    layout: 'cards' | 'list';
    items: Item[];
    plan: CardPlan;
    /** Columns shown in a card's disclosure when they have no part of their own. */
    details: ColumnDef[];
    footers: { label: string; text: string }[];
    rowKey: string;
    rowAction: RowAction | undefined;
    rowActions: TableRowAction[];
    showActions: boolean;
    formats: Record<string, Intl.NumberFormatOptions> | undefined;
    numberFormat: ResolvedNumberFormat;
    openImage: (image: { url: string; alt: string }, event: MouseEvent) => void;
    refresh: (() => void) | undefined;
    discard: ((id: string) => void) | undefined;
  } = $props();

  const toneIcons: Record<string, typeof Info> = { positive: CircleCheck, warning: TriangleAlert, critical: OctagonAlert, info: Info };
  const text = (row: Record<string, unknown>, column: ColumnDef | null) => column ? valueText(row[column.key]).trim() : '';
  const coverOf = (row: Record<string, unknown>) => {
    const value = plan.image ? row[plan.image.key] : null;
    return plan.image && typeof value === 'string' && value
      ? plan.image.images?.find(image => image.ref === value && typeof image.url === 'string' && image.url) ?? null : null;
  };
  // The shown image is the cover; other image columns stay out of the details.
  const extras = $derived(details.filter(column => column.format !== 'image' && column !== plan.title && column !== plan.subtitle
    && column !== plan.status && column !== plan.trailing && !plan.chips.includes(column)));
  const linkOf = (row: Record<string, unknown>, column: ColumnDef) => column.link ? row[column.link.value] : undefined;
  const busy = (item: Item) => !!item.pending && ACTIVE_PENDING_PHASES.includes(item.pending.phase);
  const locale = $derived(resolveNumberFormat(numberFormat).locale);
</script>

{#snippet state(item: Item)}
  {#if item.pending && item.pending.phase !== 'failed'}
    <span class="row-state" role="status">{item.pending.phase === 'saved' ? item.pending.done : item.pending.verb}</span>
  {:else if item.pending}
    <span class="row-state failed" role="alert">
      <span>Not saved · {item.pending.error}</span>
      {#if refresh}<Button variant="link" size="inline" onclick={() => refresh?.()}>Refresh</Button>{/if}
      <Button variant="link" size="inline" onclick={() => discard?.(item.pending!.id)}>Dismiss</Button>
    </span>
  {/if}
{/snippet}

<!-- A status column with a `link` keeps it: the badge text is the same control the table shows. -->
{#snippet badgeText(item: Item)}
  {#if plan.status?.link}
    <DataTableCell column={plan.status} value={item.row[plan.status.key]} {formats} {numberFormat} {openImage} linkValue={linkOf(item.row, plan.status)} />
  {:else}{text(item.row, plan.status)}{/if}
{/snippet}

{#snippet actions(item: Item, iconOnly: boolean)}
  {#if showActions}
    <div class="actions"><RowActionsCell row={item.row} {rowKey} {rowAction} {rowActions} {iconOnly} labelled={!iconOnly} /></div>
  {/if}
{/snippet}

{#if layout === 'cards'}
  <ul class="rich-table-cards" data-rich-table-layout="cards">
    {#each items as item (item.id)}
      {@const cover = coverOf(item.row)}
      {@const tone = statusTone(item.row[plan.toneKey])}
      {@const badge = text(item.row, plan.status)}
      {@const named = toneLabel(tone, locale)}
      <li class="card" aria-busy={busy(item) ? 'true' : undefined}>
        {#if plan.image}
          <div class="cover">
            {#if cover}
              <Button class="cover-open" variant="ghost" size="inline" aria-label={`Enlarge ${cover.alt || plan.image.label}`}
                onclick={event => openImage({ url: String(cover.url), alt: String(cover.alt || plan.image!.label) }, event)}>
                <img src={richMediaDisplayUrl(String(cover.url), 640)} alt={String(cover.alt || plan.image.label)} loading="lazy" decoding="async" />
              </Button>
            {:else}
              <span class="cover-empty" aria-hidden="true"><ImageIcon size={28} strokeWidth={1.5} /></span>
            {/if}
            {#if badge}<span class="badge on-cover tone-{tone ?? 'neutral'}">{@render badgeText(item)}{#if named}<span class="sr-only" lang={named.lang}> {named.label}</span>{/if}</span>{/if}
          </div>
        {/if}
        <div class="body">
          {#if badge && !plan.image}<span class="badge tone-{tone ?? 'neutral'}">{@render badgeText(item)}{#if named}<span class="sr-only" lang={named.lang}> {named.label}</span>{/if}</span>{/if}
          {#if plan.title}<strong class="title"><DataTableCell column={plan.title} value={item.row[plan.title.key]} {formats} {numberFormat} {openImage} linkValue={linkOf(item.row, plan.title)} /></strong>{/if}
          {#if plan.subtitle && text(item.row, plan.subtitle)}
            <span class="subtitle"><DataTableCell column={plan.subtitle} value={item.row[plan.subtitle.key]} {formats} {numberFormat} {openImage} linkValue={linkOf(item.row, plan.subtitle)} /></span>
          {/if}
          {#if plan.chips.length}
            <dl class="facts">
              {#each plan.chips as column (column.key)}
                {#if text(item.row, column)}
                  <div><dt>{column.label}</dt><dd><DataTableCell {column} value={item.row[column.key]} {formats} {numberFormat} {openImage} linkValue={linkOf(item.row, column)} /></dd></div>
                {/if}
              {/each}
            </dl>
          {/if}
          {#if extras.length}
            <details class="more">
              <summary>More details</summary>
              <dl>
                {#each extras as column (column.key)}
                  <div><dt>{column.label}</dt><dd><DataTableCell {column} value={item.row[column.key]} {formats} {numberFormat} {openImage} linkValue={linkOf(item.row, column)} /></dd></div>
                {/each}
              </dl>
            </details>
          {/if}
          {@render state(item)}
          {@render actions(item, false)}
        </div>
      </li>
    {/each}
  </ul>
{:else}
  <ul class="rich-table-list" data-rich-table-layout="list">
    {#each items as item (item.id)}
      {@const tone = statusTone(item.row[plan.toneKey])}
      {@const badge = text(item.row, plan.status)}
      {@const named = toneLabel(tone, locale)}
      {@const ToneIcon = toneIcons[tone ?? ''] ?? Circle}
      <li class="row" aria-busy={busy(item) ? 'true' : undefined}>
        <RichIconTile {tone} size="sm"><ToneIcon size={18} strokeWidth={2} /></RichIconTile>
        <div class="text">
          <span class="line">
            {#if plan.title}<strong class="title"><DataTableCell column={plan.title} value={item.row[plan.title.key]} {formats} {numberFormat} {openImage} linkValue={linkOf(item.row, plan.title)} /></strong>{/if}
            {#if named}<span class="sr-only" lang={named.lang}>{named.label}</span>{/if}
            {#if badge}<span class="badge tone-{tone ?? 'neutral'}">{@render badgeText(item)}</span>{/if}
          </span>
          {#if plan.subtitle && text(item.row, plan.subtitle)}
            <span class="subtitle"><DataTableCell column={plan.subtitle} value={item.row[plan.subtitle.key]} {formats} {numberFormat} {openImage} linkValue={linkOf(item.row, plan.subtitle)} /></span>
          {/if}
          {@render state(item)}
        </div>
        {#if plan.trailing && text(item.row, plan.trailing)}
          <span class="when"><DataTableCell column={plan.trailing} value={item.row[plan.trailing.key]} {formats} {numberFormat} {openImage} linkValue={linkOf(item.row, plan.trailing)} /></span>
        {/if}
        {@render actions(item, true)}
      </li>
    {/each}
  </ul>
{/if}
{#if footers.length}
  <dl class="totals">
    {#each footers as footer (footer.label)}<div><dt>{footer.label}</dt><dd>{footer.text}</dd></div>{/each}
  </dl>
{/if}

<style>
  ul { margin: 0; padding: 0; list-style: none; }
  .title { color: var(--rich-text); font-weight: var(--rich-fw-semibold); overflow-wrap: anywhere; }
  .subtitle { color: var(--rich-muted); font-size: var(--rich-fs-sm-plus); overflow-wrap: anywhere; }
  .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; }
  /* The badge sits on an opaque layer so a translucent tone stays legible over a photo. */
  .badge {
    display: inline-flex; align-items: center; gap: .375rem; align-self: flex-start;
    padding: .125rem .625rem; border-radius: var(--rich-radius-pill);
    background: linear-gradient(var(--rich-tone-bg), var(--rich-tone-bg)), var(--rich-surface-raised);
    color: var(--rich-tone-fg); font-size: var(--rich-fs-xs); font-weight: var(--rich-fw-semibold); white-space: nowrap;
  }
  .badge::before { content: ''; width: .4375rem; height: .4375rem; border-radius: 50%; background: currentColor; }
  .row-state { display: flex; flex-wrap: wrap; align-items: baseline; gap: .25rem .75rem; font-size: var(--rich-fs-xs); color: var(--rich-muted); }
  .row-state.failed { color: var(--rich-tone-danger-fg); }
  .actions { display: flex; flex-wrap: wrap; gap: var(--rich-space-2); }
  .actions :global(.row-actions) { flex-wrap: wrap; gap: var(--rich-space-2); }
  .actions :global(.row-action-submit:not(.row-action-icon)) { min-height: 2.5rem; padding: 0 var(--rich-space-4); border-radius: var(--rich-radius-md); white-space: nowrap; }
  /* A row action that opens a form is a link-styled trigger in a table; on a card it is a button. */
  .actions :global(.row-action-trigger:not(.row-action-icon)) {
    min-height: 2.5rem; padding: 0 var(--rich-space-4); justify-content: center;
    border-radius: var(--rich-radius-md); background: var(--rich-surface-raised);
    box-shadow: inset 0 0 0 1px var(--rich-line); color: var(--rich-text); font-weight: var(--rich-fw-semibold); text-decoration: none;
  }

  /* Picture cards */
  .rich-table-cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 20rem), 1fr)); gap: var(--rich-space-4); }
  .card {
    display: flex; flex-direction: column; min-width: 0; overflow: hidden;
    border-radius: calc(var(--rich-radius-lg) + .375rem);
    background: var(--rich-surface-raised);
    box-shadow: 0 0 0 1px var(--rich-line), 0 1px 3px var(--rich-shadow);
  }
  /* One inset tone for the cover and the chips, derived from the text colour so every family's surface shows it. */
  .card { --inset-bg: color-mix(in srgb, var(--rich-text) 6%, var(--rich-surface-raised)); }
  .cover { position: relative; aspect-ratio: 16 / 8.5; background: var(--inset-bg); }
  .cover :global(.cover-open) { display: block; width: 100%; height: 100%; border-radius: 0; }
  .cover img { display: block; width: 100%; height: 100%; object-fit: cover; }
  .cover-empty { display: grid; place-items: center; width: 100%; height: 100%; color: var(--rich-muted); }
  .badge.on-cover { position: absolute; inset: var(--rich-space-3) auto auto var(--rich-space-3); box-shadow: 0 1px 4px var(--rich-shadow); }
  .body { display: flex; flex-direction: column; align-items: flex-start; gap: var(--rich-space-1); flex: 1; padding: var(--rich-space-4); }
  .card .title { font-size: var(--rich-fs-lg); letter-spacing: var(--rich-ls-snug); }
  .facts, .more dl { display: grid; grid-template-columns: repeat(auto-fit, minmax(6rem, 1fr)); gap: var(--rich-space-2); width: 100%; margin: var(--rich-space-3) 0 0; }
  .facts div, .more dl div { min-width: 0; padding: var(--rich-space-2) var(--rich-space-3); border-radius: var(--rich-radius-md); background: var(--inset-bg); }
  dt { color: var(--rich-muted); font-size: var(--rich-fs-xs); }
  dd { margin: .125rem 0 0; color: var(--rich-text); font-size: var(--rich-fs-sm-plus); font-weight: var(--rich-fw-semibold); font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
  .more { width: 100%; margin-top: var(--rich-space-2); font-size: var(--rich-fs-sm); }
  .more summary { cursor: pointer; color: var(--rich-accent); }
  .card .actions { margin-top: auto; padding-top: var(--rich-space-3); }

  /* List rows */
  .rich-table-list {
    border-radius: calc(var(--rich-radius-lg) + .375rem); overflow: hidden;
    background: var(--rich-surface-raised);
    box-shadow: 0 0 0 1px var(--rich-line), 0 1px 3px var(--rich-shadow);
  }
  .row { display: flex; align-items: center; gap: var(--rich-space-3); padding: var(--rich-space-3) var(--rich-space-4); }
  .row + .row { border-top: 1px solid var(--rich-line); }
  .row .text { display: flex; flex: 1; flex-direction: column; gap: .125rem; min-width: 0; }
  .line { display: flex; flex-wrap: wrap; align-items: center; gap: var(--rich-space-1) var(--rich-space-2); }
  .when { color: var(--rich-text-secondary); font-size: var(--rich-fs-sm-plus); white-space: nowrap; font-variant-numeric: tabular-nums; }
  @media (max-width: 639px) {
    .row { flex-wrap: wrap; }
    .row .when { margin-inline-start: auto; }
  }

  .totals { display: flex; flex-wrap: wrap; gap: var(--rich-space-2) var(--rich-space-5); margin: var(--rich-space-3) 0 0; font-size: var(--rich-fs-sm-plus); }
  .totals div { display: flex; gap: var(--rich-space-2); }
  .totals dd { margin: 0; }
</style>
