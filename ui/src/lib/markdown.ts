import DOMPurify from 'dompurify';
import { findCognisIds, isCognisId, mayContainCognisId } from '$lib/cognis-ids';
import { externalLinkLabel, externalLinkMarkHtml, isExternalUrl } from '$lib/external-link';
import { COGNIS_REF_TAG, defineCognisRefElement } from '$lib/cognis-ref';
import { HIGHLIGHT_ATTR } from '$lib/syntax/lazy-highlight';
import { marked, Renderer, type Token } from 'marked';
import { markerNodes, mathNode, mathStatus, mayContainMath, loadMath, prepareMath, prose } from '$lib/components/rich/math';

marked.setOptions({
  breaks: true,
  gfm: true
});

const forbiddenAttributes = ['onerror', 'onclick', 'onload', 'onmouseover'];
const forbiddenTags = ['iframe', 'script', 'style'];
/** Raw HTML tags that render in Markdown; keep in sync with cognis/rendering/deliverables.py. */
const inlineHtmlTags = ['small', 'sub', 'sup', 'kbd', 'mark', 'abbr', 'ins', 'del', 's', 'u', 'br'];
const inlineHtmlTagPattern = new RegExp(`^\\s*<(/?)(${inlineHtmlTags.join('|')})(?=[\\s/>])`, 'i');

marked.use({
  tokenizer: {
    // An allowlisted tag never opens a raw HTML block, so a line starting with one stays Markdown.
    html(src) {
      return inlineHtmlTagPattern.test(src) ? undefined : false;
    },
  },
});

const markdownRenderPolicyVersion = 'markdown-policy-v6';
const contentImageIdPattern = /^(?:art|att|img)_[0-9a-f]{32}$/;
/** Marks a Markdown image whose source is a stored file ID; `contentImages` turns it into an image. */
export const CONTENT_IMAGE_ATTR = 'data-cognis-content-image';
const youtubeVideoIdPattern = /^[A-Za-z0-9_-]{11}$/;
const youtubePlaceholderPattern = /<span data-cognis-youtube-embed="(\d+)"><\/span>/g;
const safeIframeAllow = 'accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share';
const safeIframeSandbox = 'allow-presentation allow-scripts allow-same-origin';
const genericEnclosingFenceLanguages = new Set(['', 'md', 'markdown', 'plain', 'plaintext', 'text', 'txt']);
const markdownCacheLimit = 500;
const markdownCache = new Map<string, string>();

export interface MarkdownHeading {
  id: string;
  level: number;
  text: string;
}

export interface MarkdownDocumentRender {
  html: string;
  headings: MarkdownHeading[];
}

export interface MarkdownResolvedLink {
  href: string;
  title?: string | null;
}

export interface MarkdownResolvedImage {
  src: string;
  alt?: string;
  title?: string | null;
}

export interface MarkdownRenderContext {
  cacheKey?: string;
  resolveLink?: (href: string) => string | MarkdownResolvedLink | null;
  resolveImage?: (src: string) => string | MarkdownResolvedImage | null;
  /** `false`: a YouTube iframe stays text instead of loading a player. For text written by someone else. */
  embeds?: boolean;
  /** Typeset `$…$`, `$$…$$`, `\(…\)` and `\[…\]` once the math engine has loaded or failed. */
  math?: boolean;
}

/** Chat text: every message renders its formulas. */
export const MATH_MARKDOWN: MarkdownRenderContext = Object.freeze({ math: true });

/** Whether formulas are typeset now; before the engine settles, text renders as written. */
function mathActive(context: MarkdownRenderContext | undefined): boolean {
  const status = context?.math ? mathStatus() : 'idle';
  return status === 'ready' || status === 'failed';
}

interface MarkdownRenderState {
  context?: MarkdownRenderContext;
  youtubeVideoIds: string[];
}

interface FenceLine {
  indent: string;
  char: '`' | '~';
  length: number;
  suffix: string;
}

