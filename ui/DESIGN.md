# Cognis UI vocabulary

Read this before changing a screen. Compose from `src/lib/components/ui`;
fix inconsistency in touched code without restyling unrelated screens.

## Design direction

Cognis follows the Apple Human Interface Guidelines (iOS first, macOS second) as the
reference for components, spacing, typography, motion, materials and interaction
patterns. When two choices are equal, pick the one a good iPhone app would make.

- Calm, content-first and native-feeling. The content is the interface; chrome
  recedes. No heavy shadows, no gradients on controls, no skeuomorphism (raised
  keys, bevels, glows).
- Typography: the system font stack and a Dynamic-Type-like scale (see Scales and
  tokens). Respect text-size preferences; reflow instead of shrinking.
- Materials and depth: hairlines and translucent fills over drop shadows. Use blur
  and elevation only to show layers (a sheet over a page), never to decorate.
- Motion: short, purposeful, interruptible; a pressed control dims, it does not move.
  Honour reduced motion.
- Patterns: bottom sheets and popovers as on iOS, swipe actions on rows, large touch
  targets (44 pt), safe areas, light and dark following the system appearance.
- Where a Cognis pattern deviates from the HIG, say so in this file and give the
  reason (a deviation without a written reason is a bug). Deviations today: the
  gray button's label is the foreground colour, not the tint, because the accent of
  some themes does not reach 4.5:1 on a neutral fill; the destructive label is the
  system red moved towards black or white to reach 4.5:1; the primary of the default
  theme is the brand jade.

## Components

