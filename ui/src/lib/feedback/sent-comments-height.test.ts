import { describe, expect, it } from 'vitest';
import { estimateSentCommentsHeight } from './sent-comments-height';

// Heights measured in Chromium on the rendered list (root font 14px): margin 7, items and 5.25 gaps.
describe('estimateSentCommentsHeight', () => {
  const sizes = { count: 2, layout: [[0, 27, 9, 0], [0, 97, 54, 1]] };

  it('matches a narrow list whose long quote wraps', () => {
    expect(estimateSentCommentsHeight(sizes, 344, 14)).toBeCloseTo(7 + 45.8 + 5.25 + 73.8, 0);
  });

  it('matches a wide list whose quotes fit on one line', () => {
    expect(estimateSentCommentsHeight(sizes, 558, 14)).toBeCloseTo(7 + 45.8 + 5.25 + 59.8, 0);
  });
});
