import { describe, expect, it } from 'vitest';

import { genieTransform } from './window-motion';

describe('genieTransform', () => {
  it('moves the window centre onto the tile centre and scales it to the tile width', () => {
    // A 800x600 window centred at (500, 400) aimed at an 80 px tile centred at (140, 880).
    const transform = genieTransform({ x: 100, y: 100, width: 800, height: 600 }, { x: 100, y: 840, width: 80, height: 80 });
    expect(transform).toBe('translate(-360px, 480px) scale(0.1)');
  });

  it('never collapses to nothing', () => {
    expect(genieTransform({ x: 0, y: 0, width: 4000, height: 10 }, { x: 0, y: 0, width: 1, height: 1 })).toContain('scale(0.04)');
  });
});
