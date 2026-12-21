# Custom block

Use `custom` only for a visualization or interaction that no Rich block
provides: a brew-ratio or loan calculator, a simulator with sliders, a bespoke
chart such as a sankey or a radial calendar, a small game or a guided picker.
Do not use it for anything an existing block does. Built-in blocks follow the
reader's theme, search, translation, accessibility, PDF, HTML and Markdown
exports; a custom block shows only its fallback there.

## Contract

```json
{
  "type": "custom",
  "title": "Brew-ratio planner",
  "source": "<style>…</style><div id=app></div><script>…</script>",
  "height": 520,
  "libraries": ["chartjs"],
  "data": {
    "stock": {"bind": "{{ data.state.grams }}"},
    "days": {"query": "SELECT day, sum(grams) AS grams FROM brews GROUP BY day ORDER BY day DESC LIMIT 14"}
  },
  "params": ["process"],
  "actions": ["log_brew"],
  "links": ["kofio.cz", "youtube.com"],
  "fallback": "**Brew-ratio planner.** Open the live document to plan and log a brew."
}
```

- `source` is an HTML fragment or document with inline CSS and JS, up to 64 KiB.
  For larger code publish one `text/html` artifact (up to 1 MiB) with
  `artifact_publish` and set `source_artifact` to its exact `art_` ID instead.
- Size: `height` (80–2000 CSS px, the frame then follows its content),
  `aspect_ratio` such as `"16:9"`, or `fill: true` when the block is the only
  block of a `pages` page and should use the viewport. Use one of them.
- `data`: named `bind`/`query` definitions over the document's `data_sources`,
  the same evaluator as other blocks. Results are capped at 1 MiB per block.
- `params`: declared document params the view may read and set. Custom `data`
  and `params` need declared `data_sources`.
- `actions`: declared document actions the view may run. File inputs are not
  available to custom views; use an action card for uploads.
- `links`: up to 16 lowercase host names (`kofio.cz`, not a URL) that
  `cognis.openLink` may open; each covers its subdomains, so `youtube.com` also
  covers `www.youtube.com`.
- `libraries`: `chartjs` (Chart.js 4, global `Chart`), `d3` (d3 7, global `d3`)
  and `three` (see below). Cognis serves only the declared libraries, with
  integrity checks.
- `assets`: images and fonts by reference, `{"logo": "art_…", "day_1": "art_…"}`.
  Publish each file with `artifact_publish` and name its exact revision; do
  not inline base64 into the source or pack images into sprites. PNG, JPEG,
  GIF, WebP, AVIF, SVG and WOFF2, recognized from the bytes. There is no limit
  on the number of assets or their size: one image per item across hundreds of
  items is fine. Names are identifiers. Like `data_sources`, every read is
  authorized for the authoring agent and conversation, so link readers see the
  assets whenever they see the document; a new revision keeps the references.
  Assets load on first use, so the view pays only for what it shows:
  `await cognis.asset('logo')` resolves to a `blob:` URL (`img.src = await
  cognis.asset('logo')`, or a CSS `url(…)` you set from script) and rejects an
  undeclared or unavailable asset with a readable message. Calls in the same
  task load together, and each asset loads once. Load a font before drawing
  text with it: `document.fonts.add(await new FontFace('brand', 'url(' +
  await cognis.asset('brand') + ')').load())`. Exports show the fallback,
  as for every custom block. In an app package, name a picture the package
   brings as `"assets": {"hero": "pkg:hero"}`; setup fills in the exact
  revision it saved.
- `fallback` (Markdown) and optional `media` image: what exports, channels and
  any viewer that cannot run the view show.
- At most eight custom blocks per document; prefer one.

Declare `libraries: ["three"]` for interactive 3D. `THREE` and
`THREE.OrbitControls` are ready before your `source` runs, with no imports or
network access. This rotating cube preserves vertical scrolling, caps pixel
density at 2, and stops animating offscreen, in a hidden tab or with reduced
motion. Use this fragment as `source` with `height: 240` and a text fallback.

