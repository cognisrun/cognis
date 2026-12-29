import { describe, expect, it } from 'vitest';

import { releaseVelocity } from './dom';
import { sheetOffset, shouldDismissSheet, startsSheetDrag } from './sheet-drag';

describe('sheet drag decisions', () => {
  it('closes past a quarter of the height and springs back below it', () => {
    expect(shouldDismissSheet(201, 800, 0)).toBe(true);
    expect(shouldDismissSheet(199, 800, 0)).toBe(false);
    expect(shouldDismissSheet(0, 800, 2)).toBe(false);
  });

  it('closes on a fast downward flick even over a short distance', () => {
    expect(shouldDismissSheet(40, 800, 0.9)).toBe(true);
    expect(shouldDismissSheet(40, 800, 0.3)).toBe(false);
  });

  it('measures the flick over the last moments of the drag only', () => {
    const slowThenStop = [{ x: 0, y: 0, t: 0 }, { x: 0, y: 300, t: 100 }, { x: 0, y: 300, t: 400 }, { x: 0, y: 302, t: 450 }];
    expect(releaseVelocity(slowThenStop)).toBeLessThan(0.1);
    const flick = [{ x: 0, y: 0, t: 0 }, { x: 0, y: 20, t: 20 }, { x: 0, y: 60, t: 50 }];
    expect(releaseVelocity(flick)).toBeCloseTo(1.2, 5);
    expect(releaseVelocity([])).toBe(0);
  });

  it('lets scrolled content scroll and drags it only down from its top', () => {
    expect(startsSheetDrag('content', 120, 0, 30)).toBe(false);
    expect(startsSheetDrag('content', 0, 0, 30)).toBe(true);
    expect(startsSheetDrag('content', 0, 0, -30)).toBe(false);
    expect(startsSheetDrag('surface', 120, 0, 30)).toBe(true);
    expect(startsSheetDrag('surface', 0, 0, -30)).toBe(true);
  });

  it('waits for the touch to move, and never drags a mostly horizontal gesture', () => {
    expect(startsSheetDrag('surface', 0, 2, 3)).toBeNull();
    expect(startsSheetDrag('surface', 0, 40, 12)).toBe(false);
    expect(startsSheetDrag('content', 0, -30, 20)).toBe(false);
  });

  it('follows a downward finger 1:1 and resists an upward one to a few pixels', () => {
    expect(sheetOffset(120)).toBe(120);
    expect(sheetOffset(-4)).toBeLessThan(0);
    expect(sheetOffset(-4)).toBeGreaterThan(-4);
    expect(sheetOffset(-1000)).toBeGreaterThan(-20);
  });
});