- `Button`: every button; see [Buttons](#buttons). `variant="link"` with
  `size="inline"` opens detail from a row, legend or list item. `Input`: labelled input.
- `AccessibleTabs`: page views, keyboard navigation and sticky navigation.
  `SegmentedControl`: related choices within one view.
- `Card`: grouped surface. `Panel`: titled data section built on Card, with
  accessible region name and an optional actions snippet.
- `Stat`: headline value, one baseline, optional click target and semantic tone.
- `Badge` / `StatusBadge`: compact state, not decoration.
- `DataTable`: lookup, numeric comparison, sorting and row actions.
- `ConfirmDialog`, `BlockingDialog`, `Sheet`, `Popover`, `Tooltip`:
  confirmation, blocking decisions, detail and contextual help.

Keep Usage's Forecast, Work ranking, grouped limits, request log, client
grouping and service drill-down. Extend their current owners, not older local
screen variants. Select, textarea and reusable loading/empty primitives are not
currently in this vocabulary. If a primitive is missing, add it here once,
with keyboard, focus, disabled, light/dark and narrow-screen states.

## Buttons

Cognis buttons are the iOS/macOS system button styles (Apple HIG, Buttons): flat, no
border, no shadow, no gradient. One design serves the whole app, Rich documents
included. `Button` (`components/ui/Button.svelte`) is its only owner: it applies
`button-styles.css` and takes every colour and the radius from `button-tokens.css`.
Never paint a button locally: no `box-shadow`, gradient, border or fill of your own,
and no raw `<button>` styled by hand. If a variant is missing, add it to `Button` once.

### Which variant

| Variant | HIG style | Look | Use it for |
|---|---|---|---|
| `primary` | filled | flat fill in the theme accent, label on accent | the one action that finishes the task: Save, Done, Send, Confirm |
| `secondary` | gray | translucent neutral fill, foreground label | every other action people take on purpose: Snooze, Edit, Cancel |
| `secondary` + `size="icon-mobile"` | gray | the same, 44 pt square | a lone icon-only action: a sheet's ⋯, the header's menu or search |
| `ghost` | plain | text or icon only, no fill | quiet and repeated actions: toolbar icons, row actions, Close, Dismiss |
| `danger` | gray, destructive role | gray fill, label and icon in red | Delete, Remove, Stop, Deny, wherever the action is not yet confirmed |
| `danger-solid` | filled, destructive role | flat red fill | only the button that confirms a deletion inside its dialog |
| `link` | plain | inline text | opens detail from a row, legend or list item |

Chips, segmented controls (`SegmentedControl`), tabs, links and menu items stay flat.
They choose or navigate; they do not act, so they are not buttons.

Links: a link whose resolved origin differs from the Cognis origin (`mailto:` and `tel:`
included) shows the standard external-link icon, the box with an arrow to the upper right
(Lucide `external-link`, SF Symbols `arrow.up.forward.square`), never a plain ↗. It sits
inline after the link text at about 0.75em and 60% opacity without its own underline; on a
card or tile whose whole surface is the link it sits next to the source line, never over the
image. It carries "(opens external site)" for screen readers, localised. The indicator is
automatic: use `ExternalLinkMark` or `isExternalUrl` (`lib/external-link.ts`) in components and
leave Markdown to the renderer. Authors and agents never add icons themselves. In-app paths,
document links and Cognis link chips stay unmarked.

States: hover (pointer only) strengthens the fill a step; pressed dims the button to
about 72% opacity and nothing moves; disabled is dimmed and inert; the chosen option
of a decision is a tint of the primary colour with a check mark. Radius is 11 px.
On a touch screen every button is at least 44 pt tall.

Rules:

- One `primary` per surface or button group. Two equal calls to action are two
  `secondary` buttons, or a primary and a secondary.
- Rare or destructive actions go behind ⋯ when they would crowd the row. In a
  sheet row at 390px show at most about four actions; the rest move to ⋯, and
  Delete or Discard always does. Do not wrap a row of equal buttons.
- Destructive is a red label on a gray button, never a filled red button, except the
  confirming button of a delete dialog (`ConfirmDialog` does this for you).
- Use icon + label for the primary of a sheet or card. Use label only in a tight
  row of secondary buttons. Use an icon only when it is a universally understood
  glyph (⋯, ×, a trash can, a pencil) and give the button an `aria-label` and a
  tooltip. No decorative or default icons: an icon appears because it means
  something that the label does not.
- Repeated actions (one per table row or list item) use `ghost`, so a column of
  fills does not shout. A gray icon-only button is a one-off.
- Body-size label, weight 500. Do not use a larger size to make a button important;
  that is what `primary` is for.

Do / don't:

- Do: a sheet with `Done` (primary), `Snooze` `Delegate` `Edit` (secondary) and ⋯
  (secondary, 44 pt) holding `Drop`. Don't: five equal buttons that wrap onto two
  lines, or a red filled `Drop` next to a primary `Done`.
- Do: a dialog with `Cancel` (secondary) and `Save` (primary). Don't: two
  primaries, or a ghost `Save` that reads as less important than `Cancel`.
- Do: a toolbar of several icons as ghost buttons with a tooltip each. Don't: give
  each of them a fill.
- Don't add a shadow, border or gradient to a button to make it "pop".
- Do: window headers (every window kind, and the chat header actions inside them) use plain glyph
  buttons (`variant="ghost" size="glyph"`): no border or fill at rest, a 17 px glyph, a quiet tint on
  hover and a dim on press, and an invisible 44 × 44 hit area. Only the common actions are visible
  (find, details, ⋯, minimise, close); rare ones (Keep in Dock, comments, full page, layout) go in
  the one ⋯ menu, and find joins them when the window is narrow. Close turns destructive on hover only.
  Don't: bordered or tinted square buttons for window chrome.
- Do: in a row (Needs you, notices, attention, item rows, any list row), the actions come first, left
  to right, and the dismiss or close × is always the last control, pinned to the right edge with a
  44 pt hit area. Rows carry different numbers of actions, so the × must not move with them.
  Don't: a × before the row's action buttons.

### Tokens and colour

`button-tokens.css` owns the look: `--button-primary-bg` / `--button-primary-fg`
(filled), `--button-gray-bg`, `--button-gray-bg-hover`, `--button-gray-fg` (gray),
`--button-destructive-fg`, `--button-destructive-solid-bg`, `--button-hover-tint`,
`--button-pressed-opacity`, `--button-radius` and `--button-press-ms`. Components set
none of these; they choose a variant.

The filled fill is the theme's own accent (`--color-accent`, label
`--color-on-accent`), so each family keeps its identity: Paper's salmon, Gruvbox's
palette accent. The default family (Porcelain) is the exception that makes Cognis
recognisable: its primary is the brand jade (`--brand-jade` `36 138 120`, the base
colour of the logo gradient) with a white label, darkened 20% in light and 14% in
dark so the label keeps 4.5:1. That override lives in `button-tokens.css` only; the
global accent stays as the theme defines it. Every family's primary label must keep
4.5:1, and the destructive label (the danger colour moved towards black in light,
white in dark) 4.5:1 on the gray fill, in light and dark and on hover. Measure the
rendered labels when you add a theme or change an accent; do not estimate them.

