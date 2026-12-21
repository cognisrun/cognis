const commands = new Set(String.raw`frac sqrt int sum prod lim infty pi alpha beta gamma delta theta lambda mu sigma omega phi rho Delta Sigma Omega pm mp times div cdot le ge leq geq neq approx sin cos tan log ln exp to rightarrow partial nabla mathrm mathbb text begin end , ; ! : \ `.trim().split(' '));

export function tokens(text: string) {
  const scan = /^ {0,3}(`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:^ {0,3}\1[ \t]*$|(?![\s\S]))|^(?: {4}|\t|\[[^\n]*\]:)[^\n]*|(`+)[^\n]*?\2|<[^>\n]*>|\]\((?:[^()\n]|\([^()\n]*\))*\)|\\\\|\\[([]|^\$\$$/gm;
  const found: {start:number; end:number; tex:string; displayMode:boolean}[] = [];
  let match;
  while ((match = scan.exec(text))) {
    if (!['\\(', '\\[', '$$'].includes(match[0])) continue;
    const displayMode = match[0] !== '\\(';
    const start = match.index;
    const stop = text.indexOf(match[0] === '$$' ? '$$' : displayMode ? '\\]' : '\\)', scan.lastIndex);
    if (stop < 0 || found.length >= 32) throw Error('Invalid math');
    let tex = text.slice(scan.lastIndex, stop);
    const end = scan.lastIndex = stop + 2;
    if (displayMode) {
      if ((start && text[start-1] !== '\n') || (end < text.length && text[end] !== '\n')
        || !tex.startsWith('\n') || !tex.endsWith('\n')) throw Error('Invalid display');
      tex = tex.slice(1, -1);
    } else if (tex.includes('\n')) throw Error('Invalid inline');
    if (!tex.trim() || tex.length > 512 || /[^a-zA-Z0-9+*/.,:;=!?(){}\[\]^_ |\\&'\n-]/.test(tex)) throw Error('Invalid expression');
    let depth = 0;
    for (const c of tex) {
      if (c === '{') depth++;
      if (c === '}') depth--;
      if (depth < 0 || depth > 16) throw Error('Invalid depth');
    }
    if (depth) throw Error('Unclosed group');
    for (const cmd of tex.matchAll(/\\([a-zA-Z]+|[\s\S]|$)/g)) {
      if (!commands.has(cmd[1]) || (['begin','end'].includes(cmd[1])
        && !/^\{(?:p|b)?matrix\}/.test(tex.slice(cmd.index! + cmd[0].length)))) throw Error('Unsupported command');
    }
    found.push({start,end,tex,displayMode});
  }
  return found;
}

let engine: typeof import('katex').default | undefined;
let loading: Promise<void> | undefined;
export function loadMath() {
  return loading ??= import('./math-engine').then(async module => {
    if (module?.default?.version !== '0.19.1') throw Error('Missing KaTeX');
    for (const face of ['16px KaTeX_Main', 'italic 16px KaTeX_Math']) {
      if (!(await document.fonts.load(face)).length) throw Error('Missing math font');
    }
    engine = module.default;
  });
}

export function prose(text: string, render: (s: string) => string, cs: boolean, failed = false) {
  try {
    if (failed) throw Error('Unavailable');
    if (!engine) return render(text);
    const prefix = 'COGNISMATH' + crypto.getRandomValues(new Uint32Array(4)).join('X');
    const replacements = new Map<string,string>();
    let source = '', offset = 0;
    for (const {start,end,tex,displayMode} of tokens(text)) {
      const marker = `${prefix}X${start}Z`;
      const value = engine.renderToString(tex, {displayMode, output:'htmlAndMathml', trust:false,
        strict:'error', throwOnError:true, maxSize:10, maxExpand:100, macros:{}});
      if (new TextEncoder().encode(value).length > 65536) throw Error('Oversized math');
      replacements.set(marker, value);
      source += text.slice(offset, start) + marker;
      offset = end;
    }
    const template = document.createElement('template');
    template.innerHTML = render(source + text.slice(offset));
    const walker = document.createTreeWalker(template.content, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode as Text);
    for (const node of nodes) {
      if (node.parentElement?.closest('pre,code,script,style,textarea')) continue;
      const parts = node.data.split(new RegExp(`(${prefix}X\\d+Z)`, 'g'));
      if (parts.length === 1) continue;
      node.replaceWith(...parts.map(part => {
        const markup = replacements.get(part);
        if (!markup) return document.createTextNode(part);
        const span = document.createElement('span');
        span.innerHTML = markup;
        const inline = span.querySelector<HTMLElement>(':scope > .katex');
        if (inline) {
          inline.style.display = 'inline-block';
          inline.style.whiteSpace = 'nowrap';
        }
        return span;
      }));
    }
    return template.innerHTML;
  } catch {
    return (cs ? 'Vzorec není dostupný: ' : 'Formula unavailable: ') + escapeText(text);
  }
}

export function escapeText(text: string) {
  return text.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
}
