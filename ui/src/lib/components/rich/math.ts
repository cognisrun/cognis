import { writable, type Readable } from 'svelte/store';
import './math.css';

/**
 * Formula scanning and typesetting. Mirrors cognis/rendering/rich_math.py; both share
 * tests/fixtures/rich_math.json. `$…$` follows Pandoc's rules, so "$5 and $10" stays text.
 */
const commands = new Set(String.raw`frac sqrt int sum prod lim infty pi alpha beta gamma delta theta lambda mu sigma omega phi rho Delta Sigma Omega pm mp times div cdot le ge leq geq neq approx sin cos tan log ln exp to rightarrow partial nabla mathrm mathbb text left right dots ldots cdots in notin cup cap emptyset subset subseteq Rightarrow Leftrightarrow implies iff overline quad qquad circ angle perp parallel lt gt begin end , ; ! : { } | \ `.trim().split(' '));
export const MAX_FORMULAS = 128;
export const UNCLOSED = 'Missing closing delimiter';
const allowed = /^[a-zA-Z0-9+*/.,:;=!?(){}[\]^_ |\\&'<>\n-]+$/;

export type MathToken = {
  start: number;
  end: number;
  tex: string;
  displayMode: boolean;
  error: string | null;
  kind: 'math' | 'escape';
};

export function check(tex: string): string | null {
  if (!tex.trim() || tex.length > 512 || !allowed.test(tex)) return 'Invalid math characters or length';
  let depth = 0;
  let escaped = false;
  for (const c of tex) {
    if (escaped) { escaped = false; continue; }
    escaped = c === '\\';
    if (c === '{') depth++;
    if (c === '}') depth--;
    if (depth < 0 || depth > 16) return 'Invalid math nesting';
  }
  if (depth) return 'Unbalanced math braces';
  for (const cmd of tex.matchAll(/\\([a-zA-Z]+|[\s\S]|$)/g)) {
    if (!commands.has(cmd[1]) || (['begin', 'end'].includes(cmd[1])
      && !/^\{(?:p|b)?matrix\}/.test(tex.slice(cmd.index! + cmd[0].length)))) return 'Unsupported math command';
  }
  return null;
}

type Following = (needle: string | RegExp, pos: number) => number;

/**
 * First position of each needle at or after a non-decreasing position. A scan only moves forward, so a
 * cached hit at or after `pos` is still the first one and every needle is searched across the text once.
 * A RegExp needle must have the `g` flag.
 */
function following(text: string): Following {
  const found = new Map<string | RegExp, number>();
  return (needle, pos) => {
    let at = found.get(needle);
    if (at === undefined || (at >= 0 && at < pos)) {
      if (typeof needle === 'string') at = text.indexOf(needle, pos);
      else { needle.lastIndex = pos; at = needle.exec(text)?.index ?? -1; }
      found.set(needle, at);
    }
    return at;
  };
}

const closers: Record<string, string> = { '\\(': '\\)', '\\[': '\\]', $$: '$$' };
/** A `$` right after a backslash never closes inline math, even after `\\`. */
const unescapedDollar = /(?<!\\)\$/g;

/**
 * Pandoc rule: the closing `$` follows a non-space and precedes no digit. Only the next `$` not preceded
 * by a backslash can close, because math never contains one; a `$` right at `pos` (`$$`) never does.
 * The caller checks it is on the line and before code.
 */
function closingDollar(text: string, pos: number, next: Following): number {
  const at = next(unescapedDollar, pos);
  return at > pos && !/\s/.test(text[at - 1]) && !/[0-9]/.test(text[at + 1] ?? '') ? at : -1;
}

/**
 * Scan literal text before Markdown consumes delimiter escapes; code, tags and link targets are skipped.
 * A code span may continue on the next line of its paragraph. Every alternative stops at the next `<`,
 * `(` or line end, `(?=(…))\1` takes a fence opener whole without backtracking, and closers are searched
 * once per needle, so a scan stays linear.
 */
export function scan(text: string): MathToken[] {
  const skip = /^ {0,3}(?=(`{3,}|~{3,}))\1[^\n]*\n[\s\S]*?(?:^ {0,3}\1[ \t]*$|(?![\s\S]))|^(?: {4}|\t|\[[^\n]*\]:)[^\n]*|(?<!`)(`+)(?!`)(?:[^\n]|\n(?![ \t]*$))*?(?<!`)\2(?!`)|<[^<>\n]*>|\]\((?:[^()\n]|\([^()\n]*\))*\)|\\\\|\\\$|\\[([]|\$\$|\$/gm;
  const found: MathToken[] = [];
  const next = following(text);
  let count = 0;
  let match;
  while ((match = skip.exec(text))) {
    const mark = match[0];
    const start = match.index;
    let pos = skip.lastIndex;
    if (mark === '\\$') {
      found.push({ start, end: pos, tex: '$', displayMode: false, error: null, kind: 'escape' });
      continue;
    }
    if (!['\\(', '\\[', '$$', '$'].includes(mark)) continue;
    let end: number;
    let closer = 2;
    if (mark === '$') {
      if (pos >= text.length || /\s/.test(text[pos])) continue;
      end = closingDollar(text, pos, next);
      if (end < 0 || ['\n', '`'].some(stop => { const at = next(stop, pos); return at >= 0 && at < end; })) continue;
      closer = 1;
    } else {
      end = next(closers[mark], pos);
      if (end < 0) {
        found.push({ start, end: pos, tex: '', displayMode: mark !== '\\(', error: UNCLOSED, kind: 'math' });
        continue;
      }
    }
    const displayMode = mark === '\\[' || mark === '$$';
    const raw = text.slice(pos, end);
    pos = skip.lastIndex = end + closer;
    const tex = displayMode ? raw.trim() : raw;
    let error = !displayMode && raw.includes('\n') ? 'Inline math cannot span lines' : check(tex);
    count++;
    if (!error && count > MAX_FORMULAS) error = `At most ${MAX_FORMULAS} expressions`;
    found.push({ start, end: pos, tex, displayMode, error, kind: 'math' });
  }
  return found;
}

/** Strict formulas of one text; any invalid or unclosed candidate throws. */
export function tokens(text: string): MathToken[] {
  const found = scan(text).filter(token => token.kind === 'math');
  const invalid = found.find(token => token.error);
  if (invalid) throw Error(invalid.error!);
  return found;
}

/** Cheap check before loading the engine. */
export function mayContainMath(text: string): boolean {
  return /\$|\\[([]/.test(text);
}

export type MathState = 'idle' | 'loading' | 'ready' | 'failed';
const state = writable<MathState>('idle');
/** The one signal that re-renders text once the engine has loaded or failed; only loadMath sets it. */
export const mathState: Readable<MathState> = { subscribe: state.subscribe };
let current: MathState = 'idle';
let engine: typeof import('katex').default | undefined;
let loading: Promise<void> | undefined;

export function mathStatus(): MathState {
  return current;
}

export function loadMath(): Promise<void> {
  return loading ??= (async () => {
    current = 'loading';
    state.set(current);
    try {
      const module = await import('./math-engine');
      if (module?.default?.version !== '0.19.1') throw Error('Missing KaTeX');
      for (const face of ['16px KaTeX_Main', 'italic 16px KaTeX_Math']) {
        if (!(await document.fonts.load(face)).length) throw Error('Missing math font');
      }
      engine = module.default;
      current = 'ready';
    } catch (error) {
      current = 'failed';
      throw error;
    } finally {
      state.set(current);
    }
  })();
}

function isCzech(): boolean {
  return typeof document !== 'undefined' && document.documentElement.lang.startsWith('cs');
}

/** The rendered node of one token: typeset math, or its source when it cannot be typeset. */
export function mathNode(token: MathToken, source: string, cs = isCzech()): Node {
  if (token.kind === 'escape') return document.createTextNode('$');
  let markup = '';
  if (!token.error && engine) {
    try {
      markup = engine.renderToString(token.tex, { displayMode: token.displayMode, output: 'htmlAndMathml',
        trust: false, strict: 'error', throwOnError: true, maxSize: 10, maxExpand: 100, macros: {} });
      if (new TextEncoder().encode(markup).length > 65536) markup = '';
    } catch {
      markup = '';
    }
  }
  if (!markup) {
    const code = document.createElement('code');
    code.className = 'math-source';
    code.dataset.mathSource = source;
    code.title = cs ? 'Vzorec se nepodařilo vysázet' : 'Formula not typeset';
    code.textContent = source;
    return code;
  }
  const span = document.createElement('span');
  span.className = token.displayMode ? 'math-display' : 'math-inline';
  span.dataset.mathSource = source;
  // A display formula may scroll sideways, so the keyboard can reach it.
  if (token.displayMode) span.tabIndex = 0;
  span.innerHTML = markup;
  return span;
}

export type PreparedMath = {
  text: string;
  prefix: string;
  pattern: RegExp;
  tokens: Map<string, { token: MathToken; source: string }>;
};

/** Replace every token with an opaque marker that Markdown keeps as plain text. */
export function prepareMath(text: string): PreparedMath | null {
  const found = scan(text).filter(token => token.error !== UNCLOSED);
  if (!found.length) return null;
  const prefix = 'COGNISMATH' + crypto.getRandomValues(new Uint32Array(4)).join('X');
  const result = new Map<string, { token: MathToken; source: string }>();
  let output = '';
  let offset = 0;
  for (const token of found) {
    const marker = `${prefix}X${token.start}Z`;
    result.set(marker, { token, source: text.slice(token.start, token.end) });
    output += text.slice(offset, token.start) + marker;
    offset = token.end;
  }
  return { text: output + text.slice(offset), prefix, pattern: new RegExp(`(${prefix}X\\d+Z)`, 'g'), tokens: result };
}

/** What a marker stands for where no formula can go: `$` for an escape, otherwise the source. */
function plainSource(entry: { token: MathToken; source: string }): string {
  return entry.token.kind === 'escape' ? '$' : entry.source;
}

function replaceMarkers(value: string, prepared: PreparedMath): string {
  return value.replace(prepared.pattern, marker => {
    const entry = prepared.tokens.get(marker);
    return entry ? plainSource(entry) : marker;
  });
}

/**
 * Markers in attributes (an image's alt, for instance) become the text they stand for; returns the
 * text nodes that still hold markers, code included. Call once on the rendered tree before splitting.
 */
export function claimMarkers(root: DocumentFragment | Element, prepared: PreparedMath): Text[] {
  const { prefix } = prepared;
  for (const element of root.querySelectorAll('*')) {
    for (const attribute of Array.from(element.attributes)) {
      if (attribute.value.includes(prefix)) attribute.value = replaceMarkers(attribute.value, prepared);
    }
  }
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes: Text[] = [];
  while (walker.nextNode()) {
    const node = walker.currentNode as Text;
    if (node.data.includes(prefix)) nodes.push(node);
  }
  return nodes;
}

export type MarkerPart = { text: string; entry?: { token: MathToken; source: string }; node?: Node };

/** One text node split at its markers: a formula in prose, its plain source inside code. */
export function splitMarkers(node: Text, prepared: PreparedMath, cs?: boolean): MarkerPart[] {
  const code = Boolean(node.parentElement?.closest('pre,code,script,style,textarea'));
  return node.data.split(prepared.pattern).filter(Boolean).map(text => {
    const entry = prepared.tokens.get(text);
    if (!entry) return { text };
    const rendered = code ? document.createTextNode(plainSource(entry)) : mathNode(entry.token, entry.source, cs);
    return { text, entry, node: rendered };
  });
}

/** Markdown-rendered text with formulas typeset after sanitization, into text only. */
export function prose(text: string, render: (s: string) => string, cs?: boolean): string {
  if (typeof document === 'undefined') return render(text);
  const prepared = prepareMath(text);
  if (!prepared) return render(text);
  const template = document.createElement('template');
  template.innerHTML = render(prepared.text);
  for (const node of claimMarkers(template.content, prepared)) {
    node.replaceWith(...splitMarkers(node, prepared, cs).map(part => part.node ?? document.createTextNode(part.text)));
  }
  return template.innerHTML;
}

export function escapeText(text: string) {
  return text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
}
