<script lang="ts">
  import ExternalLink from 'lucide-svelte/icons/external-link';
  import ChevronRight from 'lucide-svelte/icons/chevron-right';
  import Button from '$lib/components/ui/Button.svelte';
  import type { RichMediaUrlFor } from '$lib/rich-deliverable';
  import PersonAvatar from '../genealogy/PersonAvatar.svelte';
  import {
    cellText, externalUrl, popupField, type Copy, type MapPoint, type PointRow, type PopupLink, type PopupSpec, type Row,
  } from './map';

  /**
   * The declared sections of a point's popup: subtitle, key-value rows, the `point_rows` list and
   * buttons. Values are text from named columns, never markup. `usable` tells whether a link works
   * for a row, `follow` runs it and `leave` runs before an external link opens.
   */
  let { point, spec, rows, loading, copy, mediaUrlFor, usable, follow, leave }: {
    point: MapPoint; spec: PopupSpec; rows: PointRow[]; loading: boolean; copy: Copy; mediaUrlFor: RichMediaUrlFor;
    usable: (link: PopupLink, row: Row) => boolean; follow: (link: PopupLink, row: Row) => void; leave: () => void;
  } = $props();
  const subtitle = $derived(spec.subtitle ? cellText(point.row[spec.subtitle]) : '');
  const fields = $derived((spec.fields ?? [])
    .map(field => popupField(field.label, cellText(point.row[field.value])))
    .filter(field => field.value));
  const listLink = $derived(spec.list?.link);
</script>

{#if subtitle}<p class="map-popup-subtitle">{subtitle}</p>{/if}
{#if fields.length}
  <dl class="map-popup-fields">
    {#each fields as field, index (index)}
      <div class:long={field.long}><dt>{field.label}</dt><dd>{field.value}</dd></div>
    {/each}
  </dl>
{/if}
{#if spec.list}
  <section class="map-popup-list" aria-label={spec.list.title || undefined}>
    {#if spec.list.title}<h4>{spec.list.title}</h4>{/if}
    {#if rows.length}
      <ul>
        {#each rows as item (item.key)}
          {@const linked = !!listLink && usable(listLink, item.row)}
          <li>
            {#if linked && listLink}
              <Button class="map-popup-row" variant="ghost" size="inline" onclick={() => follow(listLink, item.row)}
                aria-label={item.subtitle ? `${item.title}, ${item.subtitle}` : item.title}>
                {@render rowBody(item)}
                <ChevronRight size={16} aria-hidden="true" />
              </Button>
            {:else}
              <div class="map-popup-row">{@render rowBody(item)}</div>
            {/if}
          </li>
        {/each}
      </ul>
    {:else}
      <p class="map-popup-empty" role="status">{loading ? copy.loading : spec.list.empty ?? copy.nothingHere}</p>
    {/if}
  </section>
{/if}
{#if spec.actions?.length}
  <div class="map-popup-actions">
    {#each spec.actions as action, index (index)}
      {#if action.url}
        {@const href = externalUrl(point.row[action.url])}
        {#if href}
          <a class="map-popup-external" {href} target="_blank" rel="noopener noreferrer" onclick={leave}>
            <ExternalLink size={16} aria-hidden="true" /><span>{action.label}</span>
          </a>
        {/if}
      {:else if action.link && usable(action.link, point.row)}
        {@const link = action.link}
        <Button variant="secondary" size="sm" onclick={() => follow(link, point.row)}>{action.label}</Button>
      {/if}
    {/each}
  </div>
{/if}

{#snippet rowBody(item: PointRow)}
  <PersonAvatar photo={item.photo} crop={item.crop} gender={cellText(item.row.gender)} size={36} {mediaUrlFor} round />
  <span class="map-popup-text">
    <span class="map-popup-primary">{item.title}</span>
    {#if item.subtitle}<span class="map-popup-secondary">{item.subtitle}</span>{/if}
  </span>
{/snippet}

<style>
  .map-popup-subtitle { margin: -.4rem 0 0; color: var(--rich-text-secondary); font-size: var(--rich-fs-sm, .875rem); overflow-wrap: anywhere; }
  .map-popup-fields { display: grid; gap: .25rem; margin: 0; font-size: var(--rich-fs-sm, .875rem); }
  .map-popup-fields div { display: flex; justify-content: space-between; gap: .75rem; }
  .map-popup-fields dt { color: var(--rich-text-secondary); }
  .map-popup-fields dd { margin: 0; text-align: end; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
  /* A long value takes the full width below its label instead of squeezing the label. */
  .map-popup-fields div.long { flex-direction: column; gap: .1rem; }
  .map-popup-fields div.long dd { text-align: start; white-space: pre-line; }
  .map-popup-list { display: flex; flex-direction: column; gap: .3rem; min-width: 0; }
  .map-popup-list h4 { margin: 0; color: var(--rich-text-secondary); font-size: var(--rich-fs-xs, .75rem); font-weight: var(--rich-fw-semibold, 600); text-transform: uppercase; letter-spacing: .04em; }
  .map-popup-list ul { display: flex; flex-direction: column; margin: 0 -.35rem; padding: 0; list-style: none; }
  .map-popup-list :global(.map-popup-row) {
    display: flex; align-items: center; justify-content: flex-start; gap: .6rem; width: 100%; min-height: 2.75rem; padding: .3rem .35rem;
    border-radius: var(--rich-radius-sm, .375rem); color: var(--rich-text); text-align: start;
  }
  .map-popup-list :global(button.map-popup-row:hover) { background: var(--rich-accent-soft); }
  .map-popup-list :global(.map-popup-row > :last-child:not(.map-popup-text)) { flex: none; margin-left: auto; color: var(--rich-text-secondary); }
  .map-popup-text { display: flex; min-width: 0; flex: 1; flex-direction: column; }
  .map-popup-primary { overflow: hidden; font-size: var(--rich-fs-sm, .875rem); font-weight: var(--rich-fw-medium, 500); text-overflow: ellipsis; white-space: nowrap; }
  .map-popup-secondary { overflow: hidden; color: var(--rich-text-secondary); font-size: var(--rich-fs-xs, .75rem); text-overflow: ellipsis; white-space: nowrap; }
  .map-popup-empty { margin: 0; color: var(--rich-text-secondary); font-size: var(--rich-fs-sm, .875rem); }
  .map-popup-actions { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; }
  .map-popup-external {
    display: inline-flex; align-items: center; gap: .4rem; min-height: 2.25rem; padding: 0 .75rem; border: 1px solid var(--rich-line);
    border-radius: var(--rich-radius-md, .5rem); color: var(--rich-text); font-size: var(--rich-fs-sm, .875rem); text-decoration: none;
  }
  .map-popup-external:hover { border-color: var(--rich-accent); }
  .map-popup-external:focus-visible { outline: 2px solid var(--rich-accent); outline-offset: 2px; }
</style>
