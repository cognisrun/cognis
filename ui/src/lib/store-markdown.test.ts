import { describe, expect, it } from 'vitest';
import { renderPackageMarkdown } from './store-markdown';

const dom = (html: string): HTMLElement => {
  const root = document.createElement('div');
  root.innerHTML = html;
  return root;
};
const loads = (root: HTMLElement) => root.querySelectorAll('img, picture, source, video, audio, iframe, embed, object, svg image');

const written = [
  '![tracking pixel](https://tracker.example.org/pixel.png)',
  '![by reference][one]\n\n[one]: https://tracker.example.org/ref.png',
  '[![linked image](https://tracker.example.org/badge.svg)](https://example.org/docs)',
  '<img src="https://tracker.example.org/raw.png" alt="raw">',
  '<img src=//tracker.example.org/raw.png>',
  '![relative](media/screenshot.png)',
  '<iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ" width="560" height="315"></iframe>',
];

describe('markdown written by a package publisher', () => {
  it.each(written)('loads nothing from anywhere: %s', (markdown) => {
    const root = dom(renderPackageMarkdown(markdown, 'instance'));
    expect(loads(root)).toHaveLength(0);
    // Nothing in the result can fetch anything: raw HTML stays visible text, not an element with a source.
    expect(root.querySelectorAll('[src], [srcset], [data], [poster], [href^="data:"]')).toHaveLength(0);
  });

  it('keeps the alt text of an image, and its link, as text', () => {
    const root = dom(renderPackageMarkdown('Before ![tracking pixel](https://tracker.example.org/pixel.png) after', 'instance'));
    expect(root.textContent).toContain('Before tracking pixel after');
    const linked = dom(renderPackageMarkdown('[![linked image](https://tracker.example.org/badge.svg)](https://example.org/docs)', 'instance'));
    const link = linked.querySelector('a');
    expect(link?.getAttribute('href')).toBe('https://example.org/docs');
    expect(link?.textContent).toContain('linked image');
  });

  it('still renders formatting and opens links safely', () => {
    const root = dom(renderPackageMarkdown('## Notes\n\n- **bold** item\n- a [link](https://example.org/x)', 'instance'));
    expect(root.querySelector('h2')?.textContent).toBe('Notes');
    expect(root.querySelector('strong')?.textContent).toBe('bold');
    const link = root.querySelector('a');
    expect(link?.getAttribute('target')).toBe('_blank');
    expect(link?.getAttribute('rel')).toBe('noopener noreferrer');
  });

  it('does not leak into the rendering of text written by Cognis itself', () => {
    const markdown = '![logo](https://cdn.example.org/logo.png)';
    // The same text rendered for an instance package first must not decide how a bundled one renders.
    expect(loads(dom(renderPackageMarkdown(markdown, 'instance')))).toHaveLength(0);
    const bundled = dom(renderPackageMarkdown(markdown, 'bundled'));
    expect(bundled.querySelector('img')?.getAttribute('src')).toBe('https://cdn.example.org/logo.png');
  });
});
