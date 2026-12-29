/**
 * Which links leave Cognis, and the one indicator that marks them.
 *
 * A link is external when its resolved URL's origin differs from the Cognis origin.
 * `mailto:` and `tel:` hand off to another app, so they count as external too.
 * Every renderer (Markdown, Rich blocks, chat) asks here instead of keeping its own rule.
 */

// The origin safeUrl() also assumes when there is no window (SSR, tests without a DOM).
const FALLBACK_ORIGIN = 'https://cognis.local';

function currentOrigin(): string {
  return typeof window === 'undefined' ? FALLBACK_ORIGIN : window.location.origin;
}

export function isExternalUrl(href: string | null | undefined, origin: string = currentOrigin()): boolean {
  const value = href?.trim();
  if (!value) return false;
  let url: URL;
  try {
    // A downloaded file has an opaque origin ("null"), which is not a valid base:
    // absolute links resolve, relative ones stay internal.
    url = new URL(value, origin === 'null' ? undefined : origin);
  } catch {
    return false;
  }
  if (url.protocol === 'mailto:' || url.protocol === 'tel:') return true;
  return (url.protocol === 'http:' || url.protocol === 'https:') && url.origin !== origin;
}

function isCzech(language: string | boolean | undefined): boolean {
  if (typeof language === 'boolean') return language;
  const tag = language ?? (typeof document === 'undefined' ? '' : document.documentElement.lang) ?? '';
  return (tag || (typeof navigator === 'undefined' ? '' : navigator.language)).toLowerCase().startsWith('cs');
}

/** Spoken name of the indicator; `language` is a BCP 47 tag or "is Czech", else the page language. */
export function externalLinkLabel(language?: string | boolean): string {
  return isCzech(language) ? '(otevře externí web)' : '(opens external site)';
}

/** The indicator as HTML, for renderers that build markup strings. Its glyph is styled in markdown.css. */
export function externalLinkMarkHtml(language?: string | boolean): string {
  return `<span class="external-link-mark" role="img" aria-label="${externalLinkLabel(language)}"></span>`;
}
