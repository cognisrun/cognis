# Cognis UI vocabulary

Read this before changing a screen. Compose from `src/lib/components/ui`;
fix inconsistency in touched code without restyling unrelated screens.

## Components

- `Button`: actions, with existing variants and sizes. `variant="link"` with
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
released on close, and its content is padded by the safe-area insets.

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
apps, recently opened), window title bars, the dock's drag preview, menus and popover lists.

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
