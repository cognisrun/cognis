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

/**
 * Pandoc rule: the closing `$` follows a non-space and precedes no digit. Only the next unescaped `$`
 * can close, because math never contains one; it must be on the same line and before any code span.
 */
function closingDollar(text: string, pos: number): number {
  const stops = [text.indexOf('\n', pos), text.indexOf('`', pos)].filter(at => at >= 0);
  const end = stops.length ? Math.min(...stops) : text.length;
  for (let at = text.indexOf('$', pos); at >= 0 && at < end; at = text.indexOf('$', at + 1)) {
    const before = text[at - 1];
    if (before === '\\' && at > pos) continue;
    return at > pos && !/\s/.test(before) && !/[0-9]/.test(text[at + 1] ?? '') ? at : -1;
  }
  return -1;
}

/** Scan literal text before Markdown consumes delimiter escapes; code, tags and link targets are skipped. */
export function scan(text: string): MathToken[] {
  const skip = /^ {0,3}(`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:^ {0,3}\1[ \t]*$|(?![\s\S]))|^(?: {4}|\t|\[[^\n]*\]:)[^\n]*|(`+)[^\n]*?\2|<[^>\n]*>|\]\((?:[^()\n]|\([^()\n]*\))*\)|\\\\|\\\$|\\[([]|\$\$|\$/gm;
  const found: MathToken[] = [];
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
      end = closingDollar(text, pos);
      if (end < 0) continue;
      closer = 1;
    } else {
      end = text.indexOf(mark === '$$' ? '$$' : mark === '\\[' ? '\\]' : '\\)', pos);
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

export type PreparedMath = { text: string; pattern: RegExp; tokens: Map<string, { token: MathToken; source: string }> };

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
  return { text: output + text.slice(offset), pattern: new RegExp(`(${prefix}X\\d+Z)`, 'g'), tokens: result };
}

/** Text nodes that may hold markers; code and raw-text elements never do. */
export function markerNodes(root: Node, prepared: PreparedMath): Text[] {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes: Text[] = [];
  while (walker.nextNode()) {
    const node = walker.currentNode as Text;
    if (node.parentElement?.closest('pre,code,script,style,textarea')) continue;
    prepared.pattern.lastIndex = 0;
    if (prepared.pattern.test(node.data)) nodes.push(node);
  }
  return nodes;
}

/** Markdown-rendered text with formulas typeset after sanitization, into text only. */
export function prose(text: string, render: (s: string) => string, cs?: boolean): string {
  if (typeof document === 'undefined') return render(text);
  const prepared = prepareMath(text);
  if (!prepared) return render(text);
  const template = document.createElement('template');
  template.innerHTML = render(prepared.text);
  for (const node of markerNodes(template.content, prepared)) {
    node.replaceWith(...node.data.split(prepared.pattern).map(part => {
      const entry = prepared.tokens.get(part);
      return entry ? mathNode(entry.token, entry.source, cs) : document.createTextNode(part);
    }));
  }
  return template.innerHTML;
}

export function escapeText(text: string) {
  return text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
}

/** Plain text of a selection with each formula as its TeX source; null when no formula is selected. */
export function mathCopyText(range: Range): string | null {
  const outer = (node: Node) => (node instanceof Element ? node : node.parentElement)?.closest('[data-math-source]');
  const expanded = range.cloneRange();
  const first = outer(range.startContainer), last = outer(range.endContainer);
  if (first) expanded.setStartBefore(first);
  if (last) expanded.setEndAfter(last);
  const fragment = expanded.cloneContents();
  const formulas = fragment.querySelectorAll<HTMLElement>('[data-math-source]');
  if (!formulas.length) return null;
  for (const element of formulas) element.replaceWith(element.dataset.mathSource ?? '');
  return fragment.textContent ?? '';
}

/** One copy handler per container: formulas copy as their source, everything else as usual. */
export function mathCopy(node: HTMLElement) {
  const onCopy = (event: ClipboardEvent) => {
    const selection = node.ownerDocument.getSelection();
    if (!selection?.rangeCount || !event.clipboardData) return;
    const range = selection.getRangeAt(0);
    if (!node.contains(range.commonAncestorContainer)) return;
    const text = mathCopyText(range);
    if (text === null) return;
    event.clipboardData.setData('text/plain', text);
    event.preventDefault();
  };
  node.addEventListener('copy', onCopy);
  return { destroy: () => node.removeEventListener('copy', onCopy) };
}
