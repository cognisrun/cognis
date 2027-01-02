import { expect, test } from 'vitest';
import cases from '../../../../../tests/fixtures/rich_math.json';
import { scan, tokens, UNCLOSED, type MathToken } from './math';

function kind(token: MathToken): string {
  if (token.kind === 'escape') return 'escape';
  if (token.error === UNCLOSED) return 'unclosed';
  return token.error ? 'invalid' : 'math';
}

// The shared fixture: accepted TeX and, where given, every token's boundaries and kind.
for (const [source, expected, spans] of cases as unknown as [string, string[] | null, [number, number, string][]?][]) {
  test(`math: ${source}`, () => {
    if (!expected) expect(() => tokens(source)).toThrow();
    else expect(tokens(source).map(t => t.tex)).toEqual(expected);
    if (spans) expect(scan(source).map(t => [t.start, t.end, kind(t)])).toEqual(spans);
  });
}
