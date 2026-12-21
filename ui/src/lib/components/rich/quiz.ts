import { writable, type Writable } from 'svelte/store';
import type { RichViewerContext } from './viewer-context';

type Option = { id: string; label: string };
export type Question = {
  id: string;
  prompt: string;
  options?: Option[];
  kind: 'single' | 'multiple' | 'ordering' | 'numeric' | 'short';
  solution64: string;
};
export type Quiz = { id: string; title: string; questions: Question[]; math?: boolean };
type Solution = {
  answer: string | string[];
  explanation: string;
  tolerance?: string;
  match?: 'normalized' | 'exact';
};
export type Response = {
  value: string;
  selected: string[];
  arranged: boolean;
  error?: string;
  result?: { correct: boolean; explanation: string; answer: string };
};
export function blank(quiz: Quiz): Response[] {
  return quiz.questions.map(q => ({
    value: '', selected: q.kind === 'ordering' ? q.options!.map(o => o.id) : [], arranged: false
  }));
}

// Share only between mounts in this reader (e.g. moving to fullscreen).
const attempts = new WeakMap<RichViewerContext, {
  revision: string; blocks: Map<string, Writable<Response[]>>;
}>();
export function attempt(viewer: RichViewerContext | undefined, revision: string, quiz: Quiz) {
  if (!viewer) return writable(blank(quiz));
  let state = attempts.get(viewer);
  if (state?.revision !== revision) {
    state = { revision, blocks: new Map() };
    attempts.set(viewer, state);
  }
  const store = state.blocks.get(quiz.id) ?? writable(blank(quiz));
  state.blocks.set(quiz.id, store);
  return store;
}

function decimal(input: string, cs: boolean): bigint | null {
  const text = cs ? input.trim().replace(',', '.') : input.trim();
  if (!/^-?\d{1,12}(?:\.\d{1,9})?$/.test(text)) return null;
  const [whole, fraction = ''] = text.split('.');
  return BigInt(whole + fraction.padEnd(9, '0'));
}

export function instruction(q: Question, cs: boolean) {
  return {
    single: cs ? 'Vyber jednu možnost.' : 'Choose one.',
    multiple: cs ? 'Vyber všechny správné možnosti.' : 'Select all that apply.',
    short: cs ? 'Napiš odpověď.' : 'Enter an answer.',
    numeric: cs ? 'Zadej číslo bez oddělovačů tisíců.' : 'Enter a number without grouping.',
    ordering: cs ? 'Seřaď možnosti nebo potvrď pořadí.' : 'Arrange the items or confirm the order.'
  }[q.kind];
}

export function solution(q: Question, cs: boolean) {
  const bytes = Uint8Array.from(atob(q.solution64), c => c.charCodeAt(0));
  const key: Solution = JSON.parse(new TextDecoder().decode(bytes));
  const answers = Array.isArray(key.answer) ? key.answer : [key.answer];
  let answer = answers.join(' / ');
  if (q.options) {
    answer = answers.map(id => q.options!.find(o => o.id === id)!.label)
      .join(q.kind === 'ordering' ? ' → ' : ', ');
  } else if (q.kind === 'numeric') {
    answer += ` ± ${key.tolerance}`;
    if (cs) answer = answer.replaceAll('.', ',');
  }
  return { key, answers, answer };
}

export function check(q: Question, response: Response, cs: boolean): Response {
  if (response.result) return response;
  const { value, selected, arranged } = response;
  const valid = q.kind === 'ordering' ? arranged : q.kind === 'multiple' ? selected.length > 0
    : q.kind === 'numeric' ? decimal(value, cs) !== null : !!value.trim();
  if (!valid) return { ...response, error: instruction(q, cs) };
  const { key, answers, answer } = solution(q, cs);
  let correct: boolean;
  switch (q.kind) {
    case 'single': correct = value === answers[0]; break;
    case 'multiple':
      correct = answers.length === selected.length && answers.every(id => selected.includes(id));
      break;
    case 'ordering':
      correct = answers.length === selected.length && answers.every((id, i) => selected[i] === id);
      break;
    case 'numeric': {
      const difference = decimal(value, cs)! - decimal(answers[0], false)!;
      correct = (difference < 0n ? -difference : difference) <= decimal(key.tolerance!, false)!;
      break;
    }
    case 'short': {
      const normalize = (v: string) => key.match === 'exact' ? v
        : v.normalize('NFC').trim().replace(/\s+/gu, ' ').toLocaleLowerCase(cs ? 'cs' : 'en');
      correct = answers.some(v => normalize(v) === normalize(value));
    }
  }
  return { ...response, error: '', result: { correct, answer, explanation: key.explanation } };
}
