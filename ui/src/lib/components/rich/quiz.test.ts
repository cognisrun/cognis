import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { expect, it } from 'vitest';
import { blank, check, type Question, type Quiz, type Response } from './quiz';

const source = JSON.parse(readFileSync(resolve('../tests/fixtures/rich_quiz.json'), 'utf8'));
const quiz: Quiz = {
  ...source,
  questions: source.questions.map(({ solution, ...q }: Question & { solution: unknown }) =>
    ({ ...q, solution64: Buffer.from(JSON.stringify(solution)).toString('base64') }))
};
function grade(i: number, patch: Partial<Response>, cs = false) {
  return check(quiz.questions[i], { ...blank(quiz)[i], ...patch }, cs);
}
it('reveals only on a complete check, and locks wrong attempts too', () => {
  for (const q of quiz.questions) {
    expect(check({ ...q, solution64: '!' }, blank(quiz)[0], false).result).toBeUndefined();
  }
  const wrong = grade(0, { value: 'x' });
  expect(wrong.result).toEqual({ correct: false, answer: 'Four', explanation: 'Four splits into pairs.' });
  expect(grade(0, { ...wrong, value: 'y' }).result?.correct).toBe(false);
  expect(grade(1, { selected: ['z','x'] }).result?.correct).toBe(true);
  expect(grade(1, { selected: ['x'] }).result?.correct).toBe(false);
  expect(grade(4, { arranged: true }).result?.correct).toBe(false);
  expect(grade(4, { arranged: true, selected: ['y','x'] }).result?.correct).toBe(true);
});
it('compares exact decimal bounds and rejects ambiguous or invalid inputs', () => {
  for (const value of ['0.32','0.34','0,34']) expect(grade(2, { value }, true).result?.correct).toBe(true);
  expect(grade(2, { value: '0.340000001' }).result?.correct).toBe(false);
  for (const value of ['0,33','1 234','NaN','Infinity','1e3','1.2.3','1kg']) {
    expect(grade(2, { value }).result).toBeUndefined();
  }
});
it('normalizes only as requested, preserving accents and punctuation', () => {
  expect(grade(3, { value: '  pRAHa  ' }, true).result?.correct).toBe(true);
  for (const value of ['Práha','Praha.']) expect(grade(3, { value }).result?.correct).toBe(false);
  const exact = { ...quiz.questions[3], solution64: btoa(JSON.stringify({ answer: ['Test'], match: 'exact' })) };
  expect(check(exact, { ...blank(quiz)[3], value: 'test' }, false).result?.correct).toBe(false);
});
