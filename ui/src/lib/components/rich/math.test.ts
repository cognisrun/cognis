import { expect, test } from 'vitest';
import cases from '../../../../../tests/fixtures/rich_math.json';
import linear from '../../../../../tests/fixtures/rich_math_linear.json';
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

/** Least process CPU time of a few scans, in seconds: immune to waiting for other processes. */
function scanSeconds(text: string): number {
  let best = Infinity;
  for (let i = 0; i < 3; i++) {
    const started = process.cpuUsage();
    scan(text);
    const used = process.cpuUsage(started);
    best = Math.min(best, (used.user + used.system) / 1e6);
  }
  return best;
}

// Units that, repeated on one line, once made the scanner quadratic; shared with the Python tests.
for (const unit of linear) {
  test(`scan time grows linearly with a long line of ${JSON.stringify(unit)}`, () => {
    const line = (size: number) => unit.repeat(Math.ceil(size / unit.length) + 1).slice(0, size);
    scan(line(10_000)); // warm up the JIT so both sizes run the same code
    const small = scanSeconds(line(10_000)), large = scanSeconds(line(80_000));
    // Eight times the text takes about eight times the time; a quadratic scan takes 64.
    expect(large).toBeLessThan(24 * Math.max(small, 0.0005));
  }, 120_000);
}
