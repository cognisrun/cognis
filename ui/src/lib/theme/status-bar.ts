/**
 * The one owner of the colour behind the system status bar: the `theme-color` meta and the fixed strip iOS 26 and
 * later sample for a Home Screen app (WebKit LocalFrameView::fixedContainerEdges takes the background-color of a
 * fixed, nearly full-width element more than 10px tall at the top edge; a later `theme-color` change alone is not
 * re-read). The strip stays in the document for the whole session and paints nothing: its background is clipped to
 * its absent text.
 *
 * The colour is the newest claim, else the theme's default. A page that wants its own colour while it is mounted
 * (a Rich reader with an accent, reader-chrome.ts) claims it and releases the claim when it goes; nothing else may
 * write the meta or the strip, so the last page to set a colour cannot leak into the next route.
 */
type Claim = { color: string };

const claims: Claim[] = [];
let defaultColor = '';
let strip: HTMLElement | null = null;
let listening = false;

function ensureStrip(): HTMLElement {
  if (strip?.isConnected) return strip;
  strip = document.createElement('div');
  strip.setAttribute('aria-hidden', 'true');
  strip.dataset.statusBarColour = '';
  strip.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:16px;z-index:2147483647;pointer-events:none;'
    + '-webkit-background-clip:text;background-clip:text;color:transparent';
  document.body.append(strip);
  return strip;
}

function apply(): void {
  const color = claims.at(-1)?.color || defaultColor;
  if (!color) return;
  let meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
  if (!meta) {
    meta = document.createElement('meta');
    meta.name = 'theme-color';
    document.head.append(meta);
  }
  if (meta.content !== color) meta.content = color;
  const bar = ensureStrip();
  if (bar.style.backgroundColor !== color) bar.style.setProperty('background-color', color);
}

/** The installed app can come back with its document state intact but its chrome re-derived: state it again. */
function listenForResume(): void {
  if (listening) return;
  listening = true;
  window.addEventListener('pageshow', apply);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') apply(); });
}

/** The theme's own chrome colour, for every page that has not claimed one. */
export function setStatusBarDefault(color: string): void {
  defaultColor = color;
  listenForResume();
  apply();
}

/** A page's colour for as long as it is mounted. `set` replaces it; `release` gives the colour back, exactly once. */
export function claimStatusBar(): { set: (color: string) => void; release: () => void } {
  const claim: Claim = { color: '' };
  claims.push(claim);
  return {
    set(color) {
      claim.color = color;
      apply();
    },
    release() {
      const at = claims.indexOf(claim);
      if (at < 0) return;
      claims.splice(at, 1);
      apply();
    },
  };
}
