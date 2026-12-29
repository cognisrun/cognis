<script context="module" lang="ts">
  // The item list loads with the first `items` table and stays, so later ones render in one pass.
  let loadedItemList: typeof import('./ItemListBlock.svelte').default | null = null;
  let itemListRequest: Promise<typeof import('./ItemListBlock.svelte').default> | null = null;
  function loadItemList() {
    itemListRequest ??= import('./ItemListBlock.svelte').then((module) => (loadedItemList = module.default));
    return itemListRequest;
  }
</script>
<script lang="ts">
  import '../rich-controls.css';
  import { fade } from 'svelte/transition';
  import type { RichBlock } from '$lib/rich-deliverable';
  import { blockTitle } from '$lib/rich-deliverable';
  import { columnFit, isLongText, tableRows, tableColumns, type ColumnFit } from '../block-helpers';
  import { freezesFirstColumn, tableScroll, type TableScrollState } from '../table-scroll';
  import Button from '../../ui/Button.svelte';
  import DataTableCell from './DataTableCell.svelte';
  import DataTableCards from './DataTableCards.svelte';
  import CardBlock from './CardBlock.svelte';
  import DayAgendaBlock from './DayAgendaBlock.svelte';
  import CalloutBlock from './CalloutBlock.svelte';
  import ConditionsStrip from './ConditionsStrip.svelte';
  import {splitConditions,taskTime} from './brief';
  let expandedGroup = false;
  import { onDestroy, onMount } from 'svelte';
  import { forgetList, pageFilterScope, registerList } from '$lib/items/page-filter';
  let now = new Date();
  onMount(() => {
    if (block.layout !== 'day_agenda') return;
    const timer = setInterval(() => now = new Date(), 30000);
    return () => clearInterval(timer);
  });
  import RichEmptyState from '../RichEmptyState.svelte';
  import RichKindIcon from '../RichKindIcon.svelte';
  import { cardPlan, tableLayout } from '../table-cards';
  import { isCompactViewport } from '$lib/stores/viewport';
  import { ChevronRight, Play } from 'lucide-svelte';
  import LoaderCircle from 'lucide-svelte/icons/loader-circle';
  import { changedCell } from '../data-motion';
  import { ACTIVE_PENDING_PHASES, getActionsContext, type PendingAction, type RowAction, type TableRowAction } from '../actions';
  import { getLiveContext } from '../live-data';
  import { getRichViewerContext } from '../viewer-context';
  import { givesItem } from '$lib/items/work-card';
  import type { ItemDeclaration } from '$lib/items/types';
  import { aggregateNumbers, FOOTER_LABELS, formatFooterAggregate, resolveNumberFormat, type FooterAggregate } from '$lib/rich-value-format';
  import { LIGHTBOX_LOAD_ERROR, lightboxOwner, type LightboxImage } from '../lightbox';
  const openLightbox = lightboxOwner();
  export let block: RichBlock;
  const actionsContext = getActionsContext();
  const actionState = actionsContext?.state;
  const liveContext = getLiveContext();
  const viewer = getRichViewerContext();
  let page = 0, sortKey = '', direction = 1;
  let previewError = '';
  let width = 1024;
  let overflowLeft = false, overflowRight = false;
  // Widths of the first column and the pinned actions column, to keep scroll hints beside them.
  let firstWidth = 0, pinnedWidth = 0;
  let expanded = new Set<string>();
  // Row id -> keys of shown cells whose text is clipped by an ellipsis right now.
  let truncated = new Map<string, string[]>();
  function reportTruncation(rowId: string, key: string, clipped: boolean) {
    const current = truncated.get(rowId) ?? [];
    if (current.includes(key) === clipped) return;
    const keys = clipped ? [...current, key] : current.filter(item => item !== key);
    const next = new Map(truncated);
    if (keys.length) next.set(rowId, keys); else next.delete(rowId);
    truncated = next;
  }
  // A declared max_width clips every longer value; a detected free-text column clips only its long values.
  function clips(fit: ColumnFit | undefined, value: unknown): boolean {
    return fit?.mode === 'long' && (fit.maxWidth !== null || isLongText(value));
  }
  type Probe = { rowId: string; key: string; value: unknown; layout: string };
  function probeTruncation(node: HTMLElement, params: Probe) {
    let current = params;
    let frame = 0;
    const check = () => {
      const text = node.querySelector<HTMLElement>('.cell-text.truncate');
      reportTruncation(current.rowId, current.key, !!text && text.scrollWidth > text.clientWidth + 1);
    };
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(check);
    observer?.observe(node);
    check();
    return {
      // Params are a fresh object on every render. Clearing and re-setting the same cell
      // re-renders the rows, which updates again without end; the same cell only re-measures
      // its new content after the frame, which writes nothing when its clipping is unchanged.
      update(next: Probe) {
        const moved = next.rowId !== current.rowId || next.key !== current.key;
        if (moved) reportTruncation(current.rowId, current.key, false);
        else if (next.value === current.value && next.layout === current.layout) return;
        current = next;
        cancelAnimationFrame(frame);
        frame = requestAnimationFrame(check);
      },
      destroy() { cancelAnimationFrame(frame); observer?.disconnect(); reportTruncation(current.rowId, current.key, false); },
    };
  }
  let scrollState: TableScrollState = { width: 1024, overflowLeft: false, overflowRight: false, firstWidth: 0, pinnedWidth: 0 };
  function onScroll(state: TableScrollState) {
    scrollState = state;
    ({ width, overflowLeft, overflowRight, firstWidth, pinnedWidth } = state);
  }
  // Every rendered image cell of this table, in reading order, so the viewer pages through them.
  // Cards show only their cover; the table shows the image columns it has room for.
  function tableImages(): LightboxImage[] {
    const images: LightboxImage[] = [];
    const imageColumns = layout === 'table' ? shownColumns : plan.image ? [plan.image] : [];
    for (const row of visible) {
      for (const column of imageColumns) {
        if (column.format !== 'image') continue;
        const image = column.images?.find(item => item.ref === row[column.key] && typeof item.url === 'string' && item.url);
        if (image && !images.some(item => item.src === image.url)) {
          images.push({ src: String(image.url), alt: String(image.alt || column.label), caption: String(image.alt || column.label) });
        }
      }
    }
    return images;
  }
  async function openImage(image: { url: string; alt: string }, event: MouseEvent) {
    const trigger = event.currentTarget as HTMLElement;
    previewError = '';
    const images = tableImages();
    const index = Math.max(0, images.findIndex(item => item.src === image.url));
    try {
      await openLightbox(images.length ? images : [{ src: image.url, alt: image.alt }], index, { label: image.alt, returnFocus: trigger });
    } catch {
      previewError = LIGHTBOX_LOAD_ERROR;
    }
  }
  // An item list offers its rows to the page's filter bar and shows those that pass.
  const pageFilter = pageFilterScope();
  const pageFilterActive = pageFilter.active;
  const listToken = Symbol('item-list');
  onDestroy(() => forgetList(pageFilter, listToken));
  $: allRows = tableRows(block);
  $: columns = tableColumns(block, allRows);
  $: listName = typeof block.id === 'string' ? block.id : '';
  // A list that only hands the open work's item over is no part of what the filter narrows.
  $: filterable = block.layout === 'items' && !givesItem(block.item as ItemDeclaration | undefined);
  $: if (filterable) registerList(pageFilter, listToken, { id: listName, rows: allRows,
    images: new Map(columns.flatMap(column => (column.images ?? []).flatMap(image => image.ref && image.url ? [[String(image.ref), String(image.url)] as const] : []))) });
  $: narrowed = filterable && $pageFilterActive && (!$pageFilterActive.lists || $pageFilterActive.lists.includes(listName))
    ? $pageFilterActive : null;
  $: rows = narrowed ? allRows.filter(narrowed.passes) : allRows;
  // `size_column` names the row field that sizes a news card; it replaces the implicit lead and headline rules.
  $: sizeKey = typeof block.size_column === 'string' ? block.size_column : '';
  $: newsImages = columns.find(column => column.format === 'image');
  const newsSize = (value: unknown) => {
    const size = String(value ?? '').trim().toLowerCase();
    return size === 'hero' || size === 'large' || size === 'compact' ? size : '';
  };
  $: prioritized = columns.some(column => column.priority !== undefined);
  $: shownColumns = columns.filter(column => prioritized
    ? (column.priority ?? 3) <= (width < 640 ? 1 : 2)
    : true);
  $: hiddenColumns = columns.filter(column => !shownColumns.includes(column));
  $: fits = new Map(shownColumns.map(column => [column.key, columnFit(column, rows)]));
  $: stickyHeader = block.sticky_header !== false;
  $: frozen = freezesFirstColumn(block.freeze_first_column, scrollState);
  // An expanded row shows the whole record, the same on every viewport: the declared
  // detail columns in their order, or every column except images.
  $: detailKeys = Array.isArray(block.detail_columns) ? block.detail_columns.filter((key): key is string => typeof key === 'string') : null;
  $: details = detailKeys
    ? detailKeys.flatMap(key => columns.filter(column => column.key === key))
    : columns.filter(column => column.format !== 'image');
  $: canExpand = details.length > 0 && (hiddenColumns.length > 0 || truncated.size > 0 || detailKeys !== null);
  $: formats = block.formats as Record<string, Intl.NumberFormatOptions> | undefined;
  $: numberFormat = resolveNumberFormat(viewer?.numberFormat(), block.number_format);
  // Footers aggregate every filtered row across pages, numeric cells only.
  $: hasFooter = shownColumns.some(column => column.footer);
  $: footerCells = hasFooter
    ? shownColumns.map(column => column.footer ? footerText(rows.map(row => row[column.key]), column.footer, column) : '')
    : [];
  // A column formatted only through the legacy `formats` options formats its footer the same way.
  function footerText(values: unknown[], aggregate: FooterAggregate, column: typeof shownColumns[number]): string {
    const legacy = formats?.[column.key];
    if (!legacy || aggregate === 'count' || column.unit !== undefined || column.decimals !== undefined) {
      return formatFooterAggregate(values, aggregate, column, numberFormat);
    }
    const total = aggregateNumbers(values, aggregate);
    return total === null ? '' : `${FOOTER_LABELS[aggregate]}: ${new Intl.NumberFormat(numberFormat.locale, legacy).format(total)}`;
  }
  $: rowAction = block.row_action as RowAction | undefined;
  // A submitted row action shows its values at once, as pending, until the saved data arrives.
  $: pendingByRow = new Map(rowAction ? ($actionState?.pending ?? [])
    .filter(item => item.action === rowAction!.run && Object.hasOwn(item.fixed, rowAction!.input))
    .map(item => [String(item.fixed[rowAction!.input]), item] as const) : []);
  function overlay(row: Record<string, unknown>, item: PendingAction | undefined) {
    if (!item || !ACTIVE_PENDING_PHASES.includes(item.phase)) return row;
    return { ...row, ...Object.fromEntries(Object.entries(item.inputs).filter(([key]) => columns.some(column => column.key === key))) };
  }
  $: rowActions = (block.row_actions ?? []) as TableRowAction[];
  $: actionColumn = Boolean((rowAction || rowActions.length) && $actionState?.interactive);
  // Cards and list rows replace the table; a table with an image column becomes cards on a phone.
  $: layout = tableLayout(block, columns, $isCompactViewport);
  $: plan = cardPlan(block, block.layout === 'list'
    ? columns.filter(column => column.key !== 'section_heading') : columns);
  $: cardItems = visible.map((row, index) => {
    const id = String(row[String(block.row_key)] ?? page * pageSize + index);
    return { id, row: overlay(row, pendingByRow.get(id)), pending: pendingByRow.get(id) };
  });
  // Cards have no header to sort by: the columns they show become sort buttons above them.
  $: sortable = [plan.title, plan.subtitle, plan.status, plan.trailing, ...plan.chips]
    .filter((column, index, all): column is NonNullable<typeof column> => !!column && all.indexOf(column) === index);
  $: cardFooters = columns.flatMap(column => column.footer
    ? [{ label: column.label, text: footerText(rows.map(row => row[column.key]), column.footer, column) }] : [])
    .filter(item => item.text);
  $: sorted = [...rows].sort((a, b) => {
    if (!sortKey) return 0;
    const left = a[sortKey], right = b[sortKey];
    return direction * (typeof left === 'number' && typeof right === 'number'
      ? left - right : String(left ?? '').localeCompare(String(right ?? '')));
  });
  $: pageSize = Math.min(200, Math.max(10, Number(block.page_size) || 50));
  $: page = Math.min(page, Math.max(0, Math.ceil(rows.length / pageSize) - 1));
  $: csBrief = numberFormat.locale?.startsWith('cs') ?? false;
  $: fold = block.layout === 'list' ? Number(sorted[0]?.fold_after) : 0;
  $: visible = fold ? (expandedGroup ? sorted : sorted.slice(0,fold)) : sorted.slice(page * pageSize, (page + 1) * pageSize);
  // An item list shows its heading and items together, not the heading first and the items a moment later.
  let ItemList = loadedItemList;
  $: if (block.layout === 'items' && !ItemList) void loadItemList().then((component) => { ItemList = component; });
  // A grouped item list whose title is also one of its groups shows that name once, as the group header.
  $: groupColumn = block.layout === 'items' ? (block.item as { group?: { column?: string } } | undefined)?.group?.column : undefined;
  $: heading = groupColumn && rows.some((row) => String(row[groupColumn] ?? '') === blockTitle(block)) ? '' : blockTitle(block);
  // A list the filter emptied steps aside, except a board, whose columns still take a drop.
  $: isBoard = (block.item as { group?: { layout?: string } } | undefined)?.group?.layout === 'columns';
  // The list knows better once mounted: it counts moved and changed rows not saved yet.
  let matches: number | null = null;
  let cardOpen = false;
  // Without a filter a row moved in shows the list; one moved out leaves it mounted until the reload.
  $: rowCount = matches === null ? rows.length : narrowed ? matches : Math.max(rows.length, matches);
  $: shown = rowCount > 0 || (block.hide_when_empty !== true && (!narrowed || !allRows.length || isBoard));
  // An empty item list that receives moved rows, or opens the card of live work, stays mounted, hidden.
  $: receiving = block.layout === 'items' && (!!(block.item as ItemDeclaration)?.receive
    || (!!(block.item as ItemDeclaration)?.run && !!(block.item as ItemDeclaration).detail?.param));
