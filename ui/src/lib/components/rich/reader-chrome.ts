/**
 * While a Rich reader fills the phone's screen, the browser paints the status bar and the area under its bottom
 * toolbar from the page, not from the reader: `theme-color` for the top, the app's html background for the rest.
 * Left alone they show the app's chrome colour as a darker band above the reader and a different background below
 * it. The reader adopts its own colours there for as long as it is open (the top takes the header wash's colour,
 * so the wash seems to start behind the status bar; an app band gives its solid top colour, which the band and its
 * compact row both start with) and gives the app's back on release. The system takes one flat colour, so the
 * top edge of whatever the reader paints there is that same flat colour, in every state (rich-app-band.css,
 * rich-accent.css): the colours are read from the tokens that paint them, never sampled from pixels.
 *
 * Readers can overlap (a fullscreen view over a standalone page, a revision swap that mounts the new reader before
 * the old one is gone), so they share one stack: only the newest reader paints, and the app's own values are
 * captured once, when the first reader adopts, and restored exactly when the last one releases.
 */
type Reader = { surface: HTMLElement; paint: () => void };
type Saved = {
  chrome: [string, string]; bottom: [string, string]; scheme: [string, string];
  meta: HTMLMetaElement; created: boolean; content: string | null; appearance: string;
  strip: HTMLElement;
};

const readers: Reader[] = [];
let saved: Saved | null = null;

/** Any computed CSS colour as sRGB channels: browsers differ in what they accept for theme-color (a `color-mix` computes to `color(srgb ...)`). */
function channels(color: string): [number, number, number] | null {
  const context = document.createElement('canvas').getContext('2d');
  if (!context) return null;
  context.clearRect(0, 0, 1, 1);
  context.fillStyle = color;
  context.fillRect(0, 0, 1, 1);
  const [r, g, b] = context.getImageData(0, 0, 1, 1).data;
  return [r, g, b];
}
function toRgb(color: string): string {
  const rgb = channels(color);
  return rgb ? `rgb(${rgb.join(', ')})` : color;
}
/** The top colour as `#rrggbb`, the form theme-color and the desktop app's title bar both take. */
function toHex(color: string): string {
  const rgb = channels(color);
  return rgb ? `#${rgb.map(value => value.toString(16).padStart(2, '0')).join('')}` : color;
}

/** What the app's appearance is: its resolved light/dark mode and its theme family (both change the chrome colours). */
const appearanceOf = (html: HTMLElement) => `${html.dataset.resolvedTheme ?? ''}|${html.dataset.themeFamily ?? ''}`;

/**
 * iOS 26 and later colour a Home Screen app's status bar from the page, not from `theme-color` changes made after
 * launch: WebKit takes the background-color of a fixed, nearly full-width element more than 10px tall that is
 * topmost at the top edge (LocalFrameView::fixedContainerEdges; WebKit bug 325807). The band and its compact row
 * paint gradients, which that sampling cannot read, so the reader keeps this strip there instead: it carries the top
 * colour as its background-color but clips its background to its (absent) text, so it paints nothing and leaves
 * every pixel and tap to the page.
 */
function statusBarStrip(): HTMLElement {
  const strip = document.createElement('div');
  strip.setAttribute('aria-hidden', 'true');
  strip.dataset.statusBarColour = '';
  strip.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:16px;z-index:2147483647;pointer-events:none;'
    + '-webkit-background-clip:text;background-clip:text;color:transparent';
  document.body.append(strip);
  return strip;
}

function remember(): Saved {
  const html = document.documentElement;
  const existing = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
  const meta = existing ?? Object.assign(document.createElement('meta'), { name: 'theme-color' });
  if (!existing) document.head.append(meta);
  const pair = (name: string): [string, string] => [html.style.getPropertyValue(name), html.style.getPropertyPriority(name)];
  return {
    chrome: pair('--app-chrome-bg'), bottom: pair('--app-bottom-chrome-bg'), scheme: pair('color-scheme'),
    meta, created: !existing, content: existing ? existing.getAttribute('content') : null, appearance: appearanceOf(html),
    strip: statusBarStrip(),
  };
}

