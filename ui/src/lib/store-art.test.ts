import { describe, expect, it } from 'vitest';
import { ACCENT_ART, accentTone, contrastRatio, inkFor } from './store-art';

describe('listing art', () => {
  it('keeps white text readable (WCAG AA, 4.5:1) on every accent', () => {
    for (const [name, rgb] of Object.entries(ACCENT_ART)) {
      expect(contrastRatio(rgb, [255, 255, 255]), name).toBeGreaterThanOrEqual(4.5);
      expect(accentTone(name).ink, name).toBe('light');
    }
  });

  it('is the same colour whatever the theme, and neutral for a missing or unknown accent', () => {
    expect(accentTone('blue')).toEqual({ background: 'rgb(31 78 140)', ink: 'light' });
    expect(accentTone('Blue')).toEqual(accentTone('blue'));
    expect(accentTone(null)).toEqual({ background: 'rgb(58 70 84)', ink: 'light' });
    expect(accentTone('chartreuse')).toEqual(accentTone(null));
    // Any string is a valid manifest accent, including names every object has.
    for (const name of ['constructor', '__proto__', 'toString', 'hasOwnProperty']) expect(accentTone(name), name).toEqual(accentTone(null));
  });

  it('picks dark ink on a light banner edge and white on a dark one', () => {
    expect(inkFor([250, 236, 200])).toBe('dark');
    expect(inkFor([255, 255, 255])).toBe('dark');
    expect(inkFor([20, 40, 80])).toBe('light');
  });
});