### Print and PDF

Printed and PDF output is flat and outlined: no fill, no shadow (`@media print` in
`button-styles.css`, and the static HTML and PDF renderers).

### Rich documents

A Rich action button is this `Button`, not a second style. The document's
author chooses what the button says and which options belong together, never how
it looks:

- `label` names the action by its result ("Write the draft now"). `icon` is optional
  and shown only when the author gives one; a chat action and a star rating add the
  glyph that names them. Do not add an icon to look finished.
- A bare `action` block is the document's primary (filled). Several bare actions in
  a row read as one set of options: give them a `group`, so none claims to be the
  primary.
- `group` marks alternatives of one decision. Its options are gray; once one runs it
  is tinted with a check and marked **Chosen**, and the others are disabled.
- An `actions` panel and a form that opens in a dialog use gray buttons; the dialog's
  own submit is filled.
- Row actions in a table are small gray buttons; an icon-only row action is plain.
  Outcome, run and choice lines sit under the button, never inside it. A run of an
  older revision of the document is history: a failure shows nothing, a success one
  quiet "Last done" line.

## Scales and tokens

`src/lib/theme/tokens.css`, `src/app.css` and `tailwind.config.ts` own the
scales. Use semantic aliases, not raw colours or arbitrary pixel font sizes.

- Type: `text-xs` (0.75rem), `text-sm` (0.875rem), `text-base` (1rem),
  `text-lg` (1.125rem), `text-xl` (1.25rem), `text-2xl` (1.5rem).
  Use tabular figures for quantities; monospace for identifiers.
- Spacing: quarter-rem steps; prefer 1, 2, 3, 4, 5, 6 and 8 (0.25–2rem).
  Reflow rather than reducing type on narrow screens.
- Radius: keep the primitive's radius. Card, Panel and Stat share the Card
  surface; controls use their shared control radius; Badge is full.
  Do not add a local border, radius, shadow or card/pill recipe.
- Colour: `foreground`, `secondary`, `muted`, `canvas`, `surface`, `raised`,
  `inset`, `separator`, `control-border`, `accent` and semantic `success`,
  `warning`, `danger`, `info` and their subtle/border pairs.
  Use chart-series tokens for categories, not status colours.
- Rich charts: series colours come from `rich-chart-colors.ts`, derived from the
  active theme and skin (accent, danger, warning, surface), never fixed hex. A
  series name hashes to one palette slot, so it keeps its colour in every chart
  of a document, whatever the other series, order or isolation. The legend
  isolates on click (Cmd/Ctrl-click or long-press adds), becomes a sortable
  table for many series and collapses on narrow charts; the tooltip uses the
  popover surface.

Document TOCs share `src/lib/theme/document-toc.css`: indentation belongs to
the label, while hover, current-location and focus span the full row. Keep
coarse-pointer rows at least 44px tall. Paper uses quieter neutral row fills;
Classic retains compact app controls. Rich readers map their own palette into
the shared row tokens.

Exception: a document in a dashboard workspace window has no capsule of its own. The same controls
(`components/document/DocumentControls.svelte`) render in the window's title bar between the window
title and its panel toggle, which also shows and hides the document's sidebar; the window supplies the
one close button. Documents opt in with `hostable` on `DocumentToolbar`.

Every full document view (Rich in chat fullscreen, Library, windows, standalone and
shared pages; Markdown, text, image, PDF and other files) uses
`components/document/DocumentToolbar.svelte`: one floating capsule, never a full-width
bar. The contents toggle is on the left and opens its panel from the left; comments
(with the open count), listen, ⋯ and close are on the right, all in the shared
`document-icon-action` size. The capsule is translucent and blurred, like a browser
toolbar, with no backing band; the sticky page bar uses the same surface. The title
stays out until the document's own title has scrolled away (files with no title show
their name from the start); it opens the contents as a dropdown (a "Top" entry, then
the sections), and scrolls to the top when the document has no contents. At every
width the capsule hides while reading down and returns on scrolling up, at the top and
end, on focus and while a menu or the contents list is open. It publishes
`--doc-toolbar-offset` and `--doc-toolbar-clearance` on its scope for anchors and
sticky page bars. A capsule has one contents toggle: none while the contents are open
as a side column (which has its own), and no capsule at all when it would hold nothing
(a static export). The inline chat card keeps its own compact header and does not use it.