```html
<canvas id="cube" aria-label="Rotating cube" style="display:block;width:100%;height:240px"></canvas>
<script>
(() => {
  const canvas = document.querySelector('#cube');
  const context = canvas.getContext('webgl2', { alpha: true, antialias: true });
  if (!context) { canvas.replaceWith('A 3D cube (WebGL2 unavailable).'); return; }
  const renderer = new THREE.WebGLRenderer({ canvas, context, alpha: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 100);
  camera.position.set(2, 1.5, 3);
  const orbit = new THREE.OrbitControls(camera, canvas);
  canvas.style.touchAction = 'pan-y'; // OrbitControls sets 'none' when connected.
  orbit.enableZoom = false; // Do not capture the scroll wheel.
  const cube = new THREE.Mesh(new THREE.BoxGeometry(), new THREE.MeshNormalMaterial());
  scene.add(cube);
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  let visible = false, frame = 0, last;
  const draw = () => { if (visible && !document.hidden) renderer.render(scene, camera); };
  orbit.addEventListener('change', draw); // Still let the reader orbit with reduced motion.
  function tick(time) {
    if (last !== undefined) cube.rotation.y += Math.min(time - last, 50) * 0.001;
    last = time;
    draw();
    frame = requestAnimationFrame(tick);
  }
  function sync() {
    cancelAnimationFrame(frame);
    last = undefined;
    draw();
    if (visible && !document.hidden && !reduced.matches) frame = requestAnimationFrame(tick);
  }
  new ResizeObserver(() => {
    renderer.setSize(canvas.clientWidth, canvas.clientHeight, false);
    camera.aspect = canvas.clientWidth / canvas.clientHeight;
    camera.updateProjectionMatrix();
    draw();
  }).observe(canvas);
  new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; sync(); }).observe(canvas);
  document.addEventListener('visibilitychange', sync);
  reduced.addEventListener('change', sync);
})();
</script>
```

## Recipe: a view that owns its timer

Use `step_timer` when the timer is a list of timed steps. When the timer is part
of a richer view (a dial you drag, a picture per stage, your own controls), the
view keeps the clock itself. Three rules make it behave like the native block:

- Derive the time from timestamps, never by counting ticks: store when the run
  started and how much it had run before the last pause, and compute
  `elapsed = before + (performance.now() - startedAt)` on each frame. Browsers
  throttle timers in hidden tabs, so counted ticks drift and a hidden tab
  comes back wrong.
- Draw with `requestAnimationFrame` only while running and visible; recompute
  once on `visibilitychange` so the clock is right the moment the page returns.
- Turn `keepAwake` on in the Start click and off on Pause, Reset and the end.
  `runAction` needs a click too, so record a finished run from a Save button,
  not automatically at the end.

```html
<p id="clock" style="font: 600 48px var(--cognis-font-sans)">0:00</p>
<button id="start">Start</button> <button id="reset">Reset</button>
<script>
(() => {
  const clock = document.querySelector('#clock');
  const start = document.querySelector('#start');
  let before = 0, startedAt = null, frame = 0;
  const elapsed = () => before + (startedAt === null ? 0 : performance.now() - startedAt);
  const draw = () => {
    const s = Math.floor(elapsed() / 1000);
    clock.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  };
  const tick = () => { draw(); frame = requestAnimationFrame(tick); };
  const awake = (on) => cognis.keepAwake?.(on).catch(() => {});
  start.onclick = () => {
    if (startedAt === null) { startedAt = performance.now(); tick(); start.textContent = 'Pause'; awake(true); }
    else { before = elapsed(); startedAt = null; cancelAnimationFrame(frame); draw(); start.textContent = 'Continue'; awake(false); }
  };
  document.querySelector('#reset').onclick = () => {
    before = 0; startedAt = null; cancelAnimationFrame(frame); draw(); start.textContent = 'Start'; awake(false);
  };
  document.addEventListener('visibilitychange', () => {
    cancelAnimationFrame(frame);
    if (startedAt !== null && !document.hidden) tick(); else draw();
  });
})();
</script>
```

## Sandbox

The source runs in an opaque-origin sandbox that blocks `fetch`, XHR,
WebSocket, WebRTC, external scripts, stylesheets, images and fonts, nested
frames, forms, popups, storage, cookies and navigation. Use `assets` for
images and fonts; small inline `data:` URLs also work. A navigation attempt closes the view, and `<a href>` or `window.open`
do nothing; open external pages with `cognis.openLink`. Only the `<script>`
elements in `source` run, in document order while the view loads: inline event
attributes (`onclick="…"`), `javascript:` links and scripts added later (with
`createElement('script')`, `innerHTML`, `document.write` or from a `<template>`)
do not. Attach handlers from your script, e.g. `button.onclick = () => …`.
The view never sees other data, credentials, artifact IDs or URLs. You are
responsible for the code you write: declare only the data the view needs.

