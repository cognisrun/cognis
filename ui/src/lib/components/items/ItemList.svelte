<script lang="ts">
  /**
   * A list of item rows with one tab stop (roving tabindex). Its keys come from the document's
   * keymap (`$lib/rich/keymap`: the reader's standard or Vim profile plus the document's own
   * shortcuts); the list acts on the commands. With rows selected, done, snooze and plan act on the
   * selection when the list offers that action in bulk. Keys act only while focus is in the list.
   *
   * Grouped lists show a header per group with its count; a group collapses (remembered on the
   * device under `storageKey`) and can be selected whole.
   *
   * A `board` lays the groups out side by side as columns (Kanban): the move targets lead, empty ones
   * included, each column is a drop zone for its group's value, and swimlanes (collapsible like groups)
   * split the rows by a second value, each with every column.
   *
   * Dragging a row (`$lib/items/drag`) reorders it within its group when the list declares an order,
   * and drops it on any destination the row offers (`targets`): another group, or the bar of plan
   * days, owners and other lists that shows while it is dragged. `m` opens Move to…, the same
   * destinations without a gesture.
   */
  import { onDestroy, onMount, type Snippet } from 'svelte';
  import ChevronDown from 'lucide-svelte/icons/chevron-down';
  import Ellipsis from 'lucide-svelte/icons/ellipsis';
  import { isRichPhoneViewport } from '$lib/stores/viewport';
  import { rowSwipe } from './row-swipe';
  import { focusItemList, neighbourList, registerItemList, showsKeyHint } from '$lib/items/key-hint.svelte';
  import { keyOf, keymapProfile, keyLabel, type DeclaredShortcut, type KeyCommand, type KeyResolver } from '$lib/rich/keymap';
  import { boardColumns, boardLanes, groupItems, moveTo, type BoardLane, type Move } from '$lib/items/plan';
  import { startDrag } from '$lib/items/drag';
  import type { MoveDestination } from '$lib/items/moves';
  import { portal } from '$lib/actions/portal';
  import ItemRow from './ItemRow.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import type { ItemCopy } from '$lib/items/copy';
  import type { ItemSlotName, ItemView, MoveTarget, PlanPreset } from '$lib/items/types';

  let {
    items, copy, label, keys, shortcuts = [], onaction, onopen, onmenu, oncapture, onundo, onwork, onreply, work, below,
    selectable = false, selected = $bindable([]), bulk = [], onbulk, onmove, grouped = false, reading = false, groupFacts, groupPage, groupChoices, ongroupmenu, groupsCollapsed = false, reveal = false, matchesOnly = false, storageKey = null,
    targets, ontarget, onmoveto, dropId = null, ondragstart, inlineVerbs = 0, board = null, opens = false, doneLabel,
  }: {
    /** Show the groups as board columns: the move targets in order, and whether rows split into swimlanes. */
    board?: { targets: readonly MoveTarget[]; lanes: boolean; startAfter?: string } | null;
    /** The row's first N verbs show as buttons on the row. */
    inlineVerbs?: number;
    /** The rows are finished things to read (ItemRow `opens`); `doneLabel` names their done gesture. */
    opens?: boolean;
    doneLabel?: string;
    /** A drag began: whatever a long press opened closes. */
    ondragstart?: () => void;
    items: ItemView[];
    copy: ItemCopy;
    label: string;
    /** The document's key resolver. */
    keys: KeyResolver;
    /** The document's own shortcuts, for the hint row. */
    shortcuts?: readonly DeclaredShortcut[];
    onaction: (item: ItemView, slot: ItemSlotName, anchor: HTMLElement, choice?: string) => void;
    onopen: (item: ItemView) => void;
    onmenu: (item: ItemView, anchor: HTMLElement) => void;
    oncapture?: () => void;
    onundo?: () => void;
    /** Start agent work on a row; only for the document's owner, on rows with a declared verb. */
    onwork?: (item: ItemView, anchor: HTMLElement, verb?: string | null) => void;
    /** Reply on a row: open it with its conversation. */
    onreply?: (item: ItemView) => void;
    work?: Snippet<[string[]]>;
    /** Drawn under a row: the live work its actions started. */
    below?: Snippet<[ItemView]>;
    /** Rows can be selected for bulk actions. */
    selectable?: boolean;
    /** The selected row keys. */
    selected?: string[];
    /** The slots a selection can run; any other slot acts on the focused row. */
    bulk?: readonly ItemSlotName[];
    /** Run a slot on the selection from a key (`choice`: a plan preset). */
    onbulk?: (slot: ItemSlotName, anchor: HTMLElement, choice?: string) => void;
    /** Move a row by hand. */
    onmove?: (item: ItemView, move: Move) => void;
    /** The rows are sentences: plain headings, nothing to fold or count. */
    reading?: boolean;
    /** Rows are grouped by `ItemView.group`. */
    grouped?: boolean;
    /** The facts a group header shows after its value. */
    groupFacts?: (items: ItemView[]) => string;
    /** Opens the page that shows a group in full, when it has one. */
    groupPage?: (items: ItemView[]) => (() => void) | null;
    /** Buttons that act on a whole group. */
    groupChoices?: (items: ItemView[]) => { value: string; label: string; run: () => void }[];
    /** Open a group's menu (a phone, where the header has no room for its buttons). */
    ongroupmenu?: (name: string, entries: { id: string; label: string; run: () => void }[], anchor: HTMLElement) => void;
    /** Groups start collapsed until the reader opens them. */
    groupsCollapsed?: boolean;
    /** Every group and lane is open whatever the reader closed (the rows are matches of a filter). */
    reveal?: boolean;
    /** A board leaves out the columns without a row (something narrows the page). */
    matchesOnly?: boolean;
    /** Where the reader's open and collapsed groups are remembered on this device. */
    storageKey?: string | null;
    /** Where a row can be dropped besides its own place (`$lib/items/moves`). */
    targets?: (item: ItemView) => MoveDestination[];
    /** A row was dropped on one of its destinations. */
    ontarget?: (item: ItemView, id: string) => void;
    /** Open Move to… for a row (the `m` key). */
    onmoveto?: (item: ItemView, anchor: HTMLElement) => void;
    /** This list takes rows dragged from another list under this destination ID. */
    dropId?: string | null;
  } = $props();

  const SLOTS: Partial<Record<KeyCommand, [ItemSlotName, PlanPreset?]>> = {
    done: ['done'], snooze: ['snooze'], ask: ['ask'], today: ['plan', 'today'], thisWeek: ['plan', 'this_week'],
    priority: ['priority'],
  };
  const HINT_KEY = 'cognis.items.keys-used';
  let list = $state<HTMLElement>();
  let current = $state('');
  let within = $state(false);
  let keysUsed = $state(typeof localStorage !== 'undefined' && localStorage.getItem(HINT_KEY) === '1');

  // Groups, and the ones the reader collapsed or opened against the declared default.
  const groups = $derived(grouped ? groupItems(items) : [{ value: '', items }]);
  let toggled = $state<Record<string, boolean>>({});
  // The remembered groups load once the list knows where they are kept.
  $effect.pre(() => { toggled = readToggled(storageKey); });
  function readToggled(key: string | null): Record<string, boolean> {
    if (!key || typeof localStorage === 'undefined') return {};
    try {
      const value: unknown = JSON.parse(localStorage.getItem(key) ?? '{}');
      return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, boolean> : {};
    } catch { return {}; }
  }
  const collapsed = (value: string) => grouped && !reading && !reveal && (toggled[value] ?? groupsCollapsed);
  function remember() {
    if (!storageKey) return;
    try { localStorage.setItem(storageKey, JSON.stringify(toggled)); } catch { /* Optional persistence. */ }
  }
  function toggleGroup(value: string) {
    if (reveal) return;
    toggled = { ...toggled, [value]: !collapsed(value) };
    remember();
  }
  // A board's swimlanes: collapsed state kept beside the groups' (a lane value never collides with a group's).
  const laneKey = (value: string) => `lane:${value}`;
  const laneClosed = (value: string) => !reveal && (toggled[laneKey(value)] ?? false);
  function toggleLane(value: string) {
    if (reveal) return;
    toggled = { ...toggled, [laneKey(value)]: !laneClosed(value) };
    remember();
  }
  // Without rows a board still shows its (empty) columns, in one unnamed lane.
  const sections = $derived.by((): BoardLane<ItemView>[] => {
    if (!board) return [];
    const lanes = board.lanes ? boardLanes(items, board.targets) : [];
    const all = lanes.length ? lanes : [{ value: '', items, columns: boardColumns(items, board.targets) }];
    return matchesOnly ? all.map((lane) => ({ ...lane, columns: lane.columns.filter((column) => column.items.length) })) : all;
  });
  // Where one column fills most of the screen (a phone), the board opens past `startAfter`, or at the
  // column the reader left it at. A filter leaves columns out, so its position is neither used nor kept.
  let scroller = $state<HTMLElement>();
  let placed = false;
  const columnKey = $derived(storageKey ? `${storageKey}:column` : null);
  const columnNodes = () => [...(scroller?.querySelector('.board-columns')?.querySelectorAll<HTMLElement>(':scope > .board-column') ?? [])];
  const single = (columns: HTMLElement[]) => !!scroller?.clientWidth && columns.length > 1 && columns[0].offsetWidth * 2 > scroller.clientWidth;
  function place() {
    const columns = columnNodes();
    if (placed || matchesOnly || !scroller?.clientWidth || !columns.length) return;
    placed = true;
    if (!single(columns)) return;
    let kept: string | null = null;
    try { kept = columnKey ? localStorage.getItem(columnKey) : null; } catch { /* Optional persistence. */ }
    const at = (value: string | null | undefined) => columns.findIndex((column) => column.dataset.itemGroup === value);
    const target = columns[kept !== null && at(kept) >= 0 ? at(kept) : board?.startAfter ? at(board.startAfter) + 1 : 0];
    if (target) scroller.scrollLeft += target.getBoundingClientRect().left - scroller.getBoundingClientRect().left;
  }
  $effect(() => {
    void sections;
    if (matchesOnly) placed = false; else place();
  });
  // A page that was hidden comes back without its scroll position.
  $effect(() => {
    if (!scroller || typeof ResizeObserver === 'undefined') return;
    let shown = scroller.clientWidth > 0;
    const observer = new ResizeObserver(() => {
      const now = !!scroller && scroller.clientWidth > 0;
      if (now && !shown) { placed = false; place(); }
      shown = now;
    });
    observer.observe(scroller);
    return () => observer.disconnect();
  });
  function boardScrolled() {
    const columns = columnNodes();
    if (!placed || matchesOnly || !columnKey || !single(columns)) return;
    const left = scroller!.getBoundingClientRect().left;
    const away = (column: HTMLElement) => Math.abs(column.getBoundingClientRect().left - left);
    const nearest = columns.reduce((best, column) => (away(column) < away(best) ? column : best));
    try { localStorage.setItem(columnKey, nearest.dataset.itemGroup ?? ''); } catch { /* Optional persistence. */ }
  }
  // One lane says nothing the columns do not.
  const laned = $derived(!!board?.lanes && sections.length > 1);
  // The rows the keys move through: those of open groups (open lanes of a board), in the order shown.
  const visible = $derived(board
    ? sections.flatMap((lane) => (laned && laneClosed(lane.value) ? [] : lane.columns.flatMap((column) => column.items)))
    : groups.flatMap((group) => (collapsed(group.value) ? [] : group.items)));

  // The tab stop stays on the current row, or the row that took its place when it left.
  // The index follows the row as rows above it come and go, and is also taken when the
  // row is chosen: an action can hide it in the same tick.
  let lastIndex = 0;
  function select(key: string) {
    current = key;
    lastIndex = Math.max(0, visible.findIndex((item) => item.key === key));
  }
  $effect.pre(() => {
    const index = visible.findIndex((item) => item.key === current);
    if (index >= 0) lastIndex = index;
  });
  const stop = $derived.by(() => {
    const index = visible.findIndex((item) => item.key === current);
    if (index >= 0) return visible[index].key;
    return visible[Math.min(lastIndex, visible.length - 1)]?.key ?? '';
  });
  let hadFocus = false;
  onMount(() => registerItemList(list!));
  // One hint row per document: under the focused list, otherwise under the first one.
  const hint = $derived(!keysUsed && items.length > 0 && !!list && showsKeyHint(list));
  const startsWork = $derived(Boolean(onwork) && items.some((item) => item.verbs.length > 0));
  // The hint row: the keys this list offers in the reader's profile, then the document's own.
  const hintKeys = $derived.by(() => {
    const profile = $keymapProfile;
    const hints = copy.keyHints;
    const entry = (commands: KeyCommand[], name: string) => [...commands.map((command) => keyOf(profile, command) ?? ''), name];
    return [
      entry(['next', 'previous'], hints.move),
      ...(selectable ? [entry(['select'], hints.select)] : []),
      ...(items.some((item) => item.slots.includes('done')) ? [entry(['done'], hints.done)] : []),
      ...(items.some((item) => item.slots.includes('snooze')) ? [entry(['snooze'], hints.snooze)] : []),
      ...(items.some((item) => item.slots.includes('plan')) ? [entry(['today', 'thisWeek'], hints.plan)] : []),
      ...(items.some((item) => item.slots.includes('priority')) ? [entry(['priority'], hints.priority)] : []),
      ...(startsWork || items.some((item) => item.slots.includes('delegate')) ? [entry(['work'], hints.work)] : []),
      ...(onreply ? [entry(['reply'], hints.reply)] : []),
      ...(onmoveto && items.some(canMove) ? [entry(['moveTo'], hints.moveTo)] : []),
      entry(['open'], hints.open), ...(oncapture ? [entry(['new'], hints.new)] : []), ...(onundo ? [entry(['undo'], hints.undo)] : []),
      ...shortcuts.map((shortcut) => [keyLabel(shortcut.key), shortcut.label]),
      entry(['shortcuts'], hints.shortcuts),
    ];
  });
  $effect(() => {
    // A row that left (done, snoozed) hands focus to its neighbour instead of the page.
    // Runs on every list change: the neighbour can be the row that was the stop already.
    const key = stop;
    void items;
    const lost = !document.activeElement || document.activeElement === document.body;
    if (hadFocus && key && lost) rowElement(key)?.focus({ preventScroll: false });
  });
  // Rows that left the list leave the selection.
  $effect(() => {
    const present = new Set(items.map((item) => item.key));
    if (selected.some((key) => !present.has(key))) selected = selected.filter((key) => present.has(key));
  });
  const selecting = $derived(selectable && selected.length > 0);

  function rowElement(key: string) {
    return list?.querySelector<HTMLElement>(`[data-item-key="${CSS.escape(key)}"]`) ?? null;
  }
  function focusRow(key: string) {
    select(key);
    const row = rowElement(key);
    row?.focus();
    row?.scrollIntoView({ block: 'nearest' });
  }
  // Vim's V: rows between the anchor and the row reached join the selection as the reader moves.
  let rangeAnchor = $state<string | null>(null);
  function move(step: number, extend = false, onward = false) {
    const index = Math.max(0, visible.findIndex((item) => item.key === stop));
    // One step past the end goes on in the page's next list, unless rows are being selected.
    if (onward && !extend && !rangeAnchor && !visible[index + step] && list) {
      const rows = neighbourList(list, step)?.querySelectorAll<HTMLElement>('[data-item-row]');
      const row = rows?.[step > 0 ? 0 : rows.length - 1];
      if (row) { row.focus(); row.scrollIntoView({ block: 'nearest' }); return; }
    }
    const next = visible[Math.min(visible.length - 1, Math.max(0, index + step))];
    if (!next) return;
    if (rangeAnchor && selectable) {
      const from = visible.findIndex((item) => item.key === rangeAnchor);
      const to = visible.indexOf(next);
      const range = visible.slice(Math.min(from, to), Math.max(from, to) + 1).map((item) => item.key);
      selected = [...selected.filter((key) => !range.includes(key)), ...range];
    } else if (extend && selectable) {
      // ⇧j/⇧k: the row left and the row reached are both selected.
      const add = [stop, next.key].filter((key) => key && !selected.includes(key));
      if (add.length) selected = [...selected, ...add];
    }
    focusRow(next.key);
  }
  $effect(() => { if (!selected.length) rangeAnchor = null; });
  function toggle(key: string) {
    selected = selected.includes(key) ? selected.filter((entry) => entry !== key) : [...selected, key];
  }
  function selectGroup(keys: string[]) {
    const all = keys.every((key) => selected.includes(key));
    selected = all ? selected.filter((key) => !keys.includes(key)) : [...selected, ...keys.filter((key) => !selected.includes(key))];
  }
  // A phone's group header has a menu instead of buttons: what acts on the group, then selecting it.
  let slid = $state<{ group: string; offset: number } | null>(null);
  function openGroupMenu(name: string, choices: { value: string; label: string; run: () => void }[], keys: string[], anchor: HTMLElement) {
    ongroupmenu?.(name, [...choices.map((choice) => ({ id: choice.value, label: choice.label, run: choice.run })),
      ...(selectable ? [{ id: 'select', label: keys.every((key) => selected.includes(key)) ? copy.clearSelection : copy.selectGroup, run: () => selectGroup(keys) }] : [])], anchor);
  }
  /** The rows a manual move happens among: the row's group as shown. */
  function peers(item: ItemView): ItemView[] {
    if (board) return items.filter((entry) => entry.group === item.group && entry.lane === item.lane);
    return (groups.find((group) => group.value === item.group) ?? groups[0]).items;
  }
  function moveBy(item: ItemView, step: number) {
    const rows = peers(item);
    const index = rows.findIndex((entry) => entry.key === item.key);
    const placed = moveTo(rows, item.key, index + step);
    if (placed) onmove?.(item, placed);
  }
  function used() {
    if (keysUsed) return;
    keysUsed = true;
    try { localStorage.setItem(HINT_KEY, '1'); } catch { /* private mode keeps the hint */ }
  }
  /** A group header's toggle, when focus is on one. */
  function groupOf(target: HTMLElement): string | null {
    const toggle = target.closest<HTMLElement>('[data-item-group-toggle]');
    return toggle ? toggle.closest<HTMLElement>('[data-item-group]')?.dataset.itemGroup ?? '' : null;
  }
  function setGroup(value: string, open: boolean) {
    if (collapsed(value) === open) toggleGroup(value);
  }
  /** A board lane's toggle, when focus is on one. */
  function laneOf(target: HTMLElement): string | null {
    const toggle = target.closest<HTMLElement>('[data-item-lane-toggle]');
    return toggle ? toggle.closest<HTMLElement>('[data-item-lane]')?.dataset.itemLane ?? '' : null;
  }
  function setLane(value: string, open: boolean) {
    if (laneClosed(value) === open) toggleLane(value);
  }
  function laneToggle(value: string) {
    return list?.querySelector<HTMLElement>(`[data-item-lane="${CSS.escape(value)}"] [data-item-lane-toggle]`) ?? null;
  }
  function groupToggle(value: string) {
    return list?.querySelector<HTMLElement>(`[data-item-group="${CSS.escape(value)}"] [data-item-group-toggle]`) ?? null;
  }
  /** On a board ← and → go to the card at the same height in the next column that has one. */
  function moveAcross(step: number): boolean {
    const columns = sections.find((lane) => lane.columns.some((column) => column.items.some((item) => item.key === stop)))?.columns.filter((column) => column.items.length) ?? [];
    const at = columns.findIndex((column) => column.items.some((item) => item.key === stop));
    const next = columns[at + step];
    if (at < 0 || !next) return at >= 0;
    const height = columns[at].items.findIndex((item) => item.key === stop);
    focusRow(next.items[Math.min(height, next.items.length - 1)].key);
    return true;
  }
  function keydown(event: KeyboardEvent) {
    if (event.defaultPrevented) return;
    if (board && (event.key === 'ArrowLeft' || event.key === 'ArrowRight') && !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey
      && (event.target as HTMLElement).matches('[data-item-row]') && moveAcross(event.key === 'ArrowRight' ? 1 : -1)) { event.preventDefault(); used(); return; }
    const match = keys.resolve(event);
    if (!match) return;
    const target = event.target as HTMLElement;
    const handled = () => { event.preventDefault(); used(); };
    const item = visible.find((entry) => entry.key === stop);
    const anchor = item ? rowElement(item.key) : null;
    if (match.kind === 'shortcut') {
      // A document shortcut on an item slot acts on the focused row (or the selection); others are the document's.
      const slot = match.shortcut.slot as ItemSlotName | undefined;
      if (!slot || !item || !anchor) return;
      if (selecting && onbulk && bulk.includes(slot)) { handled(); onbulk(slot, anchor); return; }
      if (item.slots.includes(slot)) { handled(); onaction(item, slot, anchor); }
      return;
    }
    const command = match.command;
    const group = grouped && !board ? groupOf(target) : null;
    const lane = laned ? laneOf(target) : null;
    if (lane !== null) {
      if (command === 'open' && event.key !== 'Enter') { handled(); setLane(lane, true); return; }
      if (command === 'back') { handled(); setLane(lane, false); return; }
    }
    if (group !== null) {
      // On a group header: l opens the group, h closes it, Enter keeps the button's own toggle.
      if (command === 'open' && event.key !== 'Enter') { handled(); setGroup(group, true); return; }
      if (command === 'back') { handled(); setGroup(group, false); return; }
    }
    switch (command) {
      case 'next': case 'previous': case 'extendNext': case 'extendPrevious':
        handled(); move(command === 'next' || command === 'extendNext' ? 1 : -1, command.startsWith('extend'), true); return;
      case 'first': case 'last': handled(); move(command === 'first' ? -visible.length : visible.length); return;
      case 'clear': if (selecting) { event.preventDefault(); selected = []; } return;
      case 'new': if (oncapture) { handled(); oncapture(); } return;
      case 'undo': if (onundo) { handled(); onundo(); } return;
      case 'moveUp': case 'moveDown':
        if (item?.movable && onmove) { handled(); moveBy(item, command === 'moveUp' ? -1 : 1); } return;
    }
    if (!item || !anchor) return;
    switch (command) {
      case 'select': if (selectable) { handled(); toggle(item.key); } return;
      case 'selectRange':
        if (!selectable) return;
        handled();
        if (rangeAnchor) { rangeAnchor = null; return; }
        rangeAnchor = item.key;
        if (!selected.includes(item.key)) selected = [...selected, item.key];
        return;
      case 'open': if (target === anchor) { handled(); onopen(item); } return;
      case 'back':
        // On a row, h closes its group and leaves focus on the group's header.
        if (laned && target === anchor) { handled(); setLane(item.lane, false); laneToggle(item.lane)?.focus(); return; }
        if (grouped && !board && target === anchor) { handled(); setGroup(item.group, false); groupToggle(item.group)?.focus(); }
        return;
      case 'reply': if (onreply) { handled(); onreply(item); } return;
      case 'moveTo': if (onmoveto && canMove(item)) { handled(); onmoveto(item, anchor); } return;
      case 'work':
        if (onwork && item.verbs.length) { handled(); onwork(item, anchor); return; }
        if (item.slots.includes('delegate')) { handled(); onaction(item, 'delegate', anchor); }
        return;
    }
    const entry = SLOTS[command];
    if (!entry) return;
    const [slot, preset] = entry;
    if (selecting && onbulk && bulk.includes(slot)) { handled(); onbulk(slot, anchor, preset); return; }
    if (item.slots.includes(slot)) { handled(); onaction(item, slot, anchor, preset); }
  }

  // Dragging a row: within its own group (or the ungrouped list) the line shows where it lands among
  // the group's rows; elsewhere the zone under the pointer is one of its destinations.
  const reorders = (item: ItemView) => !!onmove && item.movable;
  const destinations = (item: ItemView) => targets?.(item) ?? [];
  function canMove(item: ItemView) { return reorders(item) || destinations(item).length > 0; }
  let drag = $state<{ key: string; line: number | null; bar: MoveDestination[]; top: boolean } | null>(null);
  let landing: number | null = null;
  function own(zone: HTMLElement, item: ItemView): boolean {
    return grouped ? zone.dataset.itemGroup === item.group && zone.closest('.item-list') === list : zone === list;
  }
  function dragRow(item: ItemView, event: PointerEvent) {
    const row = rowElement(item.key);
    if (!row || !list) return;
    const offered = destinations(item);
    const ids = new Set(offered.map((entry) => entry.id));
    const shown = new Set((board ? sections[0]?.columns ?? [] : groups).map((group) => `group:${group.value}`));
    const rows = peers(item);
    // A touch drag starts from a long press, which opened the menu or selected the row.
    ondragstart?.();
    if (selected.length) selected = [];
    focusRow(item.key);
    // The bar holds what the list itself does not show: plan days, owners, other lists, empty lanes.
    // It sits at the edge away from the row, so it never covers where the drag starts.
    const top = event.clientY > window.innerHeight / 2;
    drag = { key: item.key, line: null, bar: offered.filter((entry) => !shown.has(entry.id) && entry.id !== dropId), top };
    landing = null;
    active?.cancel();
    active = startDrag({
      row, pointerId: event.pointerId, x: event.clientX, y: event.clientY,
      // A group is a target only in this list: another list's groups belong to its own `receive`.
      accepts: (zone) => !zone.dataset.itemGroup || zone.closest('.item-list') === list,
      onhover: (zone, _x, y) => {
        if (!drag || !list) return;
        // A board column takes a drop, not an insertion line: the keyboard reorders within it.
        if (!zone || board || !own(zone, item) || !reorders(item)) { landing = null; drag = { ...drag, line: null }; return; }
        // The row lands before the first row whose middle lies below the pointer.
        const box = list.getBoundingClientRect();
        const others = rows.filter((entry) => entry.key !== item.key);
        const rects = others.map((entry) => rowElement(entry.key)?.getBoundingClientRect()).filter((rect): rect is DOMRect => !!rect);
        let to = rects.findIndex((rect) => y < rect.top + rect.height / 2);
        if (to < 0) to = rects.length;
        const edge = to < rects.length ? rects[to].top : (rects.at(-1)?.bottom ?? box.top);
        landing = to;
        drag = { ...drag, line: edge - box.top };
      },
      ondrop: (zone) => {
        if (own(zone, item)) {
          const placed = landing === null ? null : moveTo(rows, item.key, landing);
          if (placed) onmove?.(item, placed);
          return;
        }
        const id = zone.dataset.itemDrop ?? '';
        if (ids.has(id)) ontarget?.(item, id);
      },
      onend: () => { drag = null; landing = null; active = null; },
    });
  }
  let active: { cancel(): void } | null = null;
  // A list that goes away mid-drag (another page, its last row moved out) ends the drag with it.
  onDestroy(() => active?.cancel());