The Rich viewer's variant (`flat`): at rest the toolbar is a full-width control row, with the document's
icon as a rounded tile left of its title (one title line tall, centred on the first line, a long title wraps
beside it) and the page tabs below; scrolling turns it into the capsule above, which takes over the icon and
title. At every width the tabs scroll away with the header and the pages move into the title menu (each with
its tab icon; "Top" ends with an arrow); there is no docked second row. On a phone Chat moves into ⋯ and the
Contents toggle gives way to the title. Switching a page (tabs, menu, link, Back) scrolls the reader's own
scroller to the top, instantly with reduced motion, and focuses the new page's heading. A document's `viewer_identity.accent` drives
only the header wash (full-bleed, from the very top edge, fading into the page), the active tab, eyebrows,
links, buttons and focus rings, never the page or card surfaces.

Rich labels and cards (every presentation and export): labels (metric, section eyebrow, key/value, table header)
are sentence case, 14px (`--rich-fs-label`, `max(.875rem, 14px)`: the app's root is 14px), weight 550, in
the secondary text colour, with no tracking and no `text-transform`; the accent is not a label colour. Eyebrows
keep the accent and their uppercase. Monospace is for code and identifiers, never for `th`, badges or labels.
Page tabs are pills (selected: raised surface, accent ink). A metric is a surface card with `--shadow-surface`
and no border. Its tone tints the icon or, without an icon, a dot before the label.
Its value is sized against the card (`cqi`), never wraps, and
a trailing unit is a smaller suffix. Dashboard blocks sit 28px apart on the canvas, section titles are 21px
semibold and tables, charts and cards are borderless surfaces. Take every colour, shadow and radius from the
palette tokens: `--shadow-surface` (the soft card elevation) is defined for each family and mode, and Paper's flat
`--shadow-card: none` does not apply to it. Static exports keep their own light/dark handling.

The Details toggle (`DocumentDetailsToggle`, exported from `components/document`) is an info icon immediately
left of close. It is always visible on a desktop (the sidebar has no collapse button of its own then); on a phone it is in the resting header and in the capsule
only while the data is stale (amber badge) or failed (red badge), where a press opens Live status; otherwise
Details is one plain ⋯ entry. Freshness has no dot or text of its own: it lives in Details → Live status.
A host that draws the toolbar's actions itself (a window title bar) renders this one control (`open`,
`onToggle`, `badge`) and sets `detailsInHost` on the document so it does not draw a second.

Contents and Details open collapsed at every width; only a deliberate toggle is remembered
(`components/document/panel-preferences.ts`, never the default). On a phone the Details sidebar is a full-screen sheet above the toolbar and capsule (own header and close,
focus moves in and returns, nothing scrolls behind it). A full-screen reader owns its colours under the system
bars: the status bar takes the header wash's colour, the area under the browser toolbar its surface, both
released on close, and its content is padded by the safe-area insets. It does not rubber-band, because that would
bare its surface between the status bar and a coloured header.

Presentation follows the content kind and is decided once, by `readerPresentation` in `$lib/library`: Rich
deliverables (dashboards, reports, pulses, apps) open edge to edge at every width (no inset, frame or backdrop;
the content column keeps its readable width), prose (Markdown, plain, HTML) opens in a modal of reading width,
and images, JSON, code, audio, video, PDF and other files in a large modal. Dashboard workspace windows and the
inline chat card are unchanged.

## Content that does not fit the dashboard

On the dashboard home and project dashboards, text and controls that do not fit horizontally scroll
sideways instead of ending in an ellipsis. Put `use:hscroll` (`$lib/dashboard/hscroll`) on the element
that clips and keep its lines on one line (`whitespace-nowrap`), not `truncate`. The scrollbar is
hidden, a soft fade on each edge with more content beyond it is the only affordance, and the action
keeps it current. Touch, trackpad and shift+wheel scroll it, a vertical gesture still scrolls the
page, and a focused control scrolls into view clear of the fade. A row keeps its actions outside the
scroller (they stay in view); a group of actions wider than the row is a scroller of its own. Write
the behaviour once, in `hscroll.ts` and `hscroll.css`; never copy it into a component.

