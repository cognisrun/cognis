<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { fade } from 'svelte/transition';
  import ZoomIn from 'lucide-svelte/icons/zoom-in';
  import ZoomOut from 'lucide-svelte/icons/zoom-out';
  import Maximize from 'lucide-svelte/icons/maximize';
  import House from 'lucide-svelte/icons/house';
  import Crosshair from 'lucide-svelte/icons/crosshair';
  import ChevronUp from 'lucide-svelte/icons/chevron-up';
  import ChevronDown from 'lucide-svelte/icons/chevron-down';
  import ChevronsUpDown from 'lucide-svelte/icons/chevrons-up-down';
  import ChevronsDownUp from 'lucide-svelte/icons/chevrons-down-up';
  import Search from 'lucide-svelte/icons/search';
  import Button from '$lib/components/ui/Button.svelte';
  import SegmentedControl from '$lib/components/ui/SegmentedControl.svelte';
  import { blockTitle, type RichBlock, type RichMediaUrlFor } from '$lib/rich-deliverable';
  import { dataFailureText } from '../data-failure';
  import { getLiveContext } from '../live-data';
  import { getRichViewerContext } from '../viewer-context';
  import PersonAvatar from './PersonAvatar.svelte';
  import FanChart from './FanChart.svelte';
  import EvidenceChip from './EvidenceChip.svelte';
  import { MAX_FAN_ANCESTORS, MAX_FAN_DESCENDANTS, layoutAncestorFan, layoutDescendantFan, type FanLayout } from './fan';
  import {
    COMPACT_TREE_METRICS, TREE_METRICS, buildGraph, evidenceOf, fold, genealogyCopy, layoutTree, lifeSpan, rowsOf,
    type Box, type TreeLayout, type TreeNode,
  } from './genealogy';
  import { rememberPeople } from './registry';

  let { block, mediaUrlFor }: { block: RichBlock; mediaUrlFor: RichMediaUrlFor } = $props();
  const live = getLiveContext();
  const liveState = live?.state;
  const viewer = getRichViewerContext();
  const copy = $derived(genealogyCopy(viewer?.language()));
  const focusParam = $derived(String(block.focus_param ?? ''));
  const openParam = $derived(typeof block.open_param === 'string' ? block.open_param : '');
  const status = $derived(String(block.__data_status ?? 'fresh'));
  const graph = $derived(buildGraph(rowsOf(block.people), rowsOf(block.parents), rowsOf(block.partners), copy));
  $effect(() => rememberPeople(live, graph.people.values()));

  let viewport = $state<HTMLDivElement | null>(null);
  let viewWidth = $state(0);
  let viewHeight = $state(0);
  let fillHeight = $state(0);
  const compact = $derived(viewWidth > 0 && viewWidth < 640);
  // Cards grow by one line for the evidence chip when any person carries `evidence`.
  const EVIDENCE_LINE = 18;
  const evident = $derived([...graph.people.values()].some((person) => evidenceOf(person.row.evidence)));
  const metrics = $derived.by(() => {
    const base = compact ? COMPACT_TREE_METRICS : TREE_METRICS;
    return evident ? { ...base, height: base.height + EVIDENCE_LINE } : base;
  });
  const requestedFocus = $derived(String($liveState?.params[focusParam] ?? ''));
  // While the focus param is empty (its default should be ''), the tree centres on the `home`
  // query's person: the reader's own, or the document's fallback; else the first person.
  const home = $derived.by(() => {
    const id = rowsOf(block.home)[0]?.id;
    const value = typeof id === 'string' || typeof id === 'number' ? String(id) : '';
    return graph.people.has(value) ? value : '';
  });
  const focus = $derived(graph.people.has(requestedFocus) ? requestedFocus
    : home || (graph.people.keys().next().value ?? ''));
  const selected = $derived(openParam ? String($liveState?.params[openParam] ?? '') : '');
  // The views a reader switches between: the document's `views` in its order, else all three.
  type View = 'tree' | 'fan' | 'descendants';
  const ALL_VIEWS: readonly View[] = ['tree', 'fan', 'descendants'];
  const views: View[] = $derived.by(() => {
    const listed = Array.isArray(block.views)
      ? [...new Set(block.views)].filter((value): value is View => ALL_VIEWS.includes(value as View)) : [];
    return listed.length ? listed : [...ALL_VIEWS];
  });
  let chosen = $state<View | null>(null);
  const view = $derived(chosen && views.includes(chosen) ? chosen : views[0]);
  // Lines the reader expanded in place, and whether every generation is shown. Both belong to
  // one focus: a new focus starts from the document's depth again.
  let expandUp = $state<ReadonlySet<string>>(new Set());
  let expandDown = $state<ReadonlySet<string>>(new Set());
  let expandAll = $state(false);
  let expandedFor = '';
  $effect.pre(() => {
    if (focus === expandedFor) return;
    expandedFor = focus;
    expandUp = new Set(); expandDown = new Set(); expandAll = false;
  });
  const expanded = $derived(expandAll || expandUp.size > 0 || expandDown.size > 0);
  const MAX_ANCESTORS = 8;
  const MAX_DESCENDANTS = 6;
  // A phone opens with at most three generations of ancestors, fewer when the older ones would
  // push the parents apart beyond the screen; the chevrons on the top cards continue upwards.
  const layout: TreeLayout = $derived.by(() => {
    const options = expandAll
      ? { ancestors: MAX_ANCESTORS, descendants: MAX_DESCENDANTS, expandUp, expandDown }
      : { ancestors: Number(block.ancestors ?? 3), descendants: Number(block.descendants ?? 2), expandUp, expandDown };
    if (!compact || expandAll) return layoutTree(graph, focus, options, metrics);
    let result = layoutTree(graph, focus, { ...options, ancestors: Math.min(3, options.ancestors) }, metrics);
    for (let ancestors = Math.min(3, options.ancestors) - 1; ancestors >= 1; ancestors -= 1) {
      const fits = (result.frame.right - result.frame.left + 2 * FIT_MARGIN) * PHONE_SCALE <= free.right - free.left;
      if (fits) break;
      result = layoutTree(graph, focus, { ...options, ancestors }, metrics);
    }
    return result;
  });
  // The sunbursts open with the inner rings readable; Whole tree (fit) shows every ring.
  const fan: FanLayout | null = $derived(view === 'fan'
    ? layoutAncestorFan(graph, focus, copy.unknownParent, MAX_FAN_ANCESTORS, compact ? 3 : 4)
    : view === 'descendants' ? layoutDescendantFan(graph, focus, MAX_FAN_DESCENDANTS, compact ? 2 : 3) : null);
  /** What the camera frames: the cards of the tree or the circle of a sunburst. */
  const scene = $derived(fan ?? layout);
  const W = $derived(metrics.width);
  const H = $derived(metrics.height);

  // Camera: screen = tree * k + (x, y).
  let k = $state(1);
  let x = $state(0);
  let y = $state(0);
  let animate = $state(false);
  let settleTimer: ReturnType<typeof setTimeout> | undefined;
  function moveCamera(next: { k?: number; x: number; y: number }, smooth: boolean, framing = false) {
    if (!framing) userMoved = true;
    animate = smooth && !matchMedia('(prefers-reduced-motion: reduce)').matches;
    clearTimeout(settleTimer);
    if (animate) settleTimer = setTimeout(() => animate = false, 460);
    k = next.k ?? k; x = next.x; y = next.y;
  }
  // A whole eight-generation fan is about 1,600 units across: it may shrink further than the cards.
  const clampZoom = (value: number) => Math.min(1.6, Math.max(fan ? 0.1 : 0.25, value));
  const PHONE_SCALE = 0.78;
  const FIT_MARGIN = 16;
  // On phones the view switch takes a second row of the bar above the tree.
  const TOOLBAR_HEIGHT = $derived(compact && views.length > 1 ? 112 : 64);
  const BOTTOM_INSET = 8;
  /** The part of the viewport no control covers: the search (and on phones the buttons) on top,
   * the buttons on the right on wider screens. */
  const free = $derived({ left: 8, top: TOOLBAR_HEIGHT, right: viewWidth - (compact ? 8 : 60), bottom: viewHeight - BOTTOM_INSET });
  function boxScale(box: Box, margin = FIT_MARGIN) {
    const width = box.right - box.left + 2 * margin, height = box.bottom - box.top + 2 * margin;
    return clampZoom(Math.min(1, (free.right - free.left) / width, (free.bottom - free.top) / height));
  }
  /** Centre a box in the free area; `top` puts it just below the controls instead, so the row
   * above it stays hidden behind them and the space below shows the next generation. */
  function show(box: Box, scale: number, smooth: boolean, top = false) {
    const cx = (box.left + box.right) / 2, cy = (box.top + box.bottom) / 2;
    const y = top ? free.top + FIT_MARGIN - box.top * scale : (free.top + free.bottom) / 2 - cy * scale;
    moveCamera({ k: scale, x: (free.left + free.right) / 2 - cx * scale, y }, smooth, true);
  }
  function fit(smooth = true) {
    userMoved = true;
    show(scene.bounds, boxScale(scene.bounds), smooth);
  }
  /** The whole tree when it fits readably; otherwise the focus and its parents, just below the controls. */
  function frameFocus(smooth: boolean) {
    if (!viewWidth || !viewHeight) return;
    const readable = compact ? PHONE_SCALE : 0.8;
    const whole = boxScale(scene.bounds);
    if (whole >= readable) { show(scene.bounds, whole, smooth); return; }
    if (fan) { show(fan.frame, boxScale(fan.frame), smooth); return; }
    show(layout.frame, Math.min(readable, boxScale(layout.frame)), smooth, true);
  }
  function zoomBy(factor: number, cx = viewWidth / 2, cy = viewHeight / 2, smooth = true) {
    const next = clampZoom(k * factor);
    moveCamera({ k: next, x: cx - (cx - x) * (next / k), y: cy - (cy - y) * (next / k) }, smooth);
  }

  // Follow the measured viewport until the reader moves the tree; a new focus always reframes.
  let framedFocus = '';
  let framedSize = '';
  let userMoved = false;
  $effect(() => {
    const size = `${viewWidth}x${viewHeight}|${compact}`;
    // A new focus or view reframes; only a new focus within one view moves smoothly.
    const framing = `${view}|${focus}`;
    if (!focus || !viewWidth || !viewHeight) return;
    if (framing === framedFocus && (size === framedSize || userMoved)) return;
    const smooth = framing !== framedFocus && framedFocus.startsWith(`${view}|`);
    if (framing !== framedFocus) userMoved = false;
    framedFocus = framing;
    framedSize = size;
    void tick().then(() => frameFocus(smooth));
  });

  /** Continue a person's line in place; the person's card keeps its place on screen. */
  function grow(node: TreeNode, direction: 'up' | 'down') {
    if (dragged) return;
    const before = { x: node.x * k + x, y: node.y * k + y };
    if (direction === 'up') expandUp = new Set(expandUp).add(node.id);
    else expandDown = new Set(expandDown).add(node.id);
    void tick().then(() => {
      const after = layout.nodes.find((item) => item.key === node.key) ?? layout.nodes.find((item) => item.id === node.id);
      if (after) moveCamera({ x: before.x - after.x * k, y: before.y - after.y * k }, false);
    });
  }
  /** Show every generation, or go back to the document's depth (also dropping expanded lines). */
  function toggleExpanded() {
    const open = !expanded;
    expandUp = new Set(); expandDown = new Set(); expandAll = open;
    void tick().then(() => (open ? fit() : frameFocus(true)));
  }

  function setParam(name: string, value: string) {
    if (name) live?.change(name, value);
  }
  function refocus(id: string) {
    setParam(focusParam, id);
  }
  function activate(id: string) {
    if (dragged) return;
    if (openParam) setParam(openParam, id);
    else refocus(id);
  }
  /** A refocus by keyboard redraws the fan: keep the keyboard on the new centre. */
  function activateWedge(id: string, keyboard: boolean) {
    activate(id);
    if (keyboard && !openParam) void tick().then(() => viewport?.querySelector<SVGElement>('.wedge.centre')?.focus());
  }
  /** Bring a wedge the keyboard reached into the part of the viewport no control covers. */
  function revealWedge(point: { x: number; y: number }) {
    const cx = point.x * k + x, cy = point.y * k + y;
    if (cx >= free.left && cx <= free.right && cy >= free.top && cy <= free.bottom) return;
    moveCamera({ x: x + (free.left + free.right) / 2 - cx, y: y + (free.top + free.bottom) / 2 - cy }, true);
  }

  // Pointer pan and pinch zoom; a press that moves less than a few pixels stays a click.
  const pointers = new Map<number, { x: number; y: number }>();
  let dragged = false;
  let start: { x: number; y: number; cx: number; cy: number; distance: number; k: number } | null = null;
  function centroid() {
    const list = [...pointers.values()];
    const cx = list.reduce((sum, p) => sum + p.x, 0) / list.length, cy = list.reduce((sum, p) => sum + p.y, 0) / list.length;
    const distance = list.length > 1 ? Math.hypot(list[0].x - list[1].x, list[0].y - list[1].y) : 0;
    return { cx, cy, distance };
  }
  function local(event: PointerEvent | WheelEvent) {
    const box = viewport!.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  }
  function pointerdown(event: PointerEvent) {
    if (event.button !== 0 || (event.target as HTMLElement).closest('.tree-toolbar')) {
      lastTap = null;
      return;
    }
    pointers.set(event.pointerId, local(event));
    const c = centroid();
    start = { x, y, cx: c.cx, cy: c.cy, distance: c.distance, k };
    if (pointers.size === 1) dragged = false;
  }
  function pointermove(event: PointerEvent) {
    if (!pointers.has(event.pointerId) || !start) return;
    pointers.set(event.pointerId, local(event));
    const c = centroid();
    if (!dragged && Math.hypot(c.cx - start.cx, c.cy - start.cy) < 5 && pointers.size < 2) return;
    if (!dragged) { dragged = true; viewport?.setPointerCapture(event.pointerId); }
    const scale = pointers.size > 1 && start.distance ? clampZoom(start.k * (c.distance / start.distance)) : start.k;
    // The tree point under the gesture's start centroid follows the centroid.
    const tx = (start.cx - start.x) / start.k, ty = (start.cy - start.y) / start.k;
    moveCamera({ k: scale, x: c.cx - tx * scale, y: c.cy - ty * scale }, false);
  }
  function pointerup(event: PointerEvent) {
    if (!pointers.delete(event.pointerId)) return;
    if (pointers.size) {
      const c = centroid();
      start = { x, y, cx: c.cx, cy: c.cy, distance: c.distance, k };
    } else {
      start = null;
      if (event.type === 'pointerup' && !dragged && !(event.target as Element).closest('button, a, input, [role="button"]')) doubleTap(event);
      else lastTap = null;
      // The click that ends a drag arrives after this event; forget the drag afterwards.
      setTimeout(() => dragged = false);
    }
  }
  // A second tap (or click) on the canvas background close to the first zooms in at that point;
  // at the closest zoom it fits the tree again. Cards and controls keep their own taps.
  let lastTap: { time: number; x: number; y: number } | null = null;
  function doubleTap(event: PointerEvent) {
    const point = local(event);
    if (lastTap && event.timeStamp - lastTap.time < 350 && Math.hypot(point.x - lastTap.x, point.y - lastTap.y) < 30) {
      lastTap = null;
      if (k >= clampZoom(Infinity) * 0.98) fit();
      else zoomBy(2, point.x, point.y);
    } else {
      lastTap = { time: event.timeStamp, ...point };
    }
  }
  function wheel(event: WheelEvent) {
    event.preventDefault();
    const point = local(event);
    if (event.ctrlKey || event.metaKey) zoomBy(Math.exp(-event.deltaY * 0.01), point.x, point.y, false);
    else moveCamera({ x: x - event.deltaX, y: y - event.deltaY }, false);
  }
  function keydown(event: KeyboardEvent) {
    if (event.target !== viewport) return;
    const step = 60;
    const moves: Record<string, [number, number]> = { ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] };
    if (moves[event.key]) { event.preventDefault(); moveCamera({ x: x + moves[event.key][0], y: y + moves[event.key][1] }, true); }
    else if (event.key === '+' || event.key === '=') zoomBy(1.25);
    else if (event.key === '-') zoomBy(0.8);
    else if (event.key === '0') fit();
  }

  // Search jumps to a person in the tree.
  const resultsId = `tree-search-${crypto.randomUUID()}`;
  let query = $state('');
  let searchOpen = $state(false);
  const matches = $derived.by(() => {
    const needle = fold(query.trim());
    if (!needle) return [];
    return [...graph.people.values()].filter((person) => fold(person.name).includes(needle)).slice(0, 8);
  });
  function choose(id: string) {
    query = ''; searchOpen = false;
    refocus(id);
  }

  function measure() {
    if (!viewport) return;
    viewWidth = viewport.clientWidth;
    viewHeight = viewport.clientHeight;
    if (block.fill === true) {
      const scope = viewport.closest('.rich-full, .rich-deliverable');
      const bar = scope?.querySelector<HTMLElement>('.rich-page-navigation');
      const stickyBottom = bar ? (parseFloat(getComputedStyle(bar).top) || 0) + bar.offsetHeight : 0;
      fillHeight = Math.max(420, Math.round((window.visualViewport?.height ?? window.innerHeight) - stickyBottom - 24));
    }
  }
  onMount(() => {
    measure();
    const observer = new ResizeObserver(measure);
    if (viewport) observer.observe(viewport);
    window.addEventListener('resize', measure);
    return () => { observer.disconnect(); window.removeEventListener('resize', measure); clearTimeout(settleTimer); };
  });
  // On phones a tree is at least tall enough for the focus and its parents at a readable size.
  const PHONE_MIN_HEIGHT = 440;
  const availableHeight = $derived(Math.max(
    block.fill === true ? fillHeight || 560 : Number(block.height ?? 560), compact ? PHONE_MIN_HEIGHT : 0,
  ));
  // Size at natural scale, independent of user zoom. The camera measures inside the 1px border.
  const contentHeight = $derived(scene.bounds.bottom - scene.bounds.top
    + 2 * FIT_MARGIN + TOOLBAR_HEIGHT + BOTTOM_INSET + 2);
  const height = $derived(Math.min(availableHeight, Math.max(260, contentHeight)));
  const title = $derived(blockTitle(block) || copy.treeLabel);