</script>

{#snippet rows(entries: ItemView[])}
  {#each entries as item (item.key)}
    <ItemRow {item} {copy} {reading} compact={!!board} focused={item.key === stop} active={within && item.key === stop} {work}
      {selecting} selected={selected.includes(item.key)} onselect={selectable ? () => { select(item.key); toggle(item.key); } : undefined}
      ondrag={canMove(item) ? (event) => dragRow(item, event) : undefined}
      onfocusrow={() => select(item.key)}
      onaction={(slot, anchor, choice) => { select(item.key); onaction(item, slot, anchor, choice); }}
      onopen={() => { select(item.key); onopen(item); }}
      onmenu={(anchor) => { select(item.key); onmenu(item, anchor); }}
      onwork={onwork && item.verbs.length ? (anchor, verb) => { select(item.key); onwork(item, anchor, verb); } : undefined} {inlineVerbs} {opens} {doneLabel} />
    {#if below}{@render below(item)}{/if}
  {/each}
{/snippet}

<!-- svelte-ignore a11y_interactive_supports_focus -->
<div bind:this={list} class="item-list" class:is-reading={reading} class:is-board={!!board} role="listbox" aria-label={label} aria-multiselectable={selectable || undefined} tabindex={-1}
  data-selecting={selecting || null} data-item-drop={dropId ?? 'self'}
  onkeydown={keydown} onfocusin={() => { within = true; hadFocus = true; focusItemList(list!, true); }}
  onfocusout={(event) => {
    if (list?.contains(event.relatedTarget as Node)) return;
    within = false;
    // Focus moving out of every list (not to another one) puts the hint back under the first.
    focusItemList(list!, false);
    // A focused row that leaves the list drops focus to the body; keep the claim so its neighbour takes it.
    if (event.relatedTarget) hadFocus = false;
  }}>
  {#if board}
    <div class="board" data-item-board bind:this={scroller} onscroll={boardScrolled}>
      {#each sections as lane (lane.value)}
        {@const open = !laned || !laneClosed(lane.value)}
        {@const laneName = lane.value || copy.noGroup}
        <div class="board-lane" data-item-lane={laned ? lane.value : null}>
          {#if laned}
            <div class="board-lane-head">
              <Button variant="ghost" size="inline" class="board-lane-toggle" aria-expanded={open} aria-disabled={reveal || undefined} data-item-lane-toggle
                aria-label={open ? copy.collapseGroup(laneName) : copy.expandGroup(laneName)} onclick={() => toggleLane(lane.value)}>
                <ChevronDown size={16} aria-hidden="true" class="item-group-chevron" />
                <span class="item-group-name">{laneName}</span>
                <span class="item-group-count" data-item-lane-count>{lane.items.length}</span>
              </Button>
            </div>
          {/if}
          {#if open}
            <div class="board-columns">
              {#each lane.columns as column (column.value)}
                {@const name = column.label || copy.noGroup}
                <div class="board-column" role="group" aria-label={name} data-item-group={column.value} data-item-drop={`group:${column.value}`}>
                  <div class="board-column-head">
                    <span class="item-group-name">{name}</span>
                    <span class="item-group-count" data-item-group-count>{column.items.length}</span>
                  </div>
                  <div class="board-cards">{@render rows(column.items)}</div>
                </div>
              {/each}
            </div>
          {/if}
        </div>
      {/each}
    </div>
  {:else if grouped}
    {#each groups as group, index (group.value)}
      {@const name = group.value || copy.noGroup}
      {@const open = !collapsed(group.value)}
      {@const keys = group.items.map((item) => item.key)}
      {@const facts = groupFacts?.(group.items) ?? ''}
      {@const page = groupPage?.(group.items) ?? null}
      {@const choices = groupChoices?.(group.items) ?? []}
      {@const inMenu = $isRichPhoneViewport && choices.length > 0 && !!ongroupmenu}
      {@const showMenu = (anchor: HTMLElement) => openGroupMenu(name, choices, keys, anchor)}
      <div class="item-group" role="group" aria-labelledby={`${storageKey ?? label}-group-${index}`}
        data-item-group={group.value} data-item-drop={`group:${group.value}`}>
        {#if reading}
          <h3 class="item-group-title" id={`${storageKey ?? label}-group-${index}`}>{group.value}</h3>
        {:else}
        <!-- A swipe left opens the menu; it never acts outside the board by itself. -->
        <div class="item-group-head" class:has-facts={!!facts} class:has-menu={inMenu} style:transform={slid?.group === group.value && slid.offset ? `translateX(${slid.offset}px)` : null}
          use:rowSwipe={{ canRight: () => false, canLeft: () => inMenu, hasMenu: () => inMenu, onLift: () => {}, onSettle: () => {},
            onOffset: (offset) => { slid = offset ? { group: group.value, offset } : null; }, onCommit: (_direction, anchor) => showMenu(anchor), onMenu: (anchor) => { if (inMenu) showMenu(anchor); } }}>
          <Button variant="ghost" size="inline" class="item-group-toggle" aria-expanded={open} aria-disabled={reveal || undefined} data-item-group-toggle
            aria-label={open ? copy.collapseGroup(name) : copy.expandGroup(name)} aria-describedby={`${facts ? `${storageKey ?? label}-facts-${index} ` : ''}${storageKey ?? label}-count-${index}`}
            onclick={() => toggleGroup(group.value)}>
            <ChevronDown size={16} aria-hidden="true" class="item-group-chevron" />
            <span id={`${storageKey ?? label}-group-${index}`} class="item-group-name">{name}</span>
            {#if facts}<span class="item-group-facts" id={`${storageKey ?? label}-facts-${index}`}>{facts}</span>{/if}
            <span class="item-group-count" id={`${storageKey ?? label}-count-${index}`} data-item-group-count>{group.items.length}</span>
          </Button>
          {#if page}
            <Button variant="ghost" size="inline" class="item-group-page" data-item-group-page
              aria-label={copy.openGroupPage(name)} onclick={page}>{copy.openPage}</Button>
          {/if}
          {#if inMenu}
            <Button variant="ghost" size="icon-mobile" aria-haspopup="menu" data-item-group-menu aria-label={copy.groupMenu(name)}
              onclick={(event: MouseEvent) => showMenu(event.currentTarget as HTMLElement)}><Ellipsis size={18} aria-hidden="true" /></Button>
          {/if}
          {#if choices.length && (!inMenu || open)}
            <div class="item-group-choices" role="group" aria-label={name}>
              {#each choices as choice (choice.value)}
                <Button variant="secondary" size="sm" data-item-group-choice={choice.value} aria-label={`${choice.label}: ${name}`} onclick={choice.run}>{choice.label}</Button>
              {/each}
            </div>
          {/if}
          {#if selectable && !inMenu}
            {@const all = keys.every((key) => selected.includes(key))}
            <Button variant="ghost" size="inline" class="item-group-select" aria-pressed={all} data-item-group-select
              aria-label={copy.selectGroupOf(name)} onclick={() => selectGroup(keys)}>{all ? copy.clearSelection : copy.selectGroup}</Button>
          {/if}
        </div>
        {/if}
        {#if open}{@render rows(group.items)}{/if}
      </div>
    {/each}
  {:else}
    {@render rows(items)}
  {/if}
  {#if drag && drag.line !== null}<div class="item-drop-line" style:top={`${drag.line}px`} aria-hidden="true"></div>{/if}
</div>
{#if drag?.bar.length}
  <!-- Drop targets the list does not show itself; the Move to… menu offers the same. -->
  <div class="item-drop-bar" class:top={drag.top} use:portal aria-hidden="true" data-testid="item-drop-bar">
    {#each drag.bar as target (target.id)}
      <div class="item-drop-target" data-item-drop={target.id} data-drop-kind={target.kind}>
        <span class="item-drop-label">{target.label}</span>{#if target.detail}<span class="item-drop-detail">{target.detail}</span>{/if}
      </div>
    {/each}
  </div>
{/if}
{#if hint}
  <div class="item-keys" aria-hidden="true">
    {#each hintKeys as entry (entry.join())}
      <span>{#each entry.slice(0, -1) as key (key)}<kbd>{key}</kbd>{/each} {entry.at(-1)}</span>
    {/each}
  </div>
{/if}

<style>
  .item-list {
    position: relative;
    overflow: hidden;
    border-radius: var(--rich-radius-card, .875rem);
    background: var(--rich-surface-solid, rgb(var(--color-surface)));
    box-shadow: var(--rich-shadow-surface, var(--shadow-surface));
    outline: none;
  }
  /* A board is columns of cards on the page, not one surface: each column carries its own fill. */
  .item-list.is-reading { overflow: visible; background: none; box-shadow: none; border-radius: 0; max-width: 46rem; }
  .item-group-title { margin: 1.25rem 0 .125rem; color: var(--rich-text-secondary, rgb(var(--color-secondary))); font-size: .875rem; font-weight: 600; }
  .item-group-title:empty { display: none; }
  .item-list.is-board { overflow: visible; background: none; box-shadow: none; border-radius: 0; container-type: inline-size; }
  .board { overflow-x: auto; overscroll-behavior-x: contain; padding-bottom: .25rem; scroll-padding-inline: .25rem; }
  .board-lane { width: max-content; min-width: 100%; }
  .board-lane + .board-lane { margin-top: 1rem; }
  .board-lane-head { position: sticky; left: 0; width: min(100cqw, 100%); }
  .board-lane-head :global(.board-lane-toggle) {
    min-height: 44px; display: flex; align-items: center; gap: .5rem; padding: 0 .5rem 0 .25rem; border: 0; background: none;
    color: var(--rich-text, rgb(var(--color-foreground))); font: inherit; text-align: left; cursor: pointer;
  }
  .board-lane-head :global(.board-lane-toggle .item-group-chevron) { flex: none; color: var(--rich-muted, rgb(var(--color-muted))); transition: transform 120ms; }
  .board-lane-head :global(.board-lane-toggle[aria-expanded='false'] .item-group-chevron) { transform: rotate(-90deg); }
  .board-lane-head :global(.board-lane-toggle:focus-visible) { outline: 2px solid var(--rich-accent, rgb(var(--color-accent))); outline-offset: -2px; border-radius: .5rem; }
  .board-columns { display: flex; align-items: stretch; gap: .625rem; }
  .board-column {
    flex: none; width: 18rem; display: flex; flex-direction: column; gap: .25rem; padding: .25rem; border-radius: .875rem;
    background: color-mix(in srgb, var(--rich-text, rgb(var(--color-foreground))) 5%, var(--rich-surface-solid, rgb(var(--color-surface))));
    transition: background-color 120ms ease-out, box-shadow 120ms ease-out;
  }
  .board-column-head { display: flex; align-items: center; gap: .5rem; min-height: 2.25rem; padding: 0 .5rem; }
  .board-cards { display: flex; flex-direction: column; gap: .375rem; flex: 1; min-height: 3rem; }
  .board-column :global(.item-row-shell) {
    border-top: 0; border-radius: .625rem; background: var(--rich-surface-solid, rgb(var(--color-surface)));
  }
  .board-column:global([data-drop-active]):not(:has(:global([data-item-dragging]))) {
    background: color-mix(in srgb, var(--rich-accent, rgb(var(--color-accent))) 9%, transparent);
    box-shadow: inset 0 0 0 2px var(--rich-accent, rgb(var(--color-accent)));
  }
  @media (max-width: 767px) {
    .board { scroll-snap-type: x mandatory; }
    .board-column { width: 85cqw; scroll-snap-align: start; }
  }
  @media (prefers-reduced-motion: reduce) { .board-column { transition: none; } }
  .item-group + .item-group { border-top: 1px solid var(--rich-line, rgb(var(--color-separator))); }
  .item-group-head {
    display: flex; align-items: center; gap: .25rem; min-height: 44px; padding: 0 .5rem 0 .25rem;
    border-bottom: 1px solid var(--rich-line, rgb(var(--color-separator)));
    background: color-mix(in srgb, var(--rich-text, rgb(var(--color-foreground))) 3%, var(--rich-surface-solid, rgb(var(--color-surface))));
  }
  .item-group-head :global(.item-group-toggle) {
    flex: 1; min-width: 0; min-height: 44px; display: flex; align-items: center; gap: .5rem; padding: 0 .5rem;
    border: 0; background: none; color: var(--rich-text, rgb(var(--color-foreground))); font: inherit; text-align: left; cursor: pointer;
  }
  .item-group-head :global(.item-group-toggle .item-group-chevron) { flex: none; color: var(--rich-muted, rgb(var(--color-muted))); transition: transform 120ms; }
  .item-group-head :global(.item-group-toggle[aria-expanded='false'] .item-group-chevron) { transform: rotate(-90deg); }
  .item-group-choices { display: flex; flex-wrap: wrap; gap: .5rem; }
  @media (pointer: coarse) { .item-group-head :global(.item-group-page) { min-height: 44px; } }
  /* Touch-size buttons fill the row: keep them apart from those of the next group. */
  @media (pointer: coarse) and (min-width: 768px) { .item-group-choices { padding-block: .25rem; } }
  @media (max-width: 767px) {
    /* The name, what the group says and its buttons each take a line, so none of them is cut. */
    .item-group-head { flex-wrap: wrap; }
    .item-group-head.has-menu { touch-action: pan-y; }
    .item-group-choices { order: 1; flex: 1 0 100%; padding: 0 .5rem .625rem 1.75rem; }
    .item-group-head.has-facts :global(.item-group-toggle) { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; row-gap: 0; padding-block: .375rem; }
    .item-group-head.has-facts .item-group-facts { grid-area: 2 / 2 / auto / -1; white-space: normal; }
    .item-group-head.has-facts .item-group-count { grid-area: 1 / 3; }
  }
  .item-group-name { font-size: .875rem; font-weight: 650; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .item-group-facts { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--rich-muted, rgb(var(--color-muted))); font-size: .8125rem; }
  .item-group-count {
    margin-left: auto; flex: none; min-width: 1.5rem; padding: 0 .4rem; border-radius: 999px; text-align: center;
    font-size: .75rem; font-weight: 650; font-variant-numeric: tabular-nums; color: var(--rich-muted, rgb(var(--color-muted)));
    background: color-mix(in srgb, var(--rich-text, rgb(var(--color-foreground))) 7%, transparent);
  }
  .item-group-head :global(.item-group-select) {
    flex: none; min-height: 44px; padding: 0 .5rem; border: 0; background: none; cursor: pointer;
    color: var(--rich-accent, rgb(var(--color-accent))); font: inherit; font-size: .8125rem; font-weight: 550;
  }
  .item-group-head :global(:is(.item-group-toggle, .item-group-select):focus-visible) { outline: 2px solid var(--rich-accent, rgb(var(--color-accent))); outline-offset: -2px; border-radius: .5rem; }
  .item-group { transition: background-color 120ms ease-out, box-shadow 120ms ease-out; }
  /* Another group or list under a dragged row; its own place shows the insertion line instead. */
  .item-group:global([data-drop-active]):not(:has(:global([data-item-dragging]))),
  .item-list:global([data-drop-active]):not(:has(.item-group)):not(:has(:global([data-item-dragging]))) {
    background: color-mix(in srgb, var(--rich-accent, rgb(var(--color-accent))) 9%, transparent);
    box-shadow: inset 0 0 0 2px var(--rich-accent, rgb(var(--color-accent)));
  }
  .item-list:global([data-drop-active]):has(.item-group):not(:has(:global([data-item-dragging]))) { box-shadow: var(--rich-shadow-surface, var(--shadow-surface)), inset 0 0 0 2px var(--rich-accent, rgb(var(--color-accent))); }
  .item-drop-bar {
    position: fixed; left: 50%; bottom: max(1rem, var(--app-safe-area-bottom, 0px)); z-index: 2147482999; transform: translateX(-50%);
    display: flex; flex-wrap: wrap; justify-content: center; gap: .5rem; width: max-content; max-width: calc(100vw - 2rem); padding: .5rem;
    border-radius: 1.25rem; background: rgb(var(--color-elevated, var(--color-surface))); color: rgb(var(--color-foreground));
    border: 1px solid rgb(var(--color-separator)); box-shadow: var(--shadow-overlay);
    animation: item-drop-bar-in 180ms cubic-bezier(.2, .8, .2, 1);
  }
  .item-drop-bar.top { bottom: auto; top: max(1rem, env(safe-area-inset-top)); }
  .item-drop-target {
    display: inline-flex; align-items: center; gap: .375rem; min-height: 44px; padding: 0 .75rem; border-radius: 999px;
    font-size: .875rem; font-weight: 600; white-space: nowrap;
    background: color-mix(in srgb, rgb(var(--color-foreground)) 6%, transparent);
    transition: background-color 120ms ease-out, color 120ms ease-out, transform 120ms ease-out;
  }
  .item-drop-target:global([data-drop-active]) { background: rgb(var(--color-accent)); color: rgb(var(--color-on-accent)); transform: scale(1.05); }
  .item-drop-detail { font-weight: 450; opacity: .75; font-variant-numeric: tabular-nums; }
  @keyframes item-drop-bar-in { from { opacity: 0; transform: translate(-50%, .5rem); } }
  @media (prefers-reduced-motion: reduce) {
    .item-drop-bar { animation: none; }
    .item-group, .item-drop-target { transition: none; }
    .item-drop-target:global([data-drop-active]) { transform: none; }
  }
  .item-drop-line { position: absolute; left: .5rem; right: .5rem; height: 2px; margin-top: -1px; border-radius: 2px; background: var(--rich-accent, rgb(var(--color-accent))); pointer-events: none; }
  .item-keys {
    display: none; flex-wrap: wrap; gap: .25rem .875rem; margin-top: .5rem;
    color: var(--rich-muted, rgb(var(--color-muted))); font-size: .75rem;
  }
  .item-keys span { display: inline-flex; align-items: center; gap: .2rem; }
  .item-keys kbd {
    min-width: 1.25rem; padding: 0 .3rem; border-radius: .3rem; text-align: center; font: inherit; font-weight: 600;
    background: color-mix(in srgb, var(--rich-text, rgb(var(--color-foreground))) 8%, transparent);
  }
  @media (hover: hover) and (pointer: fine) { .item-keys { display: flex; } }
</style>