Truncation stays where a label sits in a fixed tile or a floating surface: tile captions (agents,
apps), window title bars, the dock's drag preview, menus and popover lists.

## Recent documents on the dashboard

One card, two segments (`SegmentedControl`): Updated (documents and files created or changed lately by the person or their agents, the Library's newest-updated listing, so it is the same on every device) and Opened (what this device opened, `recent-items.ts`). Rows are the Starred rows: icon, title, one muted line ("Updated 10 min. ago · by Atlas", "Opened 40 min. ago · Rich document"), and they open like every other dashboard element (`data-workspace-launch`: a window on a desktop or tablet, a page of the dashboard's context on a phone). Six rows at most; "Show more in Library" leaves for the Library sorted by updated. Only what the reader can display is listed, decided by `canDisplayResource` in `library.ts` (the rule `ResourceReader` renders by), never by a list in the dashboard. Every way of showing a document records it as opened (page navigation, window, `ResourceModal`, a chat card's full view, an attachment preview).

## App updates

A new build applies by itself only when nobody is interrupted (`stores/pwa.ts`): at a start, after a long absence, or on an idle dashboard. Open windows, a saved draft and a search never hold it back, since a reload brings them back; text that only the page has, a sheet and a recording do. One that has waited ten minutes is offered as a small capsule, "Update ready · Reload" (`UpdateOffer`), just above the dock and the composer, so it covers scrolling content and no control. It is never a banner or a dialog. Reload works whatever is open and returns to the same place; only text that would be lost asks once more. × puts it away for four hours.

## Returning to the dashboard, notices and swipes

Coming back to the dashboard paints at once from its last picture (`$lib/dashboard/snapshot`: memory
plus `sessionStorage`, one entry per account and section) and revalidates in the background; there are
no skeletons on a return. A cold load shows its sections together (`trackInitialLoad`, at most 1.5 s).
A list that sorts by activity takes a new order through `createStableList` (`stable-order.ts`): the
first order is the snapshot's, a later one waits 1.5 s and is taken only while nobody hovers, touches
or focuses the list (or when it is off screen), and moves with FLIP, never as a jump.

A notice is dismissed by the person, not by the page: × (44 px), a left swipe, or the agent tool
`dashboard_notices`. The choice is stored in the person's preferences (`display.dismissed_notices`,
key `<kind>:<id>`), holds on every device and returns only when the notice gets worse or ends and
comes back (`$lib/dashboard/notices`, mirrored in `cognis/api/dashboard_issues.py`). Always follow a
dismissal or snooze with an Undo bar (`addUndoBar`).

Dashboard rows swipe on a phone with the item framework's gesture layer (`items/row-swipe.ts`, drawn by
`SwipeRow`): right is the primary action, left the secondary one, a long press or the context-menu key
opens the row's menu (`RowMenuSheet`). Cancel is never a direct swipe; it asks first. A row with
sideways-scrolling text swipes from its non-scrolling part (`[data-hscroll='none']` leaves the drag to the row).

Sheets drag down to dismiss, as on iOS (`Sheet`, `gestures/sheet-drag.ts`): from the grabber, header or footer, or from content scrolled to its top; past a quarter of the height or on a flick it closes, else it springs back, and a sheet that cannot be dismissed cannot be dragged. Pushed pages (a chat or document opened from the dashboard, task and app pages) swipe back from the left screen edge (`gestures/edge-back.ts`, within 20 px of the edge, past a third of the width or on a flick); the standalone app has no system back swipe, and the edge is the only zone this gesture takes.

## Window switcher