</script>

<section class="family-tree" data-rich-block-type="family_tree" aria-label={title}>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions (The canvas pans with arrow keys and zooms with +, - and 0.) -->
  <div class="tree-viewport" bind:this={viewport} style:height={`${height}px`} class:compact
    role="application" aria-roledescription={copy.treeLabel} aria-label={title} tabindex="0"
    onpointerdown={pointerdown} onpointermove={pointermove} onpointerup={pointerup} onpointercancel={pointerup}
    onwheel={wheel} onkeydown={keydown}>
    {#if status === 'failed' || status === 'unavailable'}
      <p class="tree-message" role="status">{dataFailureText(status, block.__data_error, viewer?.language() === 'cs')}</p>
    {:else if !graph.people.size}
      <p class="tree-message" role="status">{status === 'loading' ? copy.loading : copy.empty}</p>
    {:else}
      <div class="tree-canvas" class:animate style:transform={`translate(${x}px, ${y}px) scale(${k})`}>
        {#if fan}
          {#key fan}
            <div class="fan-layer" in:fade={{ duration: 220, delay: animate ? 200 : 0 }}>
              <FanChart layout={fan} {graph} kind={view === 'fan' ? 'ancestors' : 'descendants'} {selected}
                label={view === 'fan' ? copy.fanLabel : copy.descendantFanLabel}
                empty={view === 'fan' ? copy.noAncestors : copy.noDescendants}
                onactivate={activateWedge} onreveal={revealWedge} />
            </div>
          {/key}
        {:else}
        {#key layout}
          <svg class="tree-edges" aria-hidden="true" in:fade={{ duration: 220, delay: animate ? 260 : 0 }}>
            <!-- Family lines bridge each other over a halo; couple lines and their marks go on top. -->
            {#each layout.lines.filter(line => line.family) as line, index (index)}
              <path class="halo" d={line.d} /><path d={line.d} class:dashed={line.dashed} />
            {/each}
            {#each layout.lines.filter(line => !line.family) as line, index (index)}<path class="couple" d={line.d} />{/each}
            {#each layout.couples as mark, index (index)}
              <g class="couple-mark" transform={`translate(${mark.x} ${mark.y})`}>
                <circle cx="-2.6" r="4.2" /><circle cx="2.6" r="4.2" />
              </g>
            {/each}
          </svg>
          <div class="tree-labels" in:fade={{ duration: 220, delay: animate ? 260 : 0 }}>
            {#each layout.labels as label, index (index)}
              <span class="tree-relation" style:transform={`translate(${label.x}px, ${label.y}px) translate(-50%, -50%)`}>{copy.relations[label.relation]}</span>
            {/each}
          </div>
        {/key}
        {#each layout.nodes as node (node.key)}
          {@const person = graph.people.get(node.id)}
          {#if person}
            {@const evidence = evidenceOf(person.row.evidence)}
            <div class="tree-card" class:focus={node.kind === 'focus'} class:selected={selected === node.id}
              data-person={node.id} style:width={`${W}px`} style:height={`${H}px`}
              style:transform={`translate(${node.x - W / 2}px, ${node.y}px)`}
              in:fade={{ duration: 260, delay: animate ? 180 : 0 }} out:fade={{ duration: 120 }}>
              <Button class="tree-card-main" variant="ghost" size="inline" onclick={() => activate(node.id)}
                aria-label={[person.name, lifeSpan(person), evidence && copy.evidence[evidence]].filter(Boolean).join(', ')} aria-current={node.kind === 'focus' ? 'true' : undefined}>
                <PersonAvatar photo={person.photo} crop={person.crop} gender={person.gender} size={compact ? 52 : 54} {mediaUrlFor} />
                <span class="tree-card-text">
                  <span class="tree-card-name">{person.name}</span>
                  {#if lifeSpan(person)}<span class="tree-card-years">{lifeSpan(person)}</span>{/if}
                  {#if evidence}<EvidenceChip {evidence} {copy} />{/if}
                </span>
              </Button>
              {#if node.kind !== 'focus'}
                <Button class="tree-card-center" variant="ghost" size="inline" aria-label={`${copy.center}: ${person.name}`} title={copy.center}
                  onclick={() => { if (!dragged) refocus(node.id); }}><Crosshair size={14} aria-hidden="true" /></Button>
              {/if}
              {#if node.moreUp}
                {@const label = node.grows ? copy.expandUp : copy.moreUp}
                <Button class="tree-card-more up" variant="ghost" size="inline" aria-label={`${label}: ${person.name}`} title={label}
                  onclick={() => { if (node.grows) grow(node, 'up'); else if (!dragged) refocus(node.id); }}><ChevronUp size={14} aria-hidden="true" /></Button>
              {/if}
              {#if node.moreDown}
                {@const label = node.grows ? copy.expandDown : copy.moreDown}
                <Button class="tree-card-more down" variant="ghost" size="inline" aria-label={`${label}: ${person.name}`} title={label}
                  onclick={() => { if (node.grows) grow(node, 'down'); else if (!dragged) refocus(node.id); }}><ChevronDown size={14} aria-hidden="true" /></Button>
              {/if}
            </div>
          {/if}
        {/each}
        {/if}
      </div>
    {/if}
    <div class="tree-toolbar">
      <div class="tree-search">
        <Search size={16} aria-hidden="true" />
        <input type="search" bind:value={query} placeholder={copy.searchTree} aria-label={copy.searchTree}
          role="combobox" aria-expanded={searchOpen && matches.length > 0} aria-autocomplete="list" aria-controls={resultsId}
          onfocus={() => searchOpen = true} onblur={() => setTimeout(() => searchOpen = false, 150)}
          onkeydown={(event) => { if (event.key === 'Enter' && matches[0]) choose(matches[0].id); if (event.key === 'Escape') { query = ''; searchOpen = false; } }} />
        {#if searchOpen && query.trim()}
          <div class="tree-search-results" id={resultsId} role="listbox" aria-label={copy.searchTree}>
            {#each matches as person (person.id)}
              <Button class="tree-search-result" variant="ghost" size="inline" role="option" aria-selected="false"
                onclick={() => choose(person.id)}>
                <PersonAvatar photo={person.photo} crop={person.crop} gender={person.gender} size={28} {mediaUrlFor} round />
                <span>{person.name}</span><span class="tree-card-years">{lifeSpan(person)}</span>
              </Button>
            {:else}
              <p class="tree-search-empty">{copy.noMatch}</p>
            {/each}
          </div>
        {/if}
      </div>
      {#if views.length > 1}
        <div class="tree-views">
          <SegmentedControl label={copy.view} value={view} onchange={(next) => { chosen = next; }}
            options={views.map((value) => ({ value, label: copy.views[value] }))} />
        </div>
      {/if}
      <div class="tree-buttons">
        <Button variant="secondary" size="icon" aria-label={copy.zoomIn} title={copy.zoomIn} onclick={() => zoomBy(1.25)}><ZoomIn size={16} aria-hidden="true" /></Button>
        <Button variant="secondary" size="icon" aria-label={copy.zoomOut} title={copy.zoomOut} onclick={() => zoomBy(0.8)}><ZoomOut size={16} aria-hidden="true" /></Button>
        <Button variant="secondary" size="icon" aria-label={copy.fit} title={copy.fit} onclick={() => fit()}><Maximize size={16} aria-hidden="true" /></Button>
        {#if !fan}
          <Button variant="secondary" size="icon" aria-label={expanded ? copy.collapseAll : copy.expandAll}
            title={expanded ? copy.collapseAll : copy.expandAll} onclick={toggleExpanded}>
            {#if expanded}<ChevronsDownUp size={16} aria-hidden="true" />{:else}<ChevronsUpDown size={16} aria-hidden="true" />{/if}
          </Button>
        {/if}
        {#if home && home !== focus}
          <Button variant="secondary" size="icon" aria-label={copy.home} title={copy.home} onclick={() => refocus(home)}><House size={16} aria-hidden="true" /></Button>
        {/if}
      </div>
    </div>
  </div>
</section>

<style>
  .family-tree { min-width: 0; }
  .tree-viewport {
    position: relative; overflow: hidden; touch-action: none; user-select: none; cursor: grab;
    border: 1px solid var(--rich-line); border-radius: var(--rich-radius-lg, .75rem);
    background:
      radial-gradient(circle at 1px 1px, color-mix(in srgb, var(--rich-muted) 22%, transparent) 1px, transparent 0) 0 0 / 22px 22px,
      var(--rich-surface-wash);
  }
  .tree-viewport:active { cursor: grabbing; }
  .tree-viewport:focus-visible { outline: 2px solid var(--rich-accent); outline-offset: 2px; }
  .tree-message { position: absolute; inset: 0; display: grid; place-items: center; margin: 0; color: var(--rich-text-secondary); }
  .tree-canvas { position: absolute; left: 0; top: 0; transform-origin: 0 0; will-change: transform; }
  .tree-canvas.animate { transition: transform 440ms cubic-bezier(.2, .8, .2, 1); }
  .fan-layer { position: absolute; left: 0; top: 0; }
  /* Beside the search on wider screens; a row of its own in the phone bar. */
  .tree-views { position: absolute; top: 0; left: calc(min(18rem, 100% - 3.25rem) + .5rem); }
  .compact .tree-views { position: static; order: 3; flex: 1 0 100%; }
  .compact .tree-views :global([role='radiogroup']) { display: flex; width: 100%; }
  .compact .tree-views :global(.segmented-option) { flex: 1; }
  .tree-edges { position: absolute; left: 0; top: 0; width: 1px; height: 1px; overflow: visible; pointer-events: none; }
  .tree-edges path { fill: none; stroke: color-mix(in srgb, var(--rich-muted) 70%, var(--rich-surface-wash)); stroke-width: 1.5; }
  /* Each line is drawn over a gap in the lines before it, so crossing families bridge. */
  .tree-edges path.halo { stroke: var(--rich-surface-wash); stroke-width: 7; }
  /* Parents other than birth parents: dashed, with the relation named on the line. */
  .tree-edges path.dashed { stroke-dasharray: 5 4; }
  .tree-edges path.couple { stroke: color-mix(in srgb, var(--rich-accent) 55%, var(--rich-muted)); stroke-width: 2; }
  .tree-edges .couple-mark circle {
    fill: var(--rich-surface-wash); stroke: color-mix(in srgb, var(--rich-accent) 70%, var(--rich-muted)); stroke-width: 1.6;
  }
  .tree-labels { position: absolute; left: 0; top: 0; width: 1px; height: 1px; overflow: visible; pointer-events: none; }
  .tree-relation {
    position: absolute; left: 0; top: 0; padding: .05rem .4rem; white-space: nowrap;
    border: 1px dashed color-mix(in srgb, var(--rich-muted) 70%, transparent); border-radius: var(--rich-radius-pill, 999px);
    background: var(--rich-surface-raised); color: var(--rich-text-secondary); font-size: .6875rem; line-height: 1.3;
  }
  .tree-card {
    position: absolute; left: 0; top: 0; box-sizing: border-box;
    border: 1px solid var(--rich-line); border-radius: var(--rich-radius-md, .5rem);
    background: var(--rich-surface-raised); color: var(--rich-text);
    transition: transform 440ms cubic-bezier(.2, .8, .2, 1), border-color 160ms;
  }
  .tree-card.focus {
    border: 2px solid var(--rich-accent);
    background: color-mix(in srgb, var(--rich-accent) 9%, var(--rich-surface-raised));
    box-shadow: 0 0 0 4px color-mix(in srgb, var(--rich-accent) 16%, transparent);
  }
  .tree-card.selected { outline: 2px solid var(--rich-accent); outline-offset: 2px; }
  .tree-card :global(.tree-card-main) {
    display: flex; align-items: center; justify-content: flex-start; gap: .6rem; width: 100%; height: 100%;
    padding: .55rem 1.6rem .55rem .55rem; border-radius: inherit; color: inherit; text-align: start; cursor: pointer;
  }
  .tree-card :global(.tree-card-main:hover) { background: color-mix(in srgb, var(--rich-accent) 7%, transparent); }
  .tree-card-text { display: flex; min-width: 0; flex-direction: column; gap: .15rem; }
  .tree-card-name {
    display: -webkit-box; overflow: hidden; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2;
    font-size: var(--rich-fs-sm, .875rem); font-weight: var(--rich-fw-semibold, 600); line-height: 1.2; overflow-wrap: break-word;
  }
  .tree-card-years { color: var(--rich-text-secondary); font-size: var(--rich-fs-xs, .75rem); font-variant-numeric: tabular-nums; white-space: nowrap; }
  /* Phones: photo above the name, so names keep whole words in a narrow card. */
  .compact .tree-card :global(.tree-card-main) { flex-direction: column; justify-content: flex-start; gap: .35rem; padding: .5rem .4rem .45rem; text-align: center; }
  .compact .tree-card-text { align-items: center; gap: .1rem; }
  /* The chip sits below the crosshair, so it may use the card's right padding for longer labels. */
  .tree-card-text :global(.evidence-chip) { max-width: calc(100% + 1.2rem); margin-right: -1.2rem; }
  .compact .tree-card-text :global(.evidence-chip) { align-self: center; max-width: 100%; margin-right: 0; }
  .compact .tree-card-name { font-size: var(--rich-fs-xs, .75rem); }
  .compact .tree-card :global(.tree-card-center) { top: .15rem; right: .15rem; }
  .tree-card :global(.tree-card-center) {
    position: absolute; top: .3rem; right: .3rem; display: grid; place-items: center; width: 1.35rem; height: 1.35rem;
    border-radius: 50%; color: var(--rich-muted); opacity: .55;
  }
  .tree-card:hover :global(.tree-card-center), .tree-card :global(.tree-card-center:focus-visible) { opacity: 1; color: var(--rich-accent); }
  .tree-card :global(.tree-card-more) {
    position: absolute; left: 50%; display: grid; place-items: center; width: 1.6rem; height: 1.1rem; transform: translateX(-50%);
    border: 1px solid var(--rich-line); border-radius: var(--rich-radius-pill, 999px); background: var(--rich-surface-raised); color: var(--rich-text-secondary);
  }
  .tree-card :global(.tree-card-more.up) { top: -.6rem; }
  .tree-card :global(.tree-card-more.down) { bottom: -.6rem; }
  .tree-toolbar { position: absolute; inset: .75rem; pointer-events: none; }
  .tree-toolbar > * { pointer-events: auto; }
  .tree-search {
    position: relative; display: flex; align-items: center; gap: .4rem; width: min(18rem, calc(100% - 3.25rem)); padding: 0 .65rem;
    border: 1px solid var(--rich-line); border-radius: var(--rich-radius-md, .5rem); background: var(--rich-surface-raised); color: var(--rich-muted);
  }
  .tree-search input {
    flex: 1; min-width: 0; min-height: 2.5rem; border: 0; background: transparent; color: var(--rich-text); font-size: max(16px, var(--rich-fs-sm, .875rem)); outline: none;
  }
  .tree-search:focus-within { border-color: var(--rich-accent); }
  .tree-search-results {
    position: absolute; top: calc(100% + .35rem); left: 0; right: 0; z-index: 2; display: flex; flex-direction: column; padding: .3rem;
    border: 1px solid var(--rich-line); border-radius: var(--rich-radius-md, .5rem); background: var(--rich-surface-raised);
  }
  .tree-search-results :global(.tree-search-result) {
    display: flex; align-items: center; justify-content: flex-start; gap: .5rem; width: 100%; min-height: 2.5rem; padding: .25rem .4rem;
    border-radius: var(--rich-radius-sm, .375rem); color: var(--rich-text); text-align: start;
  }
  .tree-search-results :global(.tree-search-result:hover) { background: var(--rich-accent-soft); }
  .tree-search-results :global(.tree-search-result span:first-of-type) { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .tree-search-empty { margin: 0; padding: .5rem; color: var(--rich-text-secondary); font-size: var(--rich-fs-sm, .875rem); }
  /* Top right, so the controls stay on screen when a filled tree is taller than the window. */
  .tree-buttons {
    position: absolute; top: 0; right: 0; display: flex; flex-direction: column; gap: .35rem; pointer-events: auto;
  }
  /* Phones: search across the top, buttons in a row at the bottom; the opening view avoids both. */
  .compact .tree-toolbar {
    inset: 0 0 auto 0; z-index: 1; display: flex; flex-wrap: wrap; align-items: center; gap: .4rem; padding: .5rem;
    border-bottom: 1px solid var(--rich-line); background: var(--rich-surface-raised);
  }
  .compact .tree-search { flex: 1 1 0; width: auto; min-width: 0; }
  .compact .tree-search input { width: 100%; }
  .compact .tree-buttons { position: static; flex-direction: row; }
  @media (prefers-reduced-motion: reduce) {
    .tree-card, .tree-canvas.animate { transition: none; }
  }
</style>
