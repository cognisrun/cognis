import { expect, test } from 'vitest';
import cases from '../../../../../tests/fixtures/rich_math.json';
import { tokens } from './math';

for (const [source, expected] of cases) {
  test(`math: ${source}`, () => {
    if (typeof source !== 'string') throw Error('Invalid fixture');
    if (!expected) expect(() => tokens(source)).toThrow();
    else expect(tokens(source).map(t => t.tex)).toEqual(expected);
  });
}