Ctrl+Tab steps through the open dashboard windows while Ctrl is held and opens the selection on release, as the
system switchers do; Ctrl+` does the same where a browser keeps Ctrl+Tab for its tabs. It shares no key with the
system's own switchers. The order is recency, minimized windows last, and stays fixed while the switcher is open.
A press shorter than 90 ms switches without showing anything. The panel has three fixed parts, so stepping never
moves it: a still preview of the selected window, the windows as their dock tiles with one sliding selection, and the
title with a line for kind, agent and state. The preview is a scaled copy of the window's visible part
(`window-preview.ts`); a window whose content is not loaded shows its tile enlarged. Esc cancels and Down goes to the
dock.

## Phone dock

Away from the dashboard, a home icon (`house`, 22 px, secondary colour, no label, 44 px hit area, named Dashboard) sits in the bar's fixed right-hand controls next to the chevrons and goes back to the dashboard of the dock's scope, the project's inside a project; on that dashboard it is not shown, so the scroller takes the whole width left of the controls. Tapping the item that is on screen goes back as well, as a tab bar's tap on the current tab goes to its root. A tap on a tile shows no label or tooltip: it opens the item, and the tile's own label is under it. A long press on a slot offers the one action that applies, with Open: Close for an open item (it only leaves the open set; closing the page on screen also goes back to the dashboard) or Unpin for a pinned chat. The bar draws no slots until the agents and apps it needs are loaded, so a cold start never shows placeholder letters. A notification tap is a router navigation in the page's own context (the dashboard's when the person is there, the Chat app's otherwise), never a reload.

On a phone the bottom bar is the dock, in place of a tab bar, in the dashboard's context only: the dashboard (main and a project's) and the pages opened from it, which have a dashboard return target (`PhoneDockBar`, mounted once in the app layout and shown from `isDashboardContext`). The Chat app (☰ → Chat) and the other areas reached from the menu have no bar and no tab bar; the five areas stay in the ☰ menu. On a phone, whatever a page of that context opens as an item page keeps that context (`recordDocumentReturn`): a tap or swipe on the bar, a tile in its drawer, a link or link card in the page, a search result. Switching between open items never lands in the Chat app, and what a dashboard chat links opens as an open item too, except a child conversation (an agent's managed conversation or sub-session) reached from its parent's page: that is a step inside the parent's item, which stays the highlighted tile, and its back (header ← and Parent conversation) returns to the parent with nothing left behind (`leaveChildConversation`). A child opened on its own (Work, Needs you, a notification, search) is an open item; its back also returns to the parent and closes it. In a desktop window, drilling into a child stays inside that window (the surface's session navigation). Its first job is switching between what is open, its second launching the rest. It is the desktop dock's own model and tiles (`WorkspaceDock`, `variant="bar"`), published by the dashboard (`phone-dock.ts`): a full-width translucent bar, a hairline above, tiles above the home-indicator inset, and the desktop dock's two groups. The main assistant's avatar leads the bar, whether or not its chat is open, also on a phone that opened straight into a page; it leads the desktop dock the same way. Then the other agents whose main chat is open, as round avatars, most recently used first; an open main chat is always its agent's avatar, whether or not the agent is pinned or listed in the drawer (the window records `mainChat`), and an agent's avatar shows the state (running, waiting, failed, unread) of that main chat only, never of the agent's other chats; a quiet separator, shown only when both groups have items; then the windows: every pinned chat first (in pin order, each with a small pin glyph at the tile's top corner), then the other open items (topic chats, managed conversations, tasks, documents, apps with the app's icon) by recency. A newly opened topic chat therefore lands next to the other chat tiles, never among the avatars. None is capped: the row scrolls sideways (`HScrollFrame`, edge chevrons), each slot 64 px wide with a label under it, and the page on screen is highlighted and scrolled into view. There are no stacks in the bar and no swipe to switch, because a sideways drag scrolls. A small double up-chevron pinned to the right edge, outside the scroller (44 px, no label), is not a slot, and neither is the home icon beside it. The bar's own `touch-action: pan-x` leaves the sideways pan to the row and gives every vertical drag to the drawer: a swipe up pulls it up with the finger. The drawer is the launcher only: a New chat button (the quick composer, in the project when the dock is a project's) and the same dock as rows, one per section (Agents, Apps, Projects), each a scroller with its edge chevrons that lists every item of its kind: a row already scrolls, so the drawer has no stacks and no More. It follows the finger both ways and snaps open or closed by distance and speed; the chevrons turn down while it is open and close it, and a tap on the dimmed page does too. A tile opens its page and closes the drawer. The bar hides while the keyboard is open. An agent's main chat is always its round avatar with the agent's name, an app's document is the app's icon and name and opens at the app's own address (a page, with the bar under it, never a modal over the dashboard). Inside a project, and on the items opened from it, the bar and drawer are the project's dock with the project's own open items (`phoneProjectDock`, the project's workspace storage key), as on a desktop project dashboard; anywhere else they are the main dashboard's.

The open items are one list per account and dock scope (the main dashboard, each project), the same on every device; only layout is per device (window geometry, stacking and minimized state on a desktop or iPad, the bar's scroll on a phone). An item opened on another device arrives on a desktop as a minimized window in the dock and never covers the person's work; showing it places it like a window that opens now. On a phone it takes its place in the bar by recency. A close on any device closes it everywhere. Every entry point that opens an item adds it (a tile, the drawer, Recent, a notification, a link), also while the item's own read still fails. The server owns the list (`open-items.ts`, `/api/v1/user-preferences/dock-open-items`); the device sends one change at a time and reads the list again on `dock_open_items_changed` and after a reconnect.

A document or app page in that context is a page above the bar, never a modal over it. A Rich reader's full view (an app, a report, a dashboard) ends at the bar's top edge, sits under the bar's drawer and does not hide the bar (`dockInset`); the app's own header, tabs and colour stay. A file's reader gets the × as well. That × is the bar's Close; Back and the home icon keep the item open. The page names its open item with the document's title and icon, and an app's document shows as the app.

A phone never writes window geometry: it lays out no windows, so the saved workspace it shares with larger screens keeps the sizes and presets they gave each window (`WorkspaceManager` on a phone neither clamps nor reflows).

A dock stack (More agents, apps or projects) on the desktop dock fans its items out upward from the stack as a column of labelled pills (`DockFan`), each springing out in turn and collapsing back on close. A second press of the stack, Escape, a press outside or picking an item closes it; it stays inside the screen.

## Item lists: keys, selection, bulk bar, owner chip

Item lists (`components/items/`) follow Linear and Superhuman keys. On the focused list: `j`/`k` move,
`x` selects the row, `⇧j`/`⇧k` extend the selection, `e` done, `s` snooze, `t` today, `w` this week,
`a` ask, `d` start work (the start sheet; delegate when the list declares no work), `r` reply (the item
with its conversation), `⌥↑`/`⌥↓` reorder, `m` Move to…, `↵` detail, `n` new, `z` undo, Esc clears the selection.
With rows selected, `e`, `s`, `t` and `w` act on the selection. Edit lives in the row menu and the
detail, not on a key. The hint row lists only the keys the list offers, then the app's own shortcuts
and `?`. This is the `standard` profile of the one keymap (`src/lib/rich/keymap.ts`); components act on
its commands and never read raw keys. The reader can choose `vim` (Settings → Appearance, stored with
their preferences): it adds `h`/`l` (close/open the detail, collapse/expand a group), `gg`/`G`, `/`
(focus the page's filter), `V` (select a range) and `u` (undo) and takes no standard key away. Apps add
keys with `shortcuts`. `?` opens the shortcut sheet (a side sheet, a bottom sheet on a phone, 44 pt rows,
the app's keys first). The full table is in the Rich skill (`living-apps.md`), and the map in
`docs/specs/work-board-v2.md` §12; change all three together. No app takes the Cognis shortcuts
(⌘K, ⌘⇧K, ⌘F, Ctrl+Tab, Ctrl+`), not even with `override`.

