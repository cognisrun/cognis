import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { hscroll, hscrollEdges } from './hscroll';

describe('hscrollEdges', () => {
  it.each([
    [{ scrollLeft: 0, clientWidth: 300, scrollWidth: 300 }, 'none'],
    [{ scrollLeft: 0, clientWidth: 300, scrollWidth: 301 }, 'none'],
    [{ scrollLeft: 0, clientWidth: 300, scrollWidth: 620 }, 'end'],
    [{ scrollLeft: 120, clientWidth: 300, scrollWidth: 620 }, 'both'],
    [{ scrollLeft: 320, clientWidth: 300, scrollWidth: 620 }, 'start'],
    [{ scrollLeft: 319.4, clientWidth: 300, scrollWidth: 620 }, 'start'],
  ])('%j fades %s', (metrics, edges) => {
    expect(hscrollEdges(metrics)).toBe(edges);
  });
});

describe('hscroll action', () => {
  // The browser reports every observed element once before the first paint; tests do it by hand.
  let reportSize: () => void = () => undefined;
  beforeEach(() => {
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { reportSize = callback; }
      observe(): void {}
      disconnect(): void {}
    });
  });
  afterEach(() => { vi.unstubAllGlobals(); });

  function scroller(metrics: { clientWidth: number; scrollWidth: number }): HTMLElement {
    const node = document.createElement('div');
    Object.defineProperty(node, 'clientWidth', { configurable: true, value: metrics.clientWidth });
    Object.defineProperty(node, 'scrollWidth', { configurable: true, value: metrics.scrollWidth });
    return node;
  }

  it('fades the side that has more content and follows the scroll position', () => {
    const node = scroller({ clientWidth: 200, scrollWidth: 500 });
    const action = hscroll(node);
    // Mounting reads no layout: the first measure is the browser's size report.
    expect(node.dataset.hscroll).toBe('none');
    reportSize();
    expect(node.dataset.hscroll).toBe('end');

    node.scrollLeft = 100;
    node.dispatchEvent(new Event('scroll'));
    expect(node.dataset.hscroll).toBe('both');

    node.scrollLeft = 300;
    node.dispatchEvent(new Event('scroll'));
    expect(node.dataset.hscroll).toBe('start');
    action.destroy();
  });

  it('shows no fade when everything fits and again after the text grows', async () => {
    const node = scroller({ clientWidth: 200, scrollWidth: 200 });
    const action = hscroll(node);
    reportSize();
    expect(node.dataset.hscroll).toBe('none');

    Object.defineProperty(node, 'scrollWidth', { configurable: true, value: 400 });
    node.append('a much longer title');
    await Promise.resolve();
    expect(node.dataset.hscroll).toBe('end');
    action.destroy();
  });
});