function parseFenceOpener(line: string): FenceLine | null {
  const match = line.match(/^([ \t]{0,3})(`{3,}|~{3,})(.*)$/);
  if (!match) return null;

  const marker = match[2];
  const char = marker[0] as '`' | '~';
  const suffix = match[3] ?? '';
  if (char === '`' && suffix.includes('`')) return null;

  return {
    indent: match[1],
    char,
    length: marker.length,
    suffix,
  };
}

function parseClosingFence(line: string, char: '`' | '~', minLength: number): FenceLine | null {
  const match = line.match(/^([ \t]{0,3})(`{3,}|~{3,})[ \t]*$/);
  if (!match) return null;

  const marker = match[2];
  if (marker[0] !== char || marker.length < minLength) return null;

  return {
    indent: match[1],
    char,
    length: marker.length,
    suffix: '',
  };
}

function fenceLanguage(fence: FenceLine): string {
  return fence.suffix.trim().split(/\s+/)[0]?.toLowerCase() ?? '';
}

function leadingFenceRunLength(line: string, char: '`' | '~'): number {
  const match = line.match(/^([ \t]{0,3})(`{3,}|~{3,})/);
  if (!match || match[2][0] !== char) return 0;
  return match[2].length;
}

function normalizeEnclosingFence(markdown: string): string {
  if (!markdown.includes('```') && !markdown.includes('~~~')) return markdown;

  const lines = markdown.split('\n');
  const firstLineIndex = lines.findIndex((line) => line.trim() !== '');
  if (firstLineIndex === -1) return markdown;

  let lastLineIndex = lines.length - 1;
  while (lastLineIndex >= firstLineIndex && lines[lastLineIndex].trim() === '') {
    lastLineIndex -= 1;
  }

  const opener = parseFenceOpener(lines[firstLineIndex]);
  if (!opener) return markdown;

  if (!genericEnclosingFenceLanguages.has(fenceLanguage(opener))) return markdown;

  let maxInnerFenceLength = 0;
  let hasNestedLanguageFence = false;
  for (let i = firstLineIndex + 1; i < lastLineIndex; i += 1) {
    maxInnerFenceLength = Math.max(maxInnerFenceLength, leadingFenceRunLength(lines[i], opener.char));
    const nestedOpener = parseFenceOpener(lines[i]);
    if (
      nestedOpener
      && nestedOpener.char === opener.char
      && nestedOpener.length >= opener.length
      && fenceLanguage(nestedOpener) !== ''
    ) {
      hasNestedLanguageFence = true;
    }
  }

  if (maxInnerFenceLength < opener.length) return markdown;

  const closer = parseClosingFence(lines[lastLineIndex], opener.char, opener.length);
  if (!closer && !hasNestedLanguageFence) return markdown;

  const normalizedLength = Math.max(opener.length, closer?.length ?? 0, maxInnerFenceLength) + 1;
  const normalizedMarker = opener.char.repeat(normalizedLength);
  lines[firstLineIndex] = `${opener.indent}${normalizedMarker}${opener.suffix}`;
  if (closer) {
    lines[lastLineIndex] = `${closer.indent}${normalizedMarker}`;
  }

  return lines.join('\n');
}

function pipeCells(line: string): string[] {
  const trimmed = line.trim();
  const withoutLeadingPipe = trimmed.startsWith('|') ? trimmed.slice(1) : trimmed;
  const withoutOuterPipes = withoutLeadingPipe.endsWith('|') ? withoutLeadingPipe.slice(0, -1) : withoutLeadingPipe;
  return withoutOuterPipes.split('|').map((cell) => cell.trim());
}

function isLikelyTableSeparator(line: string): boolean {
  if (!line.includes('|')) return false;
  const cells = pipeCells(line);
  return cells.length > 0 && cells.every((cell) => /^:?-{2,}:?$/.test(cell));
}

function padTableSeparator(line: string, targetCells: number): string {
  const trimmed = line.trim();
  const hasLeadingPipe = trimmed.startsWith('|');
  const hasTrailingPipe = trimmed.endsWith('|');
  const cells = pipeCells(line);
  while (cells.length < targetCells) cells.push('---');
  return `${hasLeadingPipe ? '|' : ''}${cells.join('|')}${hasTrailingPipe ? '|' : ''}`;
}

function normalizeMalformedTableSeparators(markdown: string): string {
  if (!markdown.includes('|')) return markdown;

  const lines = markdown.split('\n');
  let inFence = false;
  let fenceChar: '`' | '~' = '`';
  let fenceLength = 0;

  for (let i = 0; i < lines.length - 1; i += 1) {
    const line = lines[i];
    if (!inFence) {
      const opener = parseFenceOpener(line);
      if (opener) {
        inFence = true;
        fenceChar = opener.char;
        fenceLength = opener.length;
        continue;
      }

      const separator = lines[i + 1];
      if (!line.includes('|') || !isLikelyTableSeparator(separator)) continue;

      const headerCellCount = pipeCells(line).length;
      const separatorCellCount = pipeCells(separator).length;
      if (headerCellCount > separatorCellCount) {
        lines[i + 1] = padTableSeparator(separator, headerCellCount);
      }
      continue;
    }

    if (parseClosingFence(line, fenceChar, fenceLength)) {
      inFence = false;
      fenceLength = 0;
    }
  }

  return lines.join('\n');
}

function normalizeMarkdownForRender(markdown: string): string {
  return normalizeMalformedTableSeparators(normalizeEnclosingFence(markdown));
}

function slugifyHeading(value: string): string {
  return value
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[`*_~()[\]{}.!?:;"'<>/\\|+=,@#$%^&]+/g, '')
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, 64) || 'section';
}

function uniqueHeadingId(base: string, seen: Map<string, number>): string {
  const count = seen.get(base) ?? 0;
  seen.set(base, count + 1);
  return count === 0 ? base : `${base}-${count + 1}`;
}

function stripInlineHeadingMarkdown(value: string): string {
  return stripMarkdown(value)
    .replace(/\s+#*$/, '')
    .replace(/\s+/g, ' ')
    .trim();
}

export function extractMarkdownHeadings(markdown: string, idPrefix = 'deliverable-section'): MarkdownHeading[] {
  const normalized = normalizeMarkdownForRender(markdown);
  const lines = normalized.split('\n');
  const headings: MarkdownHeading[] = [];
  const seen = new Map<string, number>();
  let inFence = false;
  let fenceChar: '`' | '~' = '`';
  let fenceLength = 0;

  for (const line of lines) {
    if (!inFence) {
      const opener = parseFenceOpener(line);
      if (opener) {
        inFence = true;
        fenceChar = opener.char;
        fenceLength = opener.length;
        continue;
      }

      const match = line.match(/^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$/);
      if (!match) continue;
      const text = stripInlineHeadingMarkdown(match[2] ?? '');
      if (!text) continue;
      const base = `${idPrefix}-${slugifyHeading(text)}`;
      headings.push({
        id: uniqueHeadingId(base, seen),
        level: match[1].length,
        text,
      });
      continue;
    }

    if (parseClosingFence(line, fenceChar, fenceLength)) {
      inFence = false;
      fenceLength = 0;
    }
  }

  return headings;
}

function addHeadingIds(html: string, headings: MarkdownHeading[]): string {
  if (headings.length === 0 || typeof document === 'undefined') return html;
  const template = document.createElement('template');
  template.innerHTML = html;
  const headingNodes = Array.from(template.content.querySelectorAll<HTMLHeadingElement>('h1, h2, h3, h4, h5, h6'));
  headingNodes.forEach((heading, index) => {
    const item = headings[index];
    if (!item) return;
    heading.id = item.id;
    heading.tabIndex = -1;
  });
  return template.innerHTML;
}

function isOutgoingHref(href: string | null | undefined): boolean {
  if (!href) return false;
  const trimmed = href.trim().toLowerCase();
  return trimmed.startsWith('http://') || trimmed.startsWith('https://') || trimmed.startsWith('mailto:');
}

function isSafeLinkHref(href: string): boolean {
  const value = href.trim();
  if (!value || value.startsWith('//') || value.includes('\\')) return false;
  if (/^[./#?]/.test(value)) return true;
  try {
    const url = new URL(value);
    return ['https:', 'http:', 'mailto:', 'tel:'].includes(url.protocol);
  } catch {
    return !/^[A-Za-z][A-Za-z0-9+.-]*:/.test(value);
  }
}

function isSafeImageSrc(src: string): boolean {
  const value = src.trim();
  if (!value || value.startsWith('//') || value.includes('\\')) return false;
  if (/^[./]/.test(value)) return true;
  try {
    const url = new URL(value);
    return url.protocol === 'https:' || url.protocol === 'http:';
  } catch {
    return !/^[A-Za-z][A-Za-z0-9+.-]*:/.test(value);
  }
}

function resolveLinkToken(href: string, context: MarkdownRenderContext | undefined): MarkdownResolvedLink | null {
  if (!isSafeLinkHref(href)) return null;
  const resolved = context?.resolveLink?.(href);
  if (resolved === null) return null;
  const result = typeof resolved === 'string' ? { href: resolved } : resolved ?? { href };
  return isSafeLinkHref(result.href) ? result : null;
}

function resolveImageToken(
  src: string,
  context: MarkdownRenderContext | undefined,
): MarkdownResolvedImage | { contentId: string } | null {
  if (!isSafeImageSrc(src)) return null;
  const resolved = context?.resolveImage?.(src);
  if (resolved === null) return null;
  // Bare file IDs are stored content, not relative image URLs: the reader's
  // own access decides whether they load (see actions/content-images.ts).
  if (resolved === undefined && contentImageIdPattern.test(src)) return { contentId: src };
  const result = typeof resolved === 'string' ? { src: resolved } : resolved ?? { src };
  return isSafeImageSrc(result.src) ? result : null;
}

function parseHtmlAttributes(raw: string): Map<string, string | null> | null {
  const attributes = new Map<string, string | null>();
  const attributePattern = /([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/gy;
  let cursor = 0;
  while (cursor < raw.length) {
    while (cursor < raw.length && /\s/.test(raw[cursor])) cursor += 1;
    if (cursor >= raw.length) break;
    attributePattern.lastIndex = cursor;
    const match = attributePattern.exec(raw);
    if (!match) return null;
    const name = match[1].toLowerCase();
    if (attributes.has(name)) return null;
    attributes.set(name, match[2] ?? match[3] ?? match[4] ?? null);
    cursor = attributePattern.lastIndex;
  }
  return attributes;
}

function youtubeVideoIdFromIframe(rawHtml: string): string | null {
  const match = rawHtml.match(/^<iframe\b([^>]*)>\s*<\/iframe>$/i);
  if (!match) return null;
  const attributes = parseHtmlAttributes(match[1]);
  if (!attributes) return null;

  const allowedNames = new Set([
    'src',
    'title',
    'width',
    'height',
    'loading',
    'frameborder',
    'allowfullscreen',
    'sandbox',
    'allow',
  ]);
  const rejectedNames = new Set(['srcdoc', 'style', 'form', 'formaction']);
  for (const [name, value] of attributes) {
    if (name.startsWith('on') || rejectedNames.has(name) || !allowedNames.has(name)) return null;
    if (name === 'sandbox' && value !== safeIframeSandbox) return null;
    if (name === 'allow' && value !== safeIframeAllow) return null;
  }

  const src = attributes.get('src');
  if (typeof src !== 'string') return null;
  const authority = src.match(/^https:\/\/([^/]+)/)?.[1] ?? '';
  if (!authority || authority.includes('%') || authority.includes(':')) return null;
  let url: URL;
  try {
    url = new URL(src);
  } catch {
    return null;
  }
  if (
    url.protocol !== 'https:'
    || url.username
    || url.password
    || url.port
    || (url.hostname !== 'www.youtube.com' && url.hostname !== 'www.youtube-nocookie.com')
    || url.search
    || url.hash
  ) {
    return null;
  }
  const path = url.pathname.match(/^\/embed\/([A-Za-z0-9_-]{11})$/);
  return path && youtubeVideoIdPattern.test(path[1]) ? path[1] : null;
}

function renderYoutubeEmbeds(html: string, videoIds: string[]): string {
  return html.replace(youtubePlaceholderPattern, (_match, rawIndex: string) => {
    const videoId = videoIds[Number(rawIndex)];
    if (!videoId) return '';
    const src = `https://www.youtube-nocookie.com/embed/${videoId}`;
    return `<div class="markdown-youtube-embed"><iframe src="${src}" title="YouTube video player" loading="lazy" referrerpolicy="strict-origin-when-cross-origin" sandbox="${safeIframeSandbox}" allow="${safeIframeAllow}" allowfullscreen></iframe></div>`;
  });
}

function markOutgoingLinks(html: string): string {
  return html.replace(/^<a /, '<a target="_blank" rel="noopener noreferrer" ');
}

const bareUrlPattern = /https?:\/\/[^\s<]+/gi;
const trailingUrlPunctuation = new Set(['.', ',', ';', ':', '!', '?', '"', "'"]);

type MarkdownStripReplacement = string | ((substring: string, ...args: string[]) => string);

const markdownStripRules: Array<[RegExp, MarkdownStripReplacement]> = [
  [/```[\s\S]*?```/g, (match: string) => match.replace(/^```[^\n]*\n?/, '').replace(/\n?```$/, '')],
  [/~~~[\s\S]*?~~~/g, (match: string) => match.replace(/^~~~[^\n]*\n?/, '').replace(/\n?~~~$/, '')],
  [/`([^`]+)`/g, '$1'],
  [/!\[([^\]]*)\]\([^)]*\)/g, '$1'],
  [/\[([^\]]+)\]\([^)]*\)/g, '$1'],
  [/(^|\s)#{1,6}\s+/gm, '$1'],
  [/(^|\n)\s{0,3}>\s?/g, '$1'],
  [/(^|\n)\s{0,3}(?:[-*+]\s+|\d+[.)]\s+)/g, '$1'],
  [/([*_~]{1,3})(\S(?:[\s\S]*?\S)?)\1/g, '$2']
];

function unmatchedClosingUrlChar(value: string, close: ')' | ']' | '}'): boolean {
  const open = close === ')' ? '(' : close === ']' ? '[' : '{';
  let depth = 0;
  for (const char of value) {
    if (char === open) depth += 1;
    if (char === close) depth -= 1;
  }
  return depth < 0;
}

function trimBareUrl(rawUrl: string): { url: string; suffix: string } {
  let url = rawUrl;
  let suffix = '';
  while (url.length > 0) {
    const last = url[url.length - 1];
    if (trailingUrlPunctuation.has(last)) {
      suffix = last + suffix;
      url = url.slice(0, -1);
      continue;
    }
    if ((last === ')' || last === ']' || last === '}') && unmatchedClosingUrlChar(url, last)) {
      suffix = last + suffix;
      url = url.slice(0, -1);
      continue;
    }
    break;
  }
  return { url, suffix };
}

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function languageClass(lang: string): string {
  const normalized = lang.trim().split(/\s+/)[0]?.toLowerCase() ?? '';
  return normalized.replace(/[^a-z0-9_-]/g, '');
}

function linkifyBareUrls(text: string): string {
  let cursor = 0;
  let html = '';
  for (const match of text.matchAll(bareUrlPattern)) {
    const rawUrl = match[0];
    const index = match.index ?? 0;
    const { url, suffix } = trimBareUrl(rawUrl);
    if (!url) continue;
    html += escapeHtml(text.slice(cursor, index));
    const safeUrl = escapeHtml(url);
    html += `<a href="${safeUrl}" target="_blank" rel="noopener noreferrer">${safeUrl}</a>${escapeHtml(suffix)}`;
    cursor = index + rawUrl.length;
  }
  html += escapeHtml(text.slice(cursor));
  return html;
}

function htmlMayContainBareUrl(html: string): boolean {
  return html.includes('http://') || html.includes('https://');
}

function shouldSkipBareUrlLinkification(node: Node): boolean {
  const parent = node.parentElement;
  return !parent || Boolean(parent.closest('a, pre, code, kbd, samp'));
}

function linkifyBareUrlsInHtml(html: string): string {
  if (typeof document === 'undefined') return html;
  const template = document.createElement('template');
  template.innerHTML = html;
  const walker = document.createTreeWalker(template.content, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (shouldSkipBareUrlLinkification(node)) return NodeFilter.FILTER_REJECT;
      bareUrlPattern.lastIndex = 0;
      return bareUrlPattern.test(node.textContent ?? '') ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
    }
  });
  const nodes: Text[] = [];
  while (walker.nextNode()) {
    nodes.push(walker.currentNode as Text);
  }

  for (const node of nodes) {
    const text = node.textContent ?? '';
    bareUrlPattern.lastIndex = 0;
    let cursor = 0;
    const fragment = document.createDocumentFragment();
    for (const match of text.matchAll(bareUrlPattern)) {
      const rawUrl = match[0];
      const index = match.index ?? 0;
      const { url, suffix } = trimBareUrl(rawUrl);
      if (!url) continue;
      fragment.append(document.createTextNode(text.slice(cursor, index)));
      const link = document.createElement('a');
      link.href = url;
      link.textContent = url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      fragment.append(link, document.createTextNode(suffix));
      cursor = index + rawUrl.length;
    }
    fragment.append(document.createTextNode(text.slice(cursor)));
    node.replaceWith(fragment);
  }
  return template.innerHTML;
}

function cognisRef(id: string): HTMLElement {
  const ref = document.createElement(COGNIS_REF_TAG);
  ref.setAttribute('data-ref', id);
  return ref;
}

/**
 * Wraps bare Cognis IDs in `<cognis-ref>`, which shows what they name (`cognis-ref-element.ts`):
 * a whole-token ID in prose, or inline code that is exactly one ID. Code blocks, links and
 * keyboard or sample text stay as written.
 */
function markCognisReferences(root: DocumentFragment): boolean {
  // Text runs on across inline elements (`**art_…**.json`), so a token's edge is judged on the
  // neighbouring text of the same block, not only on its own text node. A line break separates.
  const texts: Array<Text | null> = [];
  const all = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
  while (all.nextNode()) {
    const node = all.currentNode;
    if (node.nodeType === Node.TEXT_NODE) texts.push(node as Text);
    else if ((node as Element).tagName === 'BR') texts.push(null);
  }
  const order = new Map(texts.map((node, index) => [node, index]));
  // Taken before any wrapping: a wrapped text node leaves the tree but keeps its text.
  const blocks = new Map(texts.map((node) => [
    node,
    node?.parentElement?.closest('p, li, td, th, h1, h2, h3, h4, h5, h6, blockquote, dd, dt, div') ?? null,
  ]));
  // The text written next to a node on the same line, up to two characters (`.json` needs both).
  const neighbour = (node: Text, step: -1 | 1): string => {
    let chars: string[] = [];
    for (let index = (order.get(node) ?? -2) + step; chars.length < 2; index += step) {
      const other = texts[index];
      if (!other || blocks.get(other) !== blocks.get(node)) break;
      // Whole code points: half of a surrogate pair is no letter.
      chars = step < 0 ? [...Array.from(other.data), ...chars] : [...chars, ...Array.from(other.data)];
    }
    return (step < 0 ? chars.slice(-2) : chars.slice(0, 2)).join('');
  };
  // Whole-token IDs within `text`, judged by the in-text rule with the line's text around it.
  const idsWithin = (text: string, first: Text | undefined, last: Text | undefined) => {
    const before = first ? neighbour(first, -1) : '';
    const after = last ? neighbour(last, 1) : '';
    return findCognisIds(before + text + after)
      .map(({ id, index }) => ({ id, index: index - before.length }))
      .filter(({ id, index }) => index >= 0 && index + id.length <= text.length);
  };
  const inside = (element: Element) => texts.filter((node): node is Text => !!node && element.contains(node));

  let marked = false;
  for (const code of Array.from(root.querySelectorAll('code'))) {
    const id = code.textContent ?? '';
    if (code.closest('pre, a, kbd, samp') || !isCognisId(id)) continue;
    const own = inside(code);
    if (idsWithin(id, own[0], own.at(-1)).length !== 1) continue;
    const ref = cognisRef(id);
    code.replaceWith(ref);
    ref.append(code);
    marked = true;
  }
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (node.parentElement?.closest(`a, pre, code, kbd, samp, ${COGNIS_REF_TAG}`)) return NodeFilter.FILTER_REJECT;
      return mayContainCognisId(node.textContent ?? '') ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
    },
  });
  const nodes: Text[] = [];
  while (walker.nextNode()) nodes.push(walker.currentNode as Text);
  for (const node of nodes) {
    const text = node.textContent ?? '';
    const found = idsWithin(text, node, node);
    if (!found.length) continue;
    const fragment = document.createDocumentFragment();
    let cursor = 0;
    for (const { id, index } of found) {
      const ref = cognisRef(id);
      ref.textContent = id;
      fragment.append(document.createTextNode(text.slice(cursor, index)), ref);
      cursor = index + id.length;
    }
    fragment.append(document.createTextNode(text.slice(cursor)));
    node.replaceWith(fragment);
    marked = true;
  }
  return marked;
}

function postProcessMarkdownHtml(html: string): string {
  if (typeof document === 'undefined') return html;
  const references = mayContainCognisId(html);
  if (!htmlMayContainBareUrl(html) && !html.includes('<a') && !references) return html;

  const template = document.createElement('template');
  template.innerHTML = htmlMayContainBareUrl(html) ? linkifyBareUrlsInHtml(html) : html;
  template.content.querySelectorAll('a[href]').forEach((link) => {
    const href = link.getAttribute('href');
    if (isOutgoingHref(href)) {
      link.setAttribute('target', '_blank');
      link.setAttribute('rel', 'noopener noreferrer');
    }
    // An image-only link has no text to put the arrow after, and it must not sit over the image.
    if (isExternalUrl(href) && link.textContent?.trim() && !link.querySelector('.external-link-mark')) {
      link.insertAdjacentHTML('beforeend', externalLinkMarkHtml());
    }
  });
  if (references && markCognisReferences(template.content)) defineCognisRefElement();
  return template.innerHTML;
}

function createLinkRenderer(state?: MarkdownRenderState): Renderer {
  const renderer = new Renderer();
  const baseLink = renderer.link.bind(renderer);
  const baseTable = renderer.table.bind(renderer);

  renderer.code = (token) => {
    const lang = languageClass(token.lang ?? '');
    // Escaped plain text; highlighted lazily when visible (lazy-highlight.ts).
    const attributes = lang ? ` class="language-${lang}" ${HIGHLIGHT_ATTR}="${lang}"` : '';
    return `<pre><code${attributes}>${escapeHtml(token.text)}</code></pre>`;
  };

  renderer.link = (token) => {
    const resolved = resolveLinkToken(token.href, state?.context);
    if (!resolved) return escapeHtml(token.text);
    const html = baseLink({ ...token, href: resolved.href, title: resolved.title ?? token.title });
    return isOutgoingHref(resolved.href) && typeof html === 'string' ? markOutgoingLinks(html) : html;
  };

  renderer.image = (token) => {
    const resolved = resolveImageToken(token.href, state?.context);
    if (!resolved) return escapeHtml(token.text);
    if ('contentId' in resolved) {
      // The alt text stays visible wherever the image is not loaded.
      const alt = escapeHtml(token.text);
      return `<span class="markdown-content-image" ${CONTENT_IMAGE_ATTR}="${resolved.contentId}" data-alt="${alt}">${alt}</span>`;
    }
    const title = resolved.title ?? token.title;
    const titleAttribute = title ? ` title="${escapeHtml(title)}"` : '';
    return `<img src="${escapeHtml(resolved.src)}" alt="${escapeHtml(resolved.alt ?? token.text)}"${titleAttribute}>`;
  };

  renderer.html = (token) => {
    const videoId = youtubeVideoIdFromIframe(token.text);
    if (videoId && state && state.context?.embeds !== false) {
      const index = state.youtubeVideoIds.push(videoId) - 1;
      return `<span data-cognis-youtube-embed="${index}"></span>`;
    }
    return token.block ? escapeHtml(token.text) : renderInlineHtml(token.text);
  };
  renderer.table = (...args) => `<div class="markdown-table-wrap">${baseTable(...args)}</div>`;

  return renderer;
}

/** Rebuilds one allowlisted tag without attributes other than an abbr title; other HTML stays text. */
function renderInlineHtml(value: string): string {
  const match = inlineHtmlTagPattern.exec(value);
  if (!match) return escapeHtml(value);
  const tag = match[2].toLowerCase();
  if (match[1]) return tag !== 'br' && /^<\/[a-z]+\s*>$/i.test(value) ? `</${tag}>` : escapeHtml(value);
  if (tag !== 'abbr') return `<${tag}>`;
  return DOMPurify.sanitize(value, {
    ALLOWED_TAGS: ['abbr'],
    ALLOWED_ATTR: ['title'],
    ALLOW_ARIA_ATTR: false,
    ALLOW_DATA_ATTR: false,
  }).replace(/<\/abbr>$/, '');
}

function cacheGet(key: string): string | undefined {
  const value = markdownCache.get(key);
  if (value === undefined) return undefined;
  markdownCache.delete(key);
  markdownCache.set(key, value);
  return value;
}

function cacheSet(key: string, value: string): void {
  markdownCache.set(key, value);
  if (markdownCache.size <= markdownCacheLimit) return;
  const oldest = markdownCache.keys().next().value;
  if (oldest !== undefined) markdownCache.delete(oldest);
}

export function sanitizeHtml(html: string): string {
  // Plain text without markup or entities is already safe and DOMPurify would return it unchanged;
  // skipping its parse keeps a document with many short fields from blocking its first frame.
  if (!/[<&\u00a0]/.test(html)) return html;
  return DOMPurify.sanitize(html, {
    FORBID_ATTR: forbiddenAttributes,
    FORBID_TAGS: forbiddenTags,
    USE_PROFILES: { html: true }
  });
}

function renderCacheKey(normalized: string, context: MarkdownRenderContext | undefined, mode: string): string | null {
  if ((context?.resolveLink || context?.resolveImage) && !context.cacheKey) return null;
  // The page language names the external-link indicator inside the cached HTML.
  const math = mathActive(context) ? mathStatus() : '';
  return `${markdownRenderPolicyVersion}\0${mode}\0${math}\0${typeof document === 'undefined' ? 'ssr' : 'dom'}\0${externalLinkLabel()}\0${context?.cacheKey ?? ''}\0${normalized}`;
}

export function renderMarkdown(markdown: string, context?: MarkdownRenderContext): string {
  const normalized = normalizeMarkdownForRender(markdown);
  const cacheKey = renderCacheKey(normalized, context, 'block');
  const cached = cacheKey === null ? undefined : cacheGet(cacheKey);
  if (cached !== undefined) return cached;
  const render = (text: string) => {
    const state: MarkdownRenderState = { context, youtubeVideoIds: [] };
    const parsed = marked.parse(text, { async: false, renderer: createLinkRenderer(state) });
    const sanitized = sanitizeHtml(typeof parsed === 'string' ? parsed : '');
    return postProcessMarkdownHtml(renderYoutubeEmbeds(sanitized, state.youtubeVideoIds));
  };
  const html = mathActive(context) ? prose(normalized, render) : render(normalized);
  if (cacheKey !== null) cacheSet(cacheKey, html);
  return html;
}

/**
 * On-intent provenance uses the same parser, renderer, sanitizer, preprocessor and math as normal chat.
 * A formula is one unit: every rendered character of it maps to its whole source, delimiters included.
 */
export async function mapRenderedMarkdown(markdown: string): Promise<import('./markdown-provenance').MarkdownSourceMap> {
  const { MarkdownProvenance, preprocessingUnits } = await import('./markdown-provenance');
  const source = markdown.replace(/\r\n?/g, '\n');
  const normalized = normalizeMarkdownForRender(source);
  if (mayContainMath(normalized)) await loadMath().catch(() => undefined);
  const prepared = mathActive(MATH_MARKDOWN) && typeof document !== 'undefined' ? prepareMath(normalized) : null;
  const text = prepared?.text ?? normalized;
  const units = preprocessingUnits(source, normalized);
  let offsets = units;
  if (prepared) {
    // Marker characters are generated text; everything else keeps its source offset.
    offsets = [];
    let cursor = 0;
    for (const part of text.split(prepared.pattern)) {
      const entry = prepared.tokens.get(part);
      if (entry) { offsets.push(...Array(part.length).fill(null)); cursor = entry.token.end; continue; }
      offsets.push(...units.slice(cursor, cursor + part.length));
      cursor += part.length;
    }
  }
  const tokens = marked.lexer(text);
  const provenance = new MarkdownProvenance(source, text, tokens, offsets);
  const state: MarkdownRenderState = { context: MATH_MARKDOWN, youtubeVideoIds: [] };
  const renderer = createLinkRenderer(state);
  provenance.wrap(renderer);
  const parsed = marked.parser(tokens, { renderer });
  const html = postProcessMarkdownHtml(renderYoutubeEmbeds(sanitizeHtml(parsed), state.youtubeVideoIds));
  return provenance.finish(html, prepared ? {
    nodes: root => markerNodes(root, prepared),
    split: value => value.split(prepared.pattern).map(part => {
      const entry = prepared.tokens.get(part);
      if (!entry) return { text: part };
      const from = units[entry.token.start], to = units[entry.token.end - 1];
      return { text: part, node: mathNode(entry.token, entry.source),
        range: from != null && to != null ? { start: from, end: to + 1 } : null };
    }),
  } : undefined);
}

const inlineMarkdownCacheLimit = 1000;
const inlineMarkdownCache = new Map<string, string>();

function inlineCacheGet(key: string): string | undefined {
  const value = inlineMarkdownCache.get(key);
  if (value === undefined) return undefined;
  inlineMarkdownCache.delete(key);
  inlineMarkdownCache.set(key, value);
  return value;
}

function inlineCacheSet(key: string, value: string): void {
  inlineMarkdownCache.set(key, value);
  if (inlineMarkdownCache.size <= inlineMarkdownCacheLimit) return;
  const oldest = inlineMarkdownCache.keys().next().value;
  if (oldest !== undefined) inlineMarkdownCache.delete(oldest);
}

/**
 * Renders INLINE markdown only -- links, bold/italic, inline code, images --
 * without wrapping the result in block elements (`<p>`, lists, headings).
 * `renderMarkdown` always produces block-level HTML, which is wrong for a
 * `<span>`, `<td>`, `<dd>`, `<figcaption>`, `<h4>`, or single-line `<p>` that
 * should render inline emphasis/links but must not gain a nested block
 * wrapper. Most rich-deliverable block components render short prose
 * fields (descriptions, summaries, captions, table/key-value cell text,
 * quotes, list items) as raw `{value}` Svelte interpolation, which leaves
 * authored `[label](url)`, `**bold**`, or `` `code` `` visible verbatim
 * instead of rendered -- this is the purpose-built helper for those call
 * sites: `{@html renderInlineMarkdown(value)}`.
 *
 * Safe to use anywhere plain text was previously interpolated: sanitizes
 * output the same way `renderMarkdown` does, marks outgoing links
 * `target="_blank" rel="noopener noreferrer"`, and linkifies bare URLs.
 */
export function renderInlineMarkdown(markdown: string, context?: MarkdownRenderContext): string {
  if (!markdown) return '';
  const normalized = normalizeMarkdownForRender(markdown);
  const cacheKey = renderCacheKey(normalized, context, 'inline');
  const cached = cacheKey === null ? undefined : inlineCacheGet(cacheKey);
  if (cached !== undefined) return cached;
  const state: MarkdownRenderState = { context, youtubeVideoIds: [] };
  const directVideoId = youtubeVideoIdFromIframe(normalized);
  const parsed = directVideoId
    ? `<span data-cognis-youtube-embed="${state.youtubeVideoIds.push(directVideoId) - 1}"></span>`
    : marked.parseInline(normalized, { async: false, renderer: createLinkRenderer(state) });
  const sanitized = sanitizeHtml(typeof parsed === 'string' ? parsed : '');
  const html = postProcessMarkdownHtml(renderYoutubeEmbeds(sanitized, state.youtubeVideoIds));
  if (cacheKey !== null) inlineCacheSet(cacheKey, html);
  return html;
}

function createNoLinkInlineRenderer(): Renderer {
  const renderer = new Renderer();
  const baseLink = renderer.link.bind(renderer);
  // Drop the anchor wrapper but keep its rendered inner label (so nested
  // `**bold**`/`` `code` `` inside the link text is preserved) -- reuse
  // marked's own default link rendering (which correctly renders the
  // link's child tokens to HTML, unlike the token's raw `.text`/`.tokens`
  // fields) and strip the outer `<a ...>...</a>` textually. Used for prose
  // that is itself rendered inside an existing interactive element (an
  // outer `<a>`/`<button>`/`<summary>`) -- e.g. a card title that is
  // already a link, or a source label inside a source list item's own
  // anchor -- where a markdown link in the authored text would otherwise
  // produce invalid nested interactive markup and let a click follow the
  // wrong (inner) URL instead of the block's own intended target.
  renderer.link = (token) => {
    const html = baseLink(token);
    return typeof html === 'string'
      ? html.replace(/^<a\b[^>]*>/i, '').replace(/<\/a>\s*$/i, '')
      : html;
  };
  renderer.html = (token) => renderInlineHtml(token.text);
  return renderer;
}

const noLinkInlineRenderer = createNoLinkInlineRenderer();

/**
 * Same as `renderInlineMarkdown`, but markdown links render as their label
 * only (no `<a>`), for prose fields rendered inside an already-interactive
 * element. See `createNoLinkInlineRenderer` for why this exists.
 */
export function renderInlineMarkdownNoLinks(markdown: string): string {
  if (!markdown) return '';
  const normalized = normalizeMarkdownForRender(markdown);
  const cacheKey = `nolink\0${normalized}`;
  const cached = inlineCacheGet(cacheKey);
  if (cached !== undefined) return cached;
  const parsed = marked.parseInline(normalized, { async: false, renderer: noLinkInlineRenderer });
  const html = sanitizeHtml(typeof parsed === 'string' ? parsed : '');
  inlineCacheSet(cacheKey, html);
  return html;
}

export function renderMarkdownDocument(
  markdown: string,
  idPrefix = 'deliverable-section',
  context?: MarkdownRenderContext,
): MarkdownDocumentRender {
  const headings = extractMarkdownHeadings(markdown, idPrefix);
  return {
    html: addHeadingIds(renderMarkdown(markdown, context), headings),
    headings,
  };
}

export function stripMarkdown(markdown: string): string {
  let text = markdown;
  for (const [pattern, replacement] of markdownStripRules) {
    text = typeof replacement === 'string'
      ? text.replace(pattern, replacement)
      : text.replace(pattern, replacement);
  }
  return text
    .replace(/\\([\\`*_{}\[\]()#+\-.!|>])/g, '$1')
    .replace(/<[^>]+>/g, '')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

function createDocsRenderer(state: MarkdownRenderState): Renderer {
  const renderer = createLinkRenderer(state);
  const baseCode = renderer.code.bind(renderer);

  renderer.code = (...args) => `<div class="markdown-code-wrap">${baseCode(...args)}</div>`;

  return renderer;
}

export function renderDocsMarkdown(markdown: string, context?: MarkdownRenderContext): string {
  const state: MarkdownRenderState = { context, youtubeVideoIds: [] };
  const parsed = marked.parse(normalizeMarkdownForRender(markdown), {
    async: false,
    // Guides are hard-wrapped files: a line end is not a line break.
    breaks: false,
    renderer: createDocsRenderer(state)
  });
  const sanitized = sanitizeHtml(typeof parsed === 'string' ? parsed : '');
  return postProcessMarkdownHtml(renderYoutubeEmbeds(sanitized, state.youtubeVideoIds));
}

/**
 * Streaming markdown renderer.
 *
 * Uses the Markdown lexer for block boundaries and memoizes stable HTML.
 * Blank lines alone are not boundaries: lists and quotes can span them.
 * Reference definitions require document-wide resolution.
 *
 * Usage:
 *   const streamer = createMarkdownStreamer();
 *   const html = streamer.render(content);
 *   // On message_complete, finalize to force-flush the tail.
 *   const finalHtml = streamer.finalize(content);
 */
export interface MarkdownStreamer {
  render(content: string): string;
  /**
   * The same HTML as `render`, one string per block: finished blocks first, the unfinished tail last.
   * A finished block keeps the same string from one call to the next, so its DOM can stay in place.
   */
  renderBlocks(content: string): string[];
  finalize(content: string): string;
  reset(): void;
}

function balanceStreamingInline(text: string): string {
  const protectedRanges: Array<[number, number]> = [];
  const protect = (token: Token, start: number, block: boolean) => {
    if (['code', 'codespan', 'link', 'image', 'html', 'escape', 'blockquote', 'list', 'table'].includes(token.type)) {
      // Container tokens own their original prefixes. Nested code raw strings
      // have stripped indentation/quotes and cannot be located by global search.
      protectedRanges.push([start, start + token.raw.length]);
      return;
    }
    if ('tokens' in token && Array.isArray(token.tokens) && token.tokens.length) {
      const children = token.tokens as Token[];
      const raw = children.map(child => child.raw).join('');
      const childOffset = token.raw.indexOf(raw);
      if (childOffset < 0) {
        if (block) protectedRanges.push([start, start + token.raw.length]);
        return;
      }
      let childStart = start + childOffset;
      for (const child of children) {
        protect(child, childStart, false);
        childStart += child.raw.length;
      }
    }
  };
  let offset = 0;
  for (const token of marked.lexer(text)) {
    protect(token, offset, true);
    offset += token.raw.length;
  }
  protectedRanges.sort((a, b) => a[0] - b[0]);
  let rangeIndex = 0;
  const pending: string[] = [];
  const pattern = /(\*{1,3}|_{1,3}|~~|`+)/g;
  let tail = text;
  let partialCloser = '';
  for (const match of text.matchAll(pattern)) {
    const start = match.index;
    while (rangeIndex < protectedRanges.length && protectedRanges[rangeIndex][1] <= start) rangeIndex++;
    if (rangeIndex < protectedRanges.length && protectedRanges[rangeIndex][0] <= start) continue;
    const marker = match[0];
    const before = start > 1 && /[\uDC00-\uDFFF]/.test(text[start - 1])
      ? text.slice(start - 2, start) : text[start - 1] ?? '';
    const after = String.fromCodePoint(text.codePointAt(start + marker.length) ?? 0).replace('\0', '');
    const previous = pending[pending.length - 1];
    const canClose = before !== '' && !/\s/u.test(before)
      && (after === '' || /[\s\p{P}]/u.test(after));
    if (previous === marker && canClose) {
      pending.pop();
      continue;
    }
    // A token can end halfway through the closing run, e.g. **bold*.
    if (previous && previous.startsWith(marker) && canClose && after === '') {
      pending.pop();
      partialCloser = previous.slice(marker.length);
      continue;
    }
    const canOpen = (before === '' || /[\s\p{P}]/u.test(before))
      && after !== '' && !/\s/u.test(after);
    if (marker.startsWith('`') && canOpen) {
      // An unfinished code span owns its remainder, including literal Markdown.
      pending.push(marker);
      break;
    }
    if (canOpen && /[\p{L}\p{N}]/u.test(after)) {
      pending.push(marker);
    } else if (after === '' && (before === '' || /\s/u.test(before))) {
      // A delimiter without any text yet should not flash on screen.
      tail = text.slice(0, start);
    }
  }
  return tail + partialCloser + pending.reverse().join('');
}

function streamingTail(source: string): string {
  const text = balanceStreamingInline(source);
  // Withhold unfinished image syntax; show unfinished link labels as text.
  // Never change the stored source, and finalize always renders it verbatim.
  const match = /(?<![\\!])(!?)\[([^\]\n]*)(?:\](?:\([^)\n]*)?)?$/.exec(text);
  if (!match) return text;
  let protectedSyntax = false;
  marked.walkTokens(marked.lexer(text), (token) => {
    if (
      (token.type === 'code' || token.type === 'codespan' || token.type === 'html'
        || token.type === 'link' || token.type === 'image')
      && token.raw.includes(match[0])
    ) protectedSyntax = true;
  });
  if (protectedSyntax) return text;
  return text.slice(0, match.index) + (match[1] ? '' : match[2]);
}

export function createMarkdownStreamer(context?: MarkdownRenderContext): MarkdownStreamer {
  // Map of block text -> rendered HTML fragment (stable blocks only).
  const cache = new Map<string, string>();
  const cacheEnabled = !((context?.resolveLink || context?.resolveImage) && !context.cacheKey);

  function splitBlocks(text: string): { stable: string[]; tail: string } {
    const normalized = normalizeMarkdownForRender(text);
    const tokens = marked.lexer(normalized);
    if (Object.keys(tokens.links).length > 0) return { stable: [], tail: normalized };
    const blocks = tokens.filter((token) => token.type !== 'space').map((token) => token.raw);
    return { stable: blocks.slice(0, -1), tail: blocks.at(-1) ?? '' };
  }

  function parseSanitize(chunk: string): string {
    return renderMarkdown(chunk, context);
  }

  function renderBlocks(content: string): string[] {
    if (!content) {
      return [];
    }

    const { stable, tail } = splitBlocks(content);

    // Cache hit: re-use memoized HTML for each stable block.
    const pieces: string[] = [];
    for (const block of stable) {
      // A block memoized before the math engine settled renders again with its formulas.
      const key = `${mathActive(context) ? mathStatus() : ''}\0${block}`;
      let html = cacheEnabled ? cache.get(key) : undefined;
      if (html === undefined) {
        html = parseSanitize(block);
        if (cacheEnabled) cache.set(key, html);
      }
      pieces.push(html);
    }
    if (tail.trim()) pieces.push(parseSanitize(streamingTail(tail)));
    return pieces;
  }

  function render(content: string): string {
    return renderBlocks(content).join('');
  }

  function finalize(content: string): string {
    // A final full parse guarantees convergence for constructs that can span
    // streaming block boundaries, including raw HTML tokens.
    return parseSanitize(content);
  }

  function reset(): void {
    cache.clear();
  }

  return { render, renderBlocks, finalize, reset };
}