**Moving rows.** Every move has a visible path: drag the row (touch: long press, then move; a long press
without moving opens the menu, so swipes and the menu keep working), **Move to…** in the row ⋯ and the
detail, or `m`. A drag lifts a copy of the row (shadow, 1.02 scale) while the row stays in place at 35 %;
the group under it gets an accent outline, its own group an insertion line; a bar at the bottom offers
the targets the list does not show (plan days, owners, other lists, empty lanes) as 44 pt pills; the
page scrolls near the edge. Esc or a release outside cancels. Reduced motion drops the scale and the
animations. The row shows at its new place at once, with the undo toast and `z`.

Selection: a long press on touch selects a row (instead of opening the menu) when the list has bulk
actions; while rows are selected a tap toggles a row, the leading circle shows the selection and rows do
not swipe. A grouped list offers **Select group** in each group header. The **bulk bar** floats at the
bottom of the list as a capsule: the count, the bulk actions, then × (clear) last at the right edge. Done is the one filled
button; drop is red text. At 390 px it shows at most four actions as 44 pt icon buttons (names for
assistive tech) and the rest in ⋯. Each action runs once per selected row with one undo for all of them.

The **owner chip** says who has an item now and who it waits on: `holder → waiting on`, the second part
only when it is someone else. A person is a round initials avatar, an agent a rounded square with the
agent glyph in the accent colour. Names are always written out, so neither colour nor shape carries
meaning alone. Text on the chip keeps at least 4.5:1 in both themes.

