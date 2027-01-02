import { beforeAll, describe, expect, it } from 'vitest';
import { MATH_MARKDOWN, mapRenderedMarkdown, renderMarkdown } from '$lib/markdown';
import { toRenderItem } from '$lib/chat-v2/render-adapter';
import type { TimelineItem } from '$lib/chat-v2/types';
import { serializeSelectionRange } from '$lib/selection-copy';
import { loadMath, mathStatus, prose } from './math';

const SAMPLE = String.raw`$$\frac{6}{x+2}+\frac{x+2}{2-x}+\frac{x^2}{x^2-4}=0$$
Podmínky: $x \neq \pm 2$, výsledek: $K=\{8\}$`;

function dom(html: string): HTMLElement {
  const root = document.createElement('div');
  root.innerHTML = html;
  document.body.replaceChildren(root);
  return root;
}

beforeAll(async () => {
  // jsdom has no font loading; the bundled KaTeX fonts are what a browser loads here.
  Object.defineProperty(document, 'fonts', { configurable: true, value: { load: async () => [{}] } });
  await loadMath();
  expect(mathStatus()).toBe('ready');
});

describe('native math in Markdown', () => {
  it('typesets the worksheet sample, including the braces of a set', () => {
    const root = dom(renderMarkdown(SAMPLE, MATH_MARKDOWN));
    expect(root.querySelectorAll('.math-display .katex-display')).toHaveLength(1);
    expect(root.querySelectorAll('.math-inline .katex')).toHaveLength(2);
    expect(root.querySelectorAll('mfrac')).toHaveLength(3);
    const set = root.querySelectorAll('.math-inline')[1].querySelector('annotation')!.textContent;
    expect(set).toBe(String.raw`K=\{8\}`);
    expect([...root.querySelectorAll('.math-inline')[1].querySelectorAll('mo')].map(mo => mo.textContent)).toEqual(['=', '{', '}']);
    expect(root.querySelector('.math-source')).toBeNull();
    expect(root.innerHTML).not.toContain('COGNISMATH');
  });

  it('keeps amounts, code and escaped dollars as written', () => {
    const root = dom(renderMarkdown('Stojí $5 a $10, `$x$` a \\$7.\n\n```\n$$y$$\n```', MATH_MARKDOWN));
    expect(root.querySelector('.katex')).toBeNull();
    expect(root.textContent).toContain('Stojí $5 a $10, $x$ a $7.');
    expect(root.querySelector('pre')!.textContent!.trim()).toBe('$$y$$');
  });

  it('shows a formula it cannot typeset as escaped source and typesets the rest', () => {
    const root = dom(renderMarkdown(String.raw`Good $x^2$, broken $\frac{1$, evil $\href{javascript:alert(1)}{x}$, tag $\text{<img src=x onerror=alert(1)>}$.`, MATH_MARKDOWN));
    // Markup inside \text is typeset as characters, never parsed as HTML.
    expect(root.querySelectorAll('.math-inline')).toHaveLength(2);
    expect([...root.querySelectorAll('code.math-source')].map(code => code.textContent)).toEqual([
      String.raw`$\frac{1$`, String.raw`$\href{javascript:alert(1)}{x}$`,
    ]);
    expect(root.querySelector('a, img, script')).toBeNull();
  });

  it('leaves text without the math option untouched', () => {
    expect(dom(renderMarkdown('$x$')).textContent!.trim()).toBe('$x$');
  });

  it('renders formulas in user and assistant chat messages', () => {
    for (const role of ['user', 'assistant'] as const) {
      const item = { kind: 'message', id: `m-${role}`, role, content: 'Plocha $x^2$.', stable: true, status: 'completed',
        source_refs: [], sort_key: '1' } as unknown as TimelineItem;
      const rendered = toRenderItem(item);
      expect(rendered?.kind === 'message' && rendered.html).toContain('class="math-inline"');
    }
  });
});

describe('math in chat provenance and copy', () => {
  it('maps every rendered character of a formula to its whole source', async () => {
    const source = 'Plocha $x^2$ a **víc** $$\\frac{1}{2}$$ konec';
    const map = await mapRenderedMarkdown(source);
    const root = dom(renderMarkdown(source, MATH_MARKDOWN));
    expect(map.text).toBe(root.textContent);
    const inline = { start: source.indexOf('$x^2$'), end: source.indexOf('$x^2$') + 5 };
    const display = { start: source.indexOf('$$'), end: source.lastIndexOf('$$') + 2 };
    const formula = root.querySelector('.math-inline')!.textContent!;
    const at = map.text.indexOf(formula);
    expect(map.units.slice(at, at + formula.length).every(unit => unit?.start === inline.start && unit.end === inline.end)).toBe(true);
    const shown = root.querySelector('.math-display')!.textContent!;
    const from = map.text.indexOf(shown);
    expect(map.units.slice(from, from + shown.length).every(unit => unit?.start === display.start && unit.end === display.end)).toBe(true);
    const word = map.units[map.text.indexOf('víc')]!;
    expect(source.slice(word.start, word.end)).toBe('v');
    expect(map.barriers).toEqual([]);
  });

  it('copies formulas as their TeX source through the shared serializer, with blocks and lists kept', () => {
    const root = dom(renderMarkdown('Plocha $x_1^2$ a $y$ konec\n\n- první $z$\n- druhá', MATH_MARKDOWN));
    const range = document.createRange();
    range.selectNodeContents(root);
    const copied = serializeSelectionRange(range);
    expect(copied.plainText).toBe('Plocha $x_1^2$ a $y$ konec\n\n- první $z$\n- druhá');
    expect(copied.markdown).toContain('Plocha $x_1^2$ a $y$ konec');
    expect(copied.html).not.toContain('katex');
    const inside = root.querySelector('.math-inline .katex-html')!;
    range.setStart(inside, 0);
    range.setEnd(root.querySelector('p')!.lastChild!, 3);
    expect(serializeSelectionRange(range).plainText).toBe('$x_1^2$ a $y$ ko');
  });

  it('copies formulas from a selection across chat messages', () => {
    const root = dom(['První $a$.', 'Druhá $$b$$ konec.'].map(text =>
      `<div data-timeline-item-id="m">${renderMarkdown(text, MATH_MARKDOWN)}</div>`).join(''));
    const range = document.createRange();
    range.setStart(root.querySelector('.math-inline .katex-html')!, 0);
    range.setEnd(root.querySelector('.math-display .katex-html')!, 0);
    expect(serializeSelectionRange(range).plainText).toBe('$a$.\n\nDruhá $$b$$');
  });
});

describe('math markers stay out of the output', () => {
  it('restores the text of a formula or an escaped dollar in attributes', () => {
    const image = dom(renderMarkdown(String.raw`![Cost \$5 and $x$](https://example.org/chart.png)`, MATH_MARKDOWN));
    expect(image.innerHTML).not.toContain('COGNISMATH');
    expect(image.querySelector('img')!.getAttribute('alt')).toBe('Cost $5 and $x$');
  });

  it('keeps math in a code span across lines as text', () => {
    const root = dom(renderMarkdown('Kód `a\n$x$ b` konec', MATH_MARKDOWN));
    expect(root.innerHTML).not.toContain('COGNISMATH');
    expect(root.querySelector('.katex')).toBeNull();
    expect(root.querySelector('code')!.textContent).toContain('$x$');
  });

  it('shows the source of a marker that ends up in code or an attribute', () => {
    const html = prose(String.raw`$x$ \$`, text => `<pre title="${text}"><code>${text}</code></pre>`);
    expect(html).toBe('<pre title="$x$ $"><code>$x$ $</code></pre>');
  });
});
