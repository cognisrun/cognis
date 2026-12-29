import { describe, expect, it } from 'vitest';
import { placeBelowOrAbove } from './anchored-placement';

const viewport = { width: 1000, height: 800 };
const size = { width: 300, height: 200 };

describe('placeBelowOrAbove', () => {
  it('goes below the line that ends the anchor', () => {
    const anchor = [{ left: 100, top: 100, width: 400, height: 20 }, { left: 60, top: 124, width: 120, height: 20 }];
    expect(placeBelowOrAbove(anchor, size, viewport)).toEqual({ left: 60, top: 150, arrow: { side: 'top', x: 16 } });
  });

  it('flips above the first line when it does not fit below', () => {
    const anchor = [{ left: 100, top: 600, width: 200, height: 20 }, { left: 100, top: 624, width: 80, height: 20 }];
    expect(placeBelowOrAbove(anchor, size, viewport)).toEqual({ left: 100, top: 394, arrow: { side: 'bottom', x: 16 } });
  });

  it('points the arrow at the anchor when the panel is pushed left of it', () => {
    const anchor = [{ left: 900, top: 100, width: 40, height: 20 }];
    // The panel is clamped to 692..992; the anchor's first 24 px centre at 912 is 220 px into it.
    expect(placeBelowOrAbove(anchor, size, viewport)).toEqual({ left: 692, top: 126, arrow: { side: 'top', x: 220 } });
  });

  it('stays inside the viewport when it fits neither side, and clamps horizontally', () => {
    const anchor = [{ left: 900, top: 100, width: 80, height: 20 }];
    const tall = { width: 300, height: 760 };
    expect(placeBelowOrAbove(anchor, tall, viewport)).toEqual({ left: 692, top: 32, arrow: null });
  });

  it('pins to the top edge when the anchor scrolled above the viewport', () => {
    const anchor = [{ left: 100, top: -400, width: 200, height: 20 }];
    expect(placeBelowOrAbove(anchor, size, viewport)).toEqual({ left: 100, top: 8, arrow: null });
  });

  it('pins to the bottom edge when the anchor is below the viewport', () => {
    const anchor = [{ left: 100, top: 1200, width: 200, height: 20 }];
    expect(placeBelowOrAbove(anchor, size, viewport)).toEqual({ left: 100, top: 592, arrow: null });
  });

  it('stays inside a window that does not start at the viewport origin', () => {
    // A DOMRect keeps its fields on the prototype; the window spans x 400..800, y 100..700.
    class Rect { get left() { return 650; } get top() { return 300; } get width() { return 40; } get height() { return 20; } }
    const area = { left: 400, top: 100, width: 400, height: 600 };
    expect(placeBelowOrAbove([new Rect()], { width: 320, height: 90 }, area))
      .toEqual({ left: 472, top: 326, arrow: { side: 'top', x: 190 } });
    // Anchored near the window's bottom edge it flips above, still inside the window.
    class Low { get left() { return 650; } get top() { return 640; } get width() { return 40; } get height() { return 20; } }
    expect(placeBelowOrAbove([new Low()], { width: 320, height: 90 }, area).top).toBe(544);
  });

  it('never goes above the viewport when the anchor line is partly cut off at the top', () => {
    const anchor = [{ left: 100, top: -30, width: 200, height: 20 }, { left: 100, top: -6, width: 200, height: 20 }];
    expect(placeBelowOrAbove(anchor, size, viewport).top).toBe(20);
  });
});
