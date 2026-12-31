import { render } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';
import { portal } from '$lib/actions/portal';
import { linkPreviews } from '$lib/cognis-links';
import MarkdownBlock from '$lib/components/rich/blocks/MarkdownBlock.svelte';
import { plainDiagram } from '$lib/components/rich/mermaid-presentation';
import { tileUrlTemplate } from '$lib/components/rich/map/map';
import { renderMarkdown } from '$lib/markdown';
import { richMediaDisplayUrl } from '$lib/rich-deliverable';
import { registerCognisRefElement } from './cognis-ref-element';
import { foreignHtml } from './foreign-html';

describe('what another instance wrote', () => {
  it.each([
    'flowchart LR\n  A[Start<br/>here] --> B{Is it done?}\n  B -- yes & no --> C((End))',
    'sequenceDiagram\n  Alice->>Bob: Hello, how are you?\n  Note over Alice,Bob: a < b',
    'classDiagram\n  class Shape {\n    <<interface>>\n    draw()\n  }\n  Shape <|-- Circle',
    'erDiagram\n  CUSTOMER ||--o{ ORDER : places',
    'pie title Crops\n  "Beans" : 40\n  "Kale" : 60',
    'flowchart LR\n  A --- B\n  classDef done fill:#0a0,stroke:#333',
  ])('draws an ordinary diagram: %s', source => { expect(plainDiagram(source)).toBe(true); });

  it.each([
    'flowchart LR\n  A@{ img: "https://evil.example.net/x.png" }',
    'flowchart LR\n  A["<img src=x>"]',
    'flowchart LR\n  A["<<img src=x>"]',
    'flowchart LR\n  A["<IMG src=x>"]',
    'flowchart LR\n  A["&#60;img src=x&#62;"]',
    'flowchart LR\n  style A background:url(https://evil.example.net)',
    'flowchart LR\n  style A background:u\\72l(https://evil.example.net)',
    '%%{init: {"themeCSS": "x"}}%%\nflowchart LR',
    '%% a comment\n  %% {init: {}}%%\nflowchart LR',
    '---\nconfig:\n  themeCSS: x\n---\nflowchart LR',
    'flowchart LR\n  A --> B\n  click A "/settings"',
    'sequenceDiagram\n  link Alice: Page @ https://evil.example.net',
    'C4Context\n  Person(a, "A", $link="https://evil.example.net")',
  ])('leaves one that loads, links or configures as text: %s', source => { expect(plainDiagram(source)).toBe(false); });

  it('puts the policy before a page and leaves no link element in it', () => {
    const page = foreignHtml('<LINK rel=preconnect href=//evil.example.net><p>Text</p><link/rel=preconnect>');
    expect(page.indexOf('Content-Security-Policy')).toBeLessThan(page.indexOf('<x-'));
    expect(page).toContain("default-src 'none'");
    const parsed = new DOMParser().parseFromString(page, 'text/html');
    expect(parsed.querySelectorAll('link')).toHaveLength(0);
    expect(parsed.querySelector('p')?.textContent).toBe('Text');
  });

  it('writes no value of a block into the HTML of a heading or link unescaped', () => {
    const hostile = '"><img src="https://evil.example.net/x.png">';
    for (const title of [undefined, 'Title']) {
      const { container } = render(MarkdownBlock, { block: {
        type: 'markdown', title, content: '## One\n\n## Two\n\n[go](#one)', __publication_anchor: hostile,
        __publication_markdown_headings: [0, 1].map(index => ({ index, anchor: hostile })), __publication_link_targets: { one: hostile },
      } });
      expect(container.querySelector('img')).toBeNull();
      expect(container.querySelector('h2')?.id).toBe(hostile);
    }
  });

  it('keeps a link to a heading that is called like a property of every object', () => {
    const { container } = render(MarkdownBlock, { block: { type: 'markdown', content: '## A\n\n[go](#constructor)', __publication_anchor: 'a' } });
    expect(container.querySelector('a')?.getAttribute('href')).toBe('#constructor');
  });

  it('names nothing here by an ID in it, also in an overlay outside of the document', async () => {
    registerCognisRefElement();
    const resolve = vi.spyOn(linkPreviews, 'resolve').mockResolvedValue({ available: false } as never);
    const text = `<div class="overlay">${renderMarkdown(`See dlv_${'0a'.repeat(16)}.`)}</div>`;
    const places = [document.createElement('section'), document.createElement('section')];
    places[1].dataset.foreignInstance = 'a.example.org';
    const asked = [];
    for (const place of places) {
      document.body.append(place);
      place.innerHTML = text;
      expect(place.querySelector('cognis-ref')).not.toBeNull();
      const moved = portal(place.querySelector<HTMLElement>('.overlay')!);
      await Promise.resolve();
      asked.push(resolve.mock.calls.length);
      moved.destroy();
      place.remove();
    }
    // Local content asks. Foreign content adds nothing to that.
    expect(asked[0]).toBeGreaterThan(0);
    expect(asked[1]).toBe(asked[0]);
    resolve.mockRestore();
  });

  it('sizes pictures and finds map tiles on the routes of a shared item', () => {
    const route = '/api/v1/federation/items/fit_1/document';
    expect(tileUrlTemplate(key => `${route}/media/${key}`)).toBe(`${route}/map-tiles/{z}/{x}/{y}.png`);
    expect(richMediaDisplayUrl(`${route}/media/media_0a`, 320)).toBe(`${route}/media/media_0a?w=320`);
  });
});