## `window.cognis`

```js
cognis.data            // the evaluated `data` values; the last ones while reloading
cognis.params          // declared params, current values
cognis.status          // "fresh", "stale", "loading", "failed" …
cognis.canAct          // whether this reader may run the declared actions
cognis.actions         // {name: {label, description, confirm, one_click, inputs}}
cognis.theme           // {mode: "light"|"dark", tokens, series}
cognis.assets          // ["logo", "day_1", …] names of the declared assets
await cognis.asset('logo') // blob: URL of a declared asset, loaded on first use
cognis.on('data' | 'params' | 'status' | 'theme' | 'action', listener) // returns unsubscribe
await cognis.setParam('process', 'Washed')   // or setParams({...}); rejects what evaluation would
await cognis.runAction('log_brew', {grams: 18}) // only from a click or key press in the view
cognis.resize(640)     // fixed height; otherwise the frame follows the content
await cognis.openLink('https://www.kofio.cz/kava/etiopie') // new tab; declared host, click/key press only
cognis.canKeepAwake    // whether this viewer can keep the screen awake
await cognis.keepAwake(true) // screen stays on while the view runs; on from a click/key press only
const zoom = cognis.zoomable(svg, {max: 5}) // pinch/double-tap/drag/wheel zoom inside svg's parent
```

`zoomable(element, options)` lets the reader zoom one element (a wheel, chart or
diagram) inside its parent, which must clip it (`overflow: hidden`). Pinch, pan,
double tap, Ctrl/Cmd wheel and trackpad pinch move only that element, never the
page; at scale 1 one finger still scrolls the page. Options: `min`, `max`
(default 1 and 4), `doubleTap` (factor, default 2, or `false`), `onChange({scale,
x, y})`. The result has `scale`, `x`, `y`, `zoomTo(scale, clientX, clientY)`,
`zoomBy(factor, clientX, clientY)`, `panBy(dx, dy)`, `reset()` and `destroy()`;
wire your own + and − buttons to `zoomBy`. The tap that ends a pan or pinch and
the second tap of a double tap do not click. Call `destroy()` before you replace
the element; it clears the element's inline `transform` and the container's
`touch-action`. Do not also implement your own
pinch or scroll-based zoom on the same element. Check `typeof cognis.zoomable ===
'function'` for older viewers.

`keepAwake(on)` keeps the reader's screen from dimming or locking while the
view runs something interactive, such as a brew timer. Turn it on directly in a
`click` or `keydown` handler of the view (Start) and off when the activity ends
(Pause, Reset, finished); turning it off needs no gesture. It resolves `true`
when the viewer keeps the screen awake for the view (in the Mac app: has asked
the system to) and `false` when it cannot (`cognis.canKeepAwake` is false, the
browser refused, the page is hidden); treat the value as a hint, not a guarantee;
it rejects turning it on without a gesture with a readable message. The viewer
requests the lock again when the page becomes visible and releases it when the
view closes, so the view does not track visibility itself. The frame has no
`navigator.wakeLock`; check `typeof cognis.keepAwake === 'function'` for older
viewers, e.g. `start.onclick = () => { run(); cognis.keepAwake(true).catch(() => {}); }`.

`openLink(url)` opens an `http`/`https` URL whose host is in `links` (or a
subdomain of one) in a new tab, without opener or referrer. Call it directly in
a `click` or `keydown` handler of the view: like `runAction`, one gesture opens
at most one tab. It rejects an undeclared host, credentials in the URL or a call
without a gesture with a readable message. Render a link as a button that calls
it, e.g. `button.onclick = () => cognis.openLink(url).catch(e => show(e.message))`.

`on('data')` and `on('params')` fire immediately with current values and again
on every live update. A data listener added while the view reloads fires once
the reload settles, even when the data did not change. `runAction` resolves when the run is admitted
(`{status, run_id}`); later `action` events report `completed` or `failed`.
One click or key press handles at most one request. The viewer then asks the
reader to confirm the run in its own dialog, showing the action, every input and
every param as submitted, so design the control as the last step before that
dialog. Give date range inputs as two ISO instants with an offset, not a preset.