</script>
{#if (shown || receiving || narrowed) && (block.layout !== 'items' || ItemList)}
<section class="rich-data-table" data-rich-block-type="data_table" hidden={!shown && !cardOpen}>
  {#if heading && shown}
    {#if block.icon || block.count === true}
      <div class="table-heading">
        {#if block.icon}<RichKindIcon icon={block.icon} hue={block.color} size="md" />{/if}
        <h4>{block.layout === 'list' && typeof rows[0]?.section_heading === 'string' ? rows[0].section_heading : blockTitle(block)}</h4>
        {#if block.count === true}<span class="table-count">{rowCount}</span>{/if}
      </div>
    {:else}<h4>{blockTitle(block)}</h4>{/if}
  {/if}
  {#if block.layout === 'items'}
    <svelte:component this={ItemList} {block} rows={allRows} {columns} passes={narrowed?.passes ?? null} onmatches={(count: number, open: boolean) => { matches = count; cardOpen = open; }} label={blockTitle(block) || 'Items'} />
  {:else if rows.length === 0}
    <RichEmptyState empty={block.empty} />
  {:else if block.layout === 'decision' && visible[0]?.target_page && visible[0]?.section_heading}
    <div class="task-preview">
      {#each [...new Set(visible.map(row=>String(row.section_heading)))] as heading}
        {@const group=visible.filter(row=>row.section_heading===heading)}
        <section>
          <div class="table-heading"><h4>{heading}</h4><span class="table-count">{group[0].total}</span></div>
          {#each group as item}
            <Button class="preview-line" variant="ghost" size="inline" onclick={()=>viewer?.openPage?.(String(item.target_page))}>
              <RichKindIcon icon={item.glyph} hue={item.hue} />
              <span><small>{item.who ? `${item.who} · ` : ''}{taskTime(item,csBrief)}</small>{item.item}</span>
            </Button>
          {/each}
        </section>
      {/each}
    </div>
  {:else if block.layout === 'list' && visible[0]?.body_md !== undefined}
    {#await import('./FeedSections.svelte') then feed}<feed.default rows={visible} />{/await}
  {:else if block.layout === 'list' && (fold || visible[0]?.bucket)}
    {#each cardItems as entry,i}
      {@const item=entry.row}
      {#if item.bucket && item.bucket!==visible[i-1]?.bucket}
        <small class="bucket">{item.bucket} · {rows.filter(row=>row.bucket===item.bucket).length}</small>
      {/if}
      <div class="task-line">
        <RichKindIcon icon={item.glyph} hue={item.hue} />
        <span>{#if item.who}<strong>{item.who}</strong> · {/if}{item.item}</span>
        <time>{taskTime(item,csBrief)}</time>
        {#if actionColumn}
          {#await import('../RowActionsCell.svelte') then cell}<cell.default row={item} rowKey={String(block.row_key)} {rowActions} iconOnly />{/await}
        {/if}
      </div>
    {/each}
    {#if fold && rows.length>fold}
      <Button variant="link" size="sm" aria-expanded={expandedGroup} onclick={()=>expandedGroup=!expandedGroup}>
        {expandedGroup ? (csBrief?'Sbalit':'Show less') : (csBrief?`Zobrazit všech ${rows.length}`:`Show all ${rows.length}`)}
      </Button>
    {/if}
  {:else if block.layout === 'decision' && visible[0]?.target_page}
    <div class="count-links">
      {#each visible as item}
        <Button size="inline" variant="ghost" class="count-link" onclick={() => viewer?.openPage?.(String(item.target_page))}>
          <strong>{item.amount}</strong>{item.label}
        </Button>
      {/each}
    </div>
  {:else if block.layout === 'decision' && visible[0]?.notice}
    <div class="edition-message">
      <RichKindIcon icon="calendar" hue="amber" size="md" />
      <div>
        {#if visible[0].heading}<small>{visible[0].heading}</small>{/if}
        <h3>{visible[0].notice}</h3>
      </div>
    </div>
  {:else if block.layout === 'decision' && visible[0]?.agenda}
    {@const edition = visible[0]}
    <details class="previous-edition">
      <summary>{edition.heading} · {edition.stamp}</summary>
      <p class:text-secondary={!edition.outcome}>{#if edition.outcome}<strong>{edition.outcome} · </strong>{/if}{splitConditions(edition.decision,null).decision}</p>
      {#if edition.start}
        <DayAgendaBlock block={{type:'day_agenda', title:edition.agenda, timezone:edition.zone, now:now.toISOString(), items:visible}} />
      {/if}
    </details>
  {:else if block.layout === 'decision' && visible[0]?.reflection && !visible[0]?.heading}
    <aside class="reflection">
      <p>{visible[0].reflection}</p>
      {#if visible[0].write_label && $actionState?.interactive && $actionState.definitions.note}
        {#await import('../ActionControl.svelte') then control}
          <svelte:component this={control.default} name="note" launcher triggerLabel={String(visible[0].write_label)} />
        {/await}
      {/if}
    </aside>
  {:else if block.layout === 'decision'}
    {#each visible as row}
      {@const brief=splitConditions(row.decision,row.facts)}
      <header class="edition-stamp">
        <h2>{row.heading}</h2><small>{row.stamp}</small>
      </header>
      {#if row.recap}
        <div class="edition-recap">
          {#each String(row.recap).split('\n') as line, index}
            {@const split = index ? line.indexOf(':') : -1}
            <p>{#if split > 0}<strong>{line.slice(0, split)}</strong> {line.slice(split + 1)}{:else}{line}{/if}</p>
          {/each}
        </div>
        {#if row.reflection}
          <aside class="reflection">
            <p>{row.reflection}</p>
            {#if row.write_label && $actionState?.interactive && $actionState.definitions.note}
              {#await import('../ActionControl.svelte') then control}
                <svelte:component this={control.default} name="note" launcher triggerLabel={String(row.write_label)} />
              {/await}
            {/if}
          </aside>
        {/if}
      {:else if row.decision && row.focus}
        <div class="brief-focus">
          <small>{row.focus}{#if row.deadline}&nbsp;·&nbsp;{row.deadline}{/if}</small>
          <h3>{brief.decision}</h3>
        </div>
      {:else if row.decision}
        <CalloutBlock block={{type:'callout', variant:'focus', deadline:row.deadline, title:row.decision, tone:'info'}} />
      {/if}
      {#if brief.facts}<ConditionsStrip facts={String(brief.facts)} locale={numberFormat.locale} />{/if}
    {/each}
  {:else if block.layout === 'day_agenda' && visible[0]?.preview}
    <div class="upcoming">
      <strong>{visible[0].preview}</strong>
      {#each visible as item}
        {@const clock=new Date(String(item.start)).toLocaleTimeString('en-GB', {timeZone:viewer?.timezone(),hour:'2-digit',minute:'2-digit'})}
        <div class:all-day={clock==='00:00'}><time>{clock==='00:00'?(csBrief?'Celý den':'All day'):clock}</time>{item.title}</div>
      {/each}
    </div>
  {:else if block.layout === 'day_agenda'}
    <DayAgendaBlock block={{type:'day_agenda', title:visible[0]?.heading, timezone:visible[0]?.zone, now:now.toISOString(), items:visible}} />
  {:else if block.layout === 'news'}
    <div class:headlines={!sizeKey && !!visible[0]?.preview} class:sized={!!sizeKey} class="news-rows">
      {#each visible as row,index}
        {@const size = sizeKey ? newsSize(row[sizeKey]) : ''}
        {@const ref = sizeKey && newsImages ? row[newsImages.key] : row.image_ref}
        {@const image = newsImages?.images?.find(i => i.ref === ref && i.url)}
        <CardBlock block={{
          type: 'card', variant: 'news', title: row.title, content: row.preview || size === 'compact' ? '' : row.consequence,
          href: row.url, outlet: row.outlet, topic: row.topic,
          published_at: row.published_at, edition_at: row.edition_at,
          lead: !sizeKey && !row.preview && index===0, compact: sizeKey ? size === 'compact' : !!row.preview,
          size, initial: size === 'compact' ? [...String(row.outlet ?? '').trim()][0]?.toUpperCase() : '',
          media: image ? { url: image.url, alt: row.alt || image.alt } : undefined,
        }} />
      {/each}
    </div>
  {:else if layout !== 'table'}
    {#if rows.length > 1 && sortable.length > (block.layout === 'list' ? 1 : 0) && !plan.expandable}
      <div class="card-sort" role="group" aria-label="Sort by">
        <span>Sort by</span>
        {#each sortable as column (column.key)}
          <Button variant="link" size="inline" aria-pressed={sortKey === column.key} class="table-sort" onclick={() => {
            direction = sortKey === column.key ? -direction : 1; sortKey = column.key;
          }}>{column.label}{sortKey === column.key ? direction > 0 ? ' ↑' : ' ↓' : ''}</Button>
        {/each}
      </div>
    {/if}
    <DataTableCards {layout} items={cardItems} {plan} {details} footers={cardFooters} rowKey={String(block.row_key)}
      {rowAction} {rowActions} showActions={actionColumn} {formats} {numberFormat} {openImage}
      refresh={liveContext?.refresh} discard={id => actionsContext?.runtime?.discard(id)} />
  {:else}
  <div class="scroll-frame" class:overflow-left={overflowLeft} class:overflow-right={overflowRight}
    style:--leading-limit={`${(width - pinnedWidth) / 2}px`}
    style:--rich-frozen-width={frozen ? `${firstWidth}px` : null} style:--rich-pinned-width={actionColumn ? `${pinnedWidth}px` : null}>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex (Keyboard users must be able to scroll the table.) -->
  <div class="scroll" use:tableScroll={onScroll} tabindex="0" role="region" aria-label={`${blockTitle(block) || 'Data table'} columns`}>
    <table class:prioritized class:static-header={!stickyHeader}>
      <colgroup>
        {#each shownColumns as column (column.key)}<col class:image-column={column.format === 'image'} class:compact-column={fits.get(column.key)?.mode !== 'long'} />{/each}
        {#if actionColumn}<col class="action-column" />{/if}
      </colgroup>
      <thead><tr>
      {#each shownColumns as column, columnIndex (column.key)}
        <th class:leading-header={columnIndex === 0 && canExpand} class:frozen={columnIndex === 0 && frozen} aria-sort={sortKey === column.key ? direction > 0 ? 'ascending' : 'descending' : 'none'}>
          <Button class="table-sort" variant="link" size="inline" onclick={() => {
            direction = sortKey === column.key ? -direction : 1; sortKey = column.key;
          }}>{column.label}</Button>
        </th>
      {/each}{#if actionColumn}<th class="row-action-cell"><span class="sr-only">Actions</span><Play size={16} aria-hidden="true" /></th>{/if}</tr></thead>
      <tbody>{#each visible as row, index (String(row[String(block.row_key)] ?? page * pageSize + index))}
        {@const rowId = String(row[String(block.row_key)] ?? page * pageSize + index)}
        {@const pending = pendingByRow.get(rowId)}
        {@const shown = overlay(row, pending)}
        <tr class:striped={index % 2 === 1} class:row-pending={pending && ACTIVE_PENDING_PHASES.includes(pending.phase)} aria-busy={pending && ACTIVE_PENDING_PHASES.includes(pending.phase) ? 'true' : undefined} in:fade={{ duration: typeof matchMedia !== 'undefined' && matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 200 }}>
          {#each shownColumns as column, columnIndex (column.key)}
            {@const fit = fits.get(column.key)}
            <td class:long-cell={fit?.mode === 'long'} class:wrap-cell={fit?.mode === 'wrap'} class:frozen={columnIndex === 0 && frozen}
              style:--cell-max={fit?.maxWidth ? `${fit.maxWidth}ch` : null} use:changedCell={shown[column.key]}
              use:probeTruncation={{ rowId, key: column.key, value: shown[column.key], layout: `${fit?.mode}:${fit?.maxWidth}` }}>
            <div class:leading-cell={columnIndex === 0 && canExpand}>
              {#if columnIndex === 0 && canExpand}
              <span class="detail-toggle">
              <Button variant="ghost" size="icon" aria-label={`Details · ${rowId}`} aria-expanded={expanded.has(rowId)}
                onclick={() => { const next = new Set(expanded); if (!next.delete(rowId)) next.add(rowId); expanded = next; }}>
                <ChevronRight size={16} />
              </Button>
              </span>
              {/if}
              <DataTableCell {column} value={shown[column.key]} {formats} {numberFormat} {openImage} truncate={clips(fit, shown[column.key])}
                linkValue={column.link ? shown[column.link.value] : undefined} />
            </div>
            {#if columnIndex === 0 && pending && pending.phase !== 'failed'}
              <span class="row-state" role="status">
                {#if pending.phase === 'saved'}{pending.done}{:else}<LoaderCircle class="animate-spin motion-reduce:animate-none" size={12} aria-hidden="true" />{pending.verb}{/if}
              </span>
            {/if}
            </td>
          {/each}
          {#if actionColumn}
            <td class="row-action-cell">{#await import('../RowActionsCell.svelte') then cell}<cell.default row={shown} rowKey={String(block.row_key)} {rowAction} {rowActions} iconOnly />{/await}</td>
          {/if}
        </tr>
        {#if pending?.phase === 'failed'}
          <tr class="detail-row"><td colspan={shownColumns.length + (actionColumn ? 1 : 0)}>
            <span class="row-state failed" role="alert">
              <span>Not saved · {pending.error}</span>
              {#if liveContext?.refresh}<Button variant="link" size="inline" onclick={() => liveContext?.refresh?.()}>Refresh</Button>{/if}
              <Button variant="link" size="inline" onclick={() => actionsContext?.runtime?.discard(pending.id)}>Dismiss</Button>
            </span>
          </td></tr>
        {/if}
        {#if expanded.has(rowId) && canExpand}
          <tr class="detail-row"><td colspan={shownColumns.length + (actionColumn ? 1 : 0)}>
            <dl aria-label={`Details · ${rowId}`} style:max-width={`${Math.max(0, width - 24)}px`}>
              {#each details as column (column.key)}
                <div><dt>{column.label}</dt><dd><DataTableCell {column} value={shown[column.key]} {formats} {numberFormat} {openImage}
                  linkValue={column.link ? shown[column.link.value] : undefined} /></dd></div>
              {/each}
            </dl>
          </td></tr>
        {/if}
      {/each}</tbody>
      {#if hasFooter}
        <tfoot><tr>
          {#each shownColumns as column, columnIndex (column.key)}
            <td data-footer={column.footer} class:frozen={columnIndex === 0 && frozen}>{footerCells[columnIndex] || (columnIndex === 0 ? 'Total' : '')}</td>
          {/each}{#if actionColumn}<td class="row-action-cell"></td>{/if}
        </tr></tfoot>
      {/if}
    </table>
  </div>
  </div>
  {/if}
  {#if !fold && rows.length > pageSize}
  <nav aria-label="Table pages">
    <Button variant="secondary" size="sm" disabled={page === 0} onclick={() => page -= 1}>Previous</Button>
    <span>{page + 1} / {Math.max(1, Math.ceil(rows.length / pageSize))} · {rows.length} rows</span>
    <Button variant="secondary" size="sm" disabled={(page + 1) * pageSize >= rows.length} onclick={() => page += 1}>Next</Button>
  </nav>
  {/if}
</section>
{:else}
  <span hidden class="empty-table-marker"></span>
{/if}
{#if previewError}<p role="status">{previewError}</p>{/if}
<style>
  :global(.rich-block-list > .rich-block-anchor):has(> .empty-table-marker),
  :global(.rich-block-list > .rich-block-anchor):has(> .rich-data-table[hidden]) { display: none; }
  .edition-recap { border-inline-start: .25rem solid var(--rich-accent); padding-inline: 1rem; overflow-wrap: anywhere; }
  .edition-recap p { margin: .55rem 0; line-height: 1.5; }
  .edition-recap strong { margin-inline-end: .4rem; }
  .reflection { margin-top:1rem; padding:1rem; display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:.75rem; background:color-mix(in srgb,var(--rich-accent) 9%, transparent); border-radius:1rem; }
  .previous-edition summary { cursor:pointer; padding-block:.75rem; font-weight:600; }
  .previous-edition p { margin-bottom:1rem; overflow-wrap:anywhere; }
  .edition-message, .brief-focus {
    background:color-mix(in srgb,var(--rich-accent) 9%,var(--rich-surface-solid));
    border-radius:1rem; padding:1rem 1.25rem; overflow-wrap:anywhere;
  }
  .edition-message { display:flex; align-items:center; gap:1rem; padding-block:2rem }
  .brief-focus { border-inline-start:.3rem solid var(--rich-accent); }
  .brief-focus small,.edition-message small { font-size:var(--rich-fs-label);color:var(--rich-text-secondary);font-weight:550 }
  .brief-focus h3,.edition-message h3 { color:var(--rich-text);margin:.35rem 0 0;font-size:clamp(1.38rem,2vw,1.8rem);line-height:1.22;text-wrap:pretty;font-weight:600 }
  .count-links,.upcoming,.upcoming div { display:flex;align-items:center;gap:.6rem;flex-wrap:wrap }
  .upcoming { gap:.4rem 1.6rem }
  .upcoming div { flex-wrap:nowrap }
  @media(max-width:700px) {
    .upcoming {display:grid;grid-template-columns:auto 1fr;align-items:start}
    .upcoming strong {grid-row:span 2}
    .upcoming div {grid-column:2}
  }
  .upcoming time { color:var(--rich-accent);font-variant-numeric:tabular-nums;font-weight:650 }
  .count-links :global(.count-link) {
    display:flex; align-items:center; gap:.4rem; border-radius:2rem; min-height:44px;
    background:color-mix(in srgb,var(--rich-accent) 9%,transparent);border:1px solid color-mix(in srgb,var(--rich-accent) 35%,transparent);padding:.35rem .85rem;
    font-size:var(--rich-fs-label);cursor:pointer;
  }
  .count-links :global(.count-link:hover) { border-color:var(--rich-accent) }
  .count-links strong { font-size:1.1rem }
  .news-rows.headlines { display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,18rem),1fr));gap:.5rem }
  .edition-stamp { display:flex; flex-wrap:wrap; align-items:baseline; gap:.3rem 1rem; margin-bottom:1rem; }
  .edition-stamp h2 { font-size:clamp(1.25rem,2.4vw,1.9rem); letter-spacing:-.03em; text-wrap:balance; margin:0; }
  .edition-stamp small { color:var(--rich-text-secondary); font-variant-numeric:tabular-nums;font-size:var(--rich-fs-label) }
  .news-rows { display: grid; gap: 1rem; grid-template-columns: repeat(auto-fit, minmax(min(100%, 22rem), 1fr)); }
  .news-rows:not(.headlines):not(.sized) :global(article:first-child) { grid-column: 1 / -1; }
  .sized :global(article.hero), .sized :global(article.row) { grid-column: 1 / -1; }
  .sized :global(article.row) { display:flex; align-items:center; gap:.8rem; border-radius:0; }
  .sized :global(article.row .rich-media) { flex:0 0 3.5rem; width:3.5rem; border-radius:.65rem; overflow:hidden; }
  .sized :global(article.row .rich-media img) { height:3.5rem; aspect-ratio:1; max-height:none; object-fit:cover; }
  .sized :global(article.row > div) { flex:1; min-width:0; }
  .task-preview {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,21rem),1fr));gap:1.6rem}
  .task-preview :global(.preview-line),.task-line {display:flex;align-items:center;text-align:left;justify-content:start;gap:.7rem;width:100%;height:auto;white-space:normal;line-height:1.35;padding:.55rem .1rem;border-bottom:1px solid color-mix(in srgb,var(--rich-text) 12%,transparent);font-size:1rem}
  .task-preview span,.task-line span {min-width:0;overflow-wrap:anywhere}
  .task-preview small,.bucket,.task-line time {display:block;font-size:var(--rich-fs-label);color:var(--rich-text-secondary);font-weight:550}
  .task-line time {margin-left:auto;white-space:nowrap}
  .bucket {margin-top:1rem;color:var(--rich-accent)}
  .all-day {padding:.35rem .7rem;border-radius:.65rem;background:var(--rich-surface-solid)}
  @media(max-width:600px){
    .task-line {display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:.15rem .6rem}
    .task-line time {grid-area:2/2;margin:0}
    .task-line > :global(:first-child) {grid-row:1/3}
    .task-line > :global(:nth-child(4)) {grid-area:1/3/3}
  }
  .news-rows:not(.headlines):not(.sized) :global(article.story:not(.lead) h3),
  .news-rows:not(.headlines):not(.sized) :global(article.story:not(.lead) h3 a) {font-size:1.35rem}
  .news-rows.headlines :global(article.row) {
    display:flex;align-items:center;gap:.8rem;grid-column:auto;border-radius:0;
  }
  .headlines :global(.story.row .masthead) { aspect-ratio:1.2;font-size:2rem }
  .headlines :global(.story.row .masthead),
  .headlines :global(.story.row .rich-media) { flex:0 0 5rem; border-radius:.65rem;overflow:hidden }
  .headlines :global(.story.row .rich-media img) { aspect-ratio:1.2;object-fit:cover }
  .headlines :global(.story.row > div) { display:block }
  .headlines :global(.story.row h3 a) { min-height:0 }
  @media(min-width:950px) {
    .news-rows.headlines {gap:1.5rem}
    .news-rows.headlines :global(article.row) {display:block}
    .headlines :global(.story.row .masthead) { aspect-ratio:3.2;font-size:4rem }
    .headlines :global(.story.row .masthead),
    .headlines :global(.story.row .rich-media) {margin:0 0 .65rem}
    .headlines :global(.story.row .rich-media img) {aspect-ratio:3.2}
    .headlines :global(.story.row h3) {font-size:1.35rem;margin-top:.25rem}
  }
  .rich-data-table { min-width: 0; max-width: 100%; }
  /* A kind's heading is the strongest line of its group: the icon, a larger and heavier title, the count in a pill. */
  .table-heading { display: flex; align-items: center; gap: .75rem; margin: .5rem 0 .625rem; }
  .table-heading h4 { margin: 0; font-size: var(--rich-fs-xl); font-weight: 700; line-height: 1.2; letter-spacing: var(--rich-ls-snug); }
  .table-count { display: inline-flex; align-items: center; min-width: 1.75rem; justify-content: center; padding: .125rem .625rem; border-radius: var(--rich-radius-pill);
    background: color-mix(in srgb, var(--rich-text) 9%, transparent); color: var(--rich-text-secondary); font-size: var(--rich-fs-sm); font-variant-numeric: tabular-nums; font-weight: var(--rich-fw-semibold); }
  .scroll-frame { position: relative; }
  .scroll-frame::before, .scroll-frame::after { content: ''; position: absolute; top: 0; bottom: 0; width: 1rem; pointer-events: none; z-index: 2; opacity: 0; }
  /* The scroll hint fades the content into the table's own surface. Fading from the muted text colour drew a bright
     vertical bar across the header and every row, beside the pinned actions column. */
  .scroll-frame::before { left: var(--rich-frozen-width, 0px); background: linear-gradient(to right, var(--rich-surface-solid), transparent); }
  .scroll-frame::after { right: var(--rich-pinned-width, 0px); background: linear-gradient(to left, var(--rich-surface-solid), transparent); }
  .overflow-left::before, .overflow-right::after { opacity: .6; }
  .scroll { overflow: auto; min-width: 0; max-width: 100%; max-height: 36rem; }
  table { width: 100%; min-width: 36rem; table-layout: auto; border-collapse: collapse; font-variant-numeric: tabular-nums; }
  table.prioritized { min-width: 0; }
  col.compact-column { width: 1%; }
  col.action-column { width: 1%; min-width: 3.5rem; }
  th { position: sticky; top: 0; z-index: 1; background: var(--rich-surface-solid); text-align: start; }
  .static-header th { top: auto; }
  /* Short values and headers keep one line at full width; the table scrolls instead. */
  th, td { padding: .65rem; border-bottom: 1px solid var(--rich-border); white-space: nowrap; vertical-align: middle; }
  .leading-cell { display: flex; align-items: center; gap: .25rem; min-width: max-content; }
  .leading-cell :global(.table-image) { flex-shrink: 0; }
  .detail-toggle { flex: 0 0 auto; }
  .leading-header :global(.table-sort) { margin-inline-start: 1.75rem; }
  /* Free text may narrow to a readable minimum (clipped, whole in the row details) or wrap. */
  .long-cell, .wrap-cell { --cell-min: min(16ch, var(--cell-max, 16ch)); }
  :is(.long-cell, .wrap-cell) > div:not(.leading-cell) { min-width: var(--cell-min); max-width: var(--cell-max, none); }
  /* Beside the detail toggle a clipped value takes the space left, never the whole cell again. */
  .long-cell .leading-cell :global(:is(.cell-text, .cell-link).truncate) { flex: 1; min-width: var(--cell-min); max-width: var(--cell-max, none); }
  @media (max-width: 639.98px), (pointer: coarse) {
    /* If the touch toggle alone would prevent pinning, let it take its own
       line. Keep short values intact and let genuinely wide columns scroll. */
    td:not(.long-cell, .wrap-cell) > .leading-cell {
      flex-wrap: wrap;
      min-width: min-content;
      max-width: calc(var(--leading-limit) - 1rem);
    }
    /* A finger needs 44px: a clipped link's column is never narrower (an unset maximum stays none). */
    .long-cell > div:not(.leading-cell):has(> :global(.cell-link)),
    .long-cell .leading-cell :global(.cell-link.truncate) {
      min-width: max(var(--cell-min), 44px); max-width: max(var(--cell-max), 44px);
    }
  }
  /* Wrapped text is as wide as its longest line, up to the column's maximum. */
  .wrap-cell { white-space: normal; }
  .wrap-cell > div:not(.leading-cell), .wrap-cell .leading-cell :global(.cell-text) {
    width: max-content; min-width: 0; max-width: min(var(--cell-max), 75vw);
  }
  .frozen { position: sticky; left: 0; z-index: 1; background: var(--rich-table-row-bg, var(--rich-surface-solid)); }
  th.frozen { z-index: 3; background: var(--rich-surface-solid); }
  tfoot td.frozen { z-index: 2; }
  .overflow-left .frozen { box-shadow: inset -1px 0 var(--rich-border); }
  .overflow-right :global(.row-action-cell) { box-shadow: inset 1px 0 var(--rich-border); }
  tbody tr:not(.detail-row) { height: 57px; }
  tfoot td { position: sticky; bottom: 0; z-index: 1; background: var(--rich-surface-solid); border-top: 2px solid var(--rich-border); border-bottom: 0; font-weight: 700; }
  .detail-row td { white-space: normal; }
  .card-sort { display: flex; flex-wrap: wrap; align-items: center; gap: .25rem .875rem; margin-bottom: .75rem; font-size: .8rem; color: var(--rich-muted); }
  .card-sort :global([aria-pressed='true']) { font-weight: 600; }
  tr.row-pending td { background: color-mix(in srgb, var(--rich-accent) 8%, transparent); }
  tr.row-pending td.frozen { background: color-mix(in srgb, var(--rich-accent) 8%, var(--rich-table-row-bg, var(--rich-surface-solid))); }
  .row-state { display: flex; align-items: center; gap: .25rem; font-size: .75rem; color: var(--rich-muted); }
  .row-state.failed { position: sticky; left: 0; flex-wrap: wrap; align-items: baseline; gap: .25rem .75rem; max-width: 100%; white-space: normal; color: var(--rich-tone-danger-fg); }
  dl { position: sticky; left: 0; margin: 0; display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr)); gap: 1rem; }
  dl div, dd { min-width: 0; }
  dt { color: var(--rich-muted); font-size: .75rem; }
  dd { margin: .25rem 0 0; overflow-wrap: anywhere; }
  .sr-only { position: absolute; width: 1px; height: 1px; padding: 0; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; }
  @media (pointer: coarse) {
    .leading-header :global(.table-sort) { margin-inline-start: 2.5rem; }
  }
  @media (max-width: 639px) {
    th, td { padding: .5rem; }
    tbody tr:not(.detail-row) { height: 69px; }
  }
  nav { display: flex; align-items: center; flex-wrap: wrap; justify-content: space-between; gap: .75rem; padding-top: .75rem; font-size: .8rem; }
</style>
