/**
 * A still picture of a dashboard window: a scaled copy of the part of it that is on screen. The copy holds no
 * components, listeners or identifiers. What is scrolled out of view is copied as an empty box of the same size, so a
 * long chat costs what its visible part costs, and an embedded page or video as a plain area, so nothing loads twice.
 */

const EMBEDDED = new Set(['IFRAME', 'VIDEO', 'AUDIO', 'OBJECT', 'EMBED']);
const SKIPPED = new Set(['SCRIPT', 'STYLE', 'TEMPLATE', 'NOSCRIPT', 'LINK']);
/** Attributes other code finds elements by, or that act on their own. */
const DROPPED = ['id', 'name', 'for', 'autofocus', 'data-testid', 'data-window-key', 'data-blocking-overlay', 'data-find-window', 'contenteditable'];

export interface WindowPreview {
  element: HTMLElement;
  /** Puts the copy's scrolled areas where the window's are; call it once the copy is in the document. */
  settle(): void;
}

function strip(element: Element): void {
  for (const name of DROPPED) element.removeAttribute(name);
}

function box(source: HTMLElement, width: number, height: number): HTMLElement {
  const empty = source.cloneNode(false) as HTMLElement;
  strip(empty);
  Object.assign(empty.style, {
    boxSizing: 'border-box', flex: 'none', visibility: 'hidden',
    width: `${width}px`, minWidth: '0', maxWidth: 'none',
    height: `${height}px`, minHeight: '0', maxHeight: 'none',
  });
  return empty;
}

/** The preview of a window's panel, scaled to fit `width` × `height`; null while its content is not mounted. */
export function windowPreview(panel: HTMLElement, width: number, height: number): WindowPreview | null {
  if (!panel.querySelector('.window-body')?.firstElementChild || !panel.offsetWidth || !panel.offsetHeight) return null;
  const view = panel.getBoundingClientRect();
  // A minimized window is scaled down.
  const shrink = view.width / panel.offsetWidth;
  const scrolled: Array<{ copy: HTMLElement; top: number; left: number }> = [];

  function copyOf(source: Node): Node | null {
    if (source.nodeType === Node.TEXT_NODE) return source.cloneNode();
    if (!(source instanceof Element) || SKIPPED.has(source.tagName)) return null;
    // A drawing keeps its IDs: its own styles and references need them, and a lookup finds the window's, first in the page.
    if (source instanceof SVGElement) return source.cloneNode(true);
    if (!(source instanceof HTMLElement)) return source.cloneNode(true);
    if (EMBEDDED.has(source.tagName)) {
      const area = document.createElement('div');
      area.className = source.className;
      area.style.cssText = `${source.style.cssText};width:${source.offsetWidth}px;height:${source.offsetHeight}px;background:rgb(var(--color-surface))`;
      return area;
    }
    const rect = source.getBoundingClientRect();
    // Content can run past its own box (a full-height column in a scroller), so the box alone does not decide.
    const bottom = Math.max(rect.bottom, rect.top + source.scrollHeight * shrink);
    const right = Math.max(rect.right, rect.left + source.scrollWidth * shrink);
    const outside = rect.width > 0 && rect.height > 0
      && (bottom <= view.top || rect.top >= view.bottom || right <= view.left || rect.left >= view.right);
    if (outside && getComputedStyle(source).display !== 'inline') {
      // Unrounded sizes: a long chat is hundreds of these, and what is in view must not drift.
      return box(source, rect.width / shrink, rect.height / shrink);
    }
    const copy = source.cloneNode(false) as HTMLElement;
    strip(copy);
    if (source instanceof HTMLCanvasElement) (copy as HTMLCanvasElement).getContext('2d')?.drawImage(source, 0, 0);
    if (source instanceof HTMLInputElement) (copy as HTMLInputElement).value = source.type === 'file' ? '' : source.value;
    if (source instanceof HTMLTextAreaElement) {
      (copy as HTMLTextAreaElement).value = source.value;
      return copy;
    }
    if (source.scrollTop || source.scrollLeft) scrolled.push({ copy, top: source.scrollTop, left: source.scrollLeft });
    for (const child of source.childNodes) {
      const next = copyOf(child);
      if (next) copy.append(next);
    }
    return copy;
  }

  const copy = copyOf(panel) as HTMLElement;
  // The window as it looks at rest, whatever its state: minimized, unfocused or still opening.
  Object.assign(copy.dataset, { minimized: 'false', dormant: 'false', opening: 'false', restoring: 'false', focused: 'true' });
  copy.removeAttribute('role');
  copy.removeAttribute('tabindex');
  const scale = Math.min(width / panel.offsetWidth, height / panel.offsetHeight, 1);
  Object.assign(copy.style, {
    position: 'absolute', left: '0', top: '0', zIndex: '0', transformOrigin: '0 0', transform: `scale(${scale})`,
  });
  const element = document.createElement('div');
  element.inert = true;
  element.setAttribute('aria-hidden', 'true');
  element.style.cssText = `position:relative;overflow:hidden;width:${Math.round(panel.offsetWidth * scale)}px;height:${Math.round(panel.offsetHeight * scale)}px`;
  element.append(copy);
  return {
    element,
    settle: () => { for (const area of scrolled) area.copy.scrollTo({ top: area.top, left: area.left, behavior: 'instant' }); },
  };
}