One-click: an action with `"confirm_in_view": false` (in the document's
`actions`, `cognis.actions[name].one_click` is then true) runs on the click with
no dialog, for **everyone who may act**, link visitors included. Use it only for
low-risk, easily reversed changes. Admission joins an identical request (same
action, inputs and params by the same person) to a queued or running run or to
one admitted in the last 5 s. A workflow action can also declare `"idempotent":
true` to reuse its latest identical completed run if the workflow definition
still matches and no other document or data source revisions appeared around
or since admission. Do not opt in for a toggle or other repeatable change.
Then `runAction` resolves with `joined` (`in_flight`, `debounced`
or `unchanged`); for an `unchanged` or finished run its `status` is already
`completed` or `failed` and no `action` event follows. Show the view's own
pending state on the click; the run status line below the view stays.
A run is refused while data is unavailable. The normal admission still applies:
permissions, **Allow actions** on links, idempotency, rate limits and the run
audit. Date range params are a preset within the declared span or two ISO
instants with an offset.

Theme variables on `:root`: `--cognis-surface`, `--cognis-surface-raised`,
`--cognis-text`, `--cognis-text-secondary`, `--cognis-muted`, `--cognis-line`,
`--cognis-accent`, `--cognis-positive`, `--cognis-warning`, `--cognis-critical`,
`--cognis-info`, `--cognis-font-sans`, `--cognis-font-mono`, `--cognis-radius`
`--cognis-series-1` … `--cognis-series-8`, and the theme's hue tokens as
`--cognis-hue-<token>` (`red`, `orange`, `amber`, `yellow`, `lime`, `green`,
`teal`, `cyan`, `sky`, `blue`, `indigo`, `violet`, `purple`, `pink`, `rose`,
`slate`, `black`, `gray`, `white`): use them to mark a kind in the colour the
document's lists and charts give it. `html[data-theme]` is `light` or
`dark`. Use them instead of fixed colours so the view matches the document.
Archivo, the document's own face (weights 400 to 600), is already loaded in the
view from the app's local font file: `font: var(--cognis-font-sans)` matches the
document's type. No network font loads; the view's `font-src` is `data:` and
`blob:` only.

Background: the view's `html` and `body` are **transparent by default**, in light
and dark, so the block sits on the document's own surface like a native block and
rounded cards show the document behind their corners, not a square. The frame's
`color-scheme` follows the document theme. To paint an opaque background, set it
yourself, e.g. `html { background: var(--cognis-surface); }`; there is no other
switch. Do not rely on a dark or light default behind transparent areas.

## Checklist

1. Confirm that no block, chart, table, filter or action card covers the need.
2. Declare `data`, `params` and `actions` explicitly; the view gets nothing else.
3. Lay out for 320 px and up without horizontal scrolling; use theme variables.
4. Disable controls while `cognis.canAct` is false; show admission and
   cancellation errors (a rejected `runAction` carries a readable message).
5. Write a `fallback` that says what the view does, and set a height.
6. After publishing, test the view itself: `artifact_read(rendered=true)` shows
   only the fallback. Call `deliverable_custom_preview(deliverable_id, block?,
   params?, theme?)` from work in the document's project (or outside any
   project for a private document), open `artifact_get_url(mode="view")` with
   `&raw=1` appended in the executor browser, screenshot light and dark at
   320 px and desktop widths, and click the controls (they are in a nested
   frame). Read `window.__cognisPreview.errors` and `.requests` on the top page
   (it is the top page only with `&raw=1`), with `browser_eval` and no `args`,
   e.g. `() => window.__cognisPreview.errors`. `errors` lists uncaught errors,
   unhandled rejections (an asset or `FontFace` that did not load) and loads the
   sandbox refused; the live viewer logs the same as console warnings
   `Custom view "<title>": …`. Each request shows what the viewer would get (params, action and inputs,
   link) and whether a gesture was active. Nothing runs, data is not
   re-evaluated and input values are not checked in the preview; call the tool
   again with other `params`, use `__cognisPreview.setState({status: 'failed',
   error: '...'})` and `finishRun(run_id, 'failed')` for the other states, and
   test a real run, including its input checks, with `deliverable_action_run`.