function restore(state: Saved) {
  const html = document.documentElement;
  state.strip.remove();
  html.style.removeProperty('--app-top-chrome-bg');
  for (const [name, [value, priority]] of [['--app-chrome-bg', state.chrome], ['--app-bottom-chrome-bg', state.bottom]] as const) {
    if (value) html.style.setProperty(name, value, priority); else html.style.removeProperty(name);
  }
  if (appearanceOf(html) !== state.appearance) {
    // The app's appearance changed while the reader was open (the OS switched light/dark, or the theme family
    // did): what the app projected meanwhile was painted over, so the saved values are stale; derive them again
    // from the app's own tokens.
    if (html.dataset.resolvedTheme) html.style.colorScheme = html.dataset.resolvedTheme;
    const chrome = getComputedStyle(html).getPropertyValue('--app-chrome-bg').trim();
    if (chrome) state.meta.setAttribute('content', chrome);
    return;
  }
  if (state.scheme[0]) html.style.setProperty('color-scheme', state.scheme[0], state.scheme[1]);
  else html.style.removeProperty('color-scheme');
  if (state.created) state.meta.remove();
  else if (state.content === null) state.meta.removeAttribute('content');
  else state.meta.setAttribute('content', state.content);
}

function paintOf(surface: HTMLElement): () => void {
  return () => {
    const probe = document.createElement('div');
    probe.style.cssText = 'position:absolute;width:0;height:0;visibility:hidden;pointer-events:none';
    surface.append(probe);
    probe.style.background = 'var(--rich-surface)';
    const page = getComputedStyle(probe).backgroundColor;
    let top = page;
    const band = surface.hasAttribute('data-app-band');
    if (band) {
      // Before the band's lazy stylesheet applies there is no token yet: the page colour, until it does.
      probe.style.background = 'var(--app-band-top, var(--rich-surface))';
      top = getComputedStyle(probe).backgroundColor;
    } else if (surface.getAttribute('data-doc-accent') === 'tint') {
      // The header wash's solid top colour.
      probe.style.background = 'var(--doc-accent-top, var(--rich-surface))';
      top = getComputedStyle(probe).backgroundColor;
    }
    probe.remove();
    const html = document.documentElement;
    html.style.setProperty('--app-chrome-bg', toRgb(page));
    html.style.setProperty('--app-bottom-chrome-bg', toRgb(page));
    const scheme = getComputedStyle(surface).colorScheme;
    if (scheme === 'light' || scheme === 'dark') html.style.colorScheme = scheme;
    saved?.meta.setAttribute('content', toHex(top));
    saved?.strip.style.setProperty('background-color', toHex(top));
    // The desktop app's title bar takes an app band's top colour (native/runtime.ts); other readers keep the app's.
    if (band) html.style.setProperty('--app-top-chrome-bg', toHex(top));
    else html.style.removeProperty('--app-top-chrome-bg');
  };
}

export function adoptReaderChrome(surface: HTMLElement): () => void {
  saved ??= remember();
  const reader: Reader = { surface, paint: paintOf(surface) };
  // The reader owns the status bar: its header wash stays on the screen's top edge (rich-accent.css).
  surface.setAttribute('data-reader-chrome', '');
  readers.push(reader);
  reader.paint();

  let frame = 0;
  const schedule = () => {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      if (readers.at(-1) === reader) reader.paint();
      const band = surface.querySelector('.rich-app-band');
      if (band) sizes.observe(band, { box: 'border-box' });
    });
  };
  // The band's lazy stylesheet applies after the first paint and defines the token the top colour comes from;
  // laying the band out under it is the signal to read it again.
  const sizes = new ResizeObserver(schedule);
  sizes.observe(surface);
  // The accent and the theme arrive after the first paint and can change while the reader is open.
  const observer = new MutationObserver(schedule);
  observer.observe(surface, { attributes: true, attributeFilter: ['data-doc-accent', 'data-app-band', 'data-band-tone', 'data-viewer-theme', 'data-resolved-theme', 'style'] });
  const root = new MutationObserver(schedule);
  root.observe(document.documentElement, { attributes: true, attributeFilter: ['data-resolved-theme', 'data-theme-family'] });

  let released = false;
  return () => {
    if (released) return;
    released = true;
    cancelAnimationFrame(frame);
    observer.disconnect();
    sizes.disconnect();
    root.disconnect();
    surface.removeAttribute('data-reader-chrome');
    const at = readers.indexOf(reader);
    if (at >= 0) readers.splice(at, 1);
    const next = readers.at(-1);
    if (next) next.paint();
    else if (saved) { restore(saved); saved = null; }
  };
}