A row's dismiss × (its `drop` slot) is the last control of the row, after ⋯, pinned to the right edge,
44 pt.

**Detail and item page.** The detail's actions are one row: the primary first (filled), up to three
secondary actions of the same size, then ⋯ with the rest and the destructive one; under 480 px the
secondary ones show only their icon. The detail is a side sheet on a wide screen and a bottom sheet on a phone. An
app can give it sections (data blocks for the open item) and a page of its own. With a page, a wide
screen opens the page in place of the sheet (a full page in the document, ‹ Back returns to the same row
with focus on it), and a phone opens the detail at full height with **Open in full**. The agent
work on the item comes first under the actions, as a timeline (`WorkRuns`): earlier work is one line that
opens in place, the last one and any that runs or waits for the person is open with its progress, question,
outcome and follow-up field. **Open conversation** opens the mini chat for the details; nothing needs it.
Work reads In progress, Waiting for you, Finished (with "new" while unread), Failed or Stopped everywhere
(`workStatus`); Done is only the person's word for the item.

A movable row shows a grip on hover (pointer devices) to drag it; a line shows where it lands, within its
group. Touch moves rows with **Move to top** in the row menu. Group headers are 44 pt, show the value,
optional facts and the count, and collapse; the collapsed state is kept on the device.

**Board.** A list whose group declares `layout: "columns"` is a Kanban board: the groups sit side by side as
18 rem columns (the move targets first, empty ones included, each a drop zone for its value) of compact cards
on a subtle fill, with no border or shadow. The board scrolls sideways inside its block, and the drag scrolls it
near the edge; on a phone a column is 85 % of the width and snaps. A `lane_column` adds swimlanes: collapsible
44 pt headers (value, count, remembered like groups), each with every column. Move to…, `m` and the keyboard
work as in a list; a drop on a column does not reorder within it (`⌥↑`/`⌥↓` does).
A card is the item row at the column's width: the title wraps (three lines at most) beside the done control,
the small ⋯ sits at the top right (and the play control beside it when the row starts work), the note, source
line (one line, ellipsis), chips and verb buttons flow under the title, and the dismiss × is not drawn: Delete is
in ⋯, the context menu and Move to….

## One status vocabulary

`src/lib/status.ts` owns presentation; `StatusBadge` composes Badge.
Failed/error is red; degraded/partial/at-risk is amber; verified ready/completed
is green; running is blue. Unknown, stale, disabled and cancelled are neutral.
Observed start means **Outcome unknown**, not verified running or success.
Pair colour with text/icon. Keep data quality separate from freshness:
partial data remains visible even when stale. Missing evidence is an em dash
or Unknown, never zero or healthy. Numerical thresholds belong to the metric
owner; do not create another local status-to-colour dictionary.

## Copy and errors

State facts and offer actions. Say one fact once. Mark money with one short
Estimated label; show in-progress work separately from closed totals.
Keep useful forecasts and scope controls. Remove paragraphs that explain the
capture pipeline, defend the system, give negative guarantees, or repeat labels.
Put definitions in tooltips or documentation, not explanatory paragraphs.

Errors name the failed operation and safe reason, show a correlation/reference
ID when available, and offer a recovery action. Never display or log arbitrary
upstream bodies, SQL parameters, prompts, message/tool content or secrets.
Log bounded protocol metadata and normalized reasons under AGENTS.md rules.

`npm run lint:design` checks added production lines against the merge base
with `origin/main`; existing debt stays out. `DESIGN_LINT_BASE` selects an
explicit comparison base. Tests and synthetic fixtures are excluded.
The guard is deliberately a small heuristic, not a UI parser.
