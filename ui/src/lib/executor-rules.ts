/**
 * An agent's executor rules as its editor shows them: one choice for each audience.
 *
 * Agents can write more than the editor offers (several audiences in a rule, several
 * labels, additional executors). Such a rule stays as it is until the person chooses
 * something else for an audience, and then it still applies to its other audiences.
 */
import type { ExecutorConfig } from '$lib/types/api';

export const EXECUTOR_AUDIENCES = ['shared', 'federated', 'contacts'] as const;
export type ExecutorAudience = (typeof EXECUTOR_AUDIENCES)[number];

/** The normal executors of the agent. */
export const SAME_AS_USUAL = '';
/** A rule that only an agent can write. */
export const SET_BY_AGENT = 'agent';

/** Choices made since the rules were loaded. A missing audience keeps its rule. */
export type ExecutorRuleChoices = Partial<Record<ExecutorAudience, string>>;

type Fields = Record<string, unknown>;

function fields(value: unknown): Fields {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Fields) : {};
}

function audiencesOf(rule: unknown): unknown[] {
  const audience = fields(fields(rule).when).audience;
  return Array.isArray(audience) ? audience : [];
}

function ruleFor(rules: unknown[], audience: ExecutorAudience): Fields | null {
  const rule = rules.find((entry) => audiencesOf(entry).includes(audience));
  return rule ? fields(rule) : null;
}

const executorChoice = (executorId: string) => `executor:${executorId}`;
const labelChoice = (key: string, value: string) => `label:${JSON.stringify([key, value])}`;

function labelsOf(binding: Fields): [string, string][] {
  return Object.entries(fields(binding.executor_selector)).map(([key, value]) => [key, String(value)]);
}

function additionalOf(rule: Fields): Fields[] {
  return Array.isArray(rule.additional_executors) ? rule.additional_executors.map(fields) : [];
}

/** What the rules choose for an audience. */
export function ruleChoice(rules: unknown[], audience: ExecutorAudience): string {
  const rule = ruleFor(rules, audience);
  if (!rule) return SAME_AS_USUAL;
  const labels = labelsOf(rule);
  if (additionalOf(rule).length === 0) {
    if (typeof rule.executor_id === 'string' && labels.length === 0) return executorChoice(rule.executor_id);
    if (rule.executor_id == null && labels.length === 1) return labelChoice(...labels[0]);
  }
  return SET_BY_AGENT;
}

/** The rules to store. Untouched rules stay exactly as they are. */
export function rulesWithChoices(rules: unknown[], choices: ExecutorRuleChoices): unknown[] {
  const chosen = EXECUTOR_AUDIENCES.filter((audience) => choices[audience] !== undefined);
  if (chosen.length === 0) return rules;
  const covered = new Set<unknown>();
  const kept: unknown[] = [];
  for (const rule of rules) {
    const audiences = audiencesOf(rule);
    const rest = audiences.filter((audience) => !chosen.includes(audience as ExecutorAudience));
    // A rule left with nobody, or only with people an earlier rule has, can never apply.
    if (audiences.length > 0 && rest.every((audience) => covered.has(audience))) continue;
    for (const audience of rest) covered.add(audience);
    kept.push(rest.length === audiences.length ? rule : { ...fields(rule), when: { ...fields(fields(rule).when), audience: rest } });
  }
  for (const audience of chosen) {
    const choice = choices[audience] ?? SAME_AS_USUAL;
    if (choice.startsWith('executor:')) {
      kept.push({ when: { audience: [audience] }, executor_id: choice.slice('executor:'.length) });
    } else if (choice.startsWith('label:')) {
      const [key, value] = JSON.parse(choice.slice('label:'.length)) as [string, string];
      kept.push({ when: { audience: [audience] }, executor_selector: { [key]: value } });
    }
  }
  return kept;
}

function describeBinding(binding: Fields, executors: ExecutorConfig[]): string {
  if (typeof binding.executor_id === 'string') {
    return executors.find((executor) => executor.executor_id === binding.executor_id)?.name ?? binding.executor_id;
  }
  const labels = labelsOf(binding).map(([key, value]) => `${key}=${value}`);
  return labels.length > 0 ? `Label ${labels.join(', ')}` : 'Not valid';
}

export interface ExecutorRuleOption {
  value: string;
  label: string;
}

/** The choices for an audience, with the stored one also when no executor offers it now. */
export function ruleOptions(
  rules: unknown[],
  audience: ExecutorAudience,
  executors: ExecutorConfig[]
): ExecutorRuleOption[] {
  const labels = new Map<string, string>();
  for (const executor of executors) {
    for (const [key, value] of Object.entries(executor.labels ?? {})) {
      labels.set(labelChoice(key, value), `Label ${key}=${value}`);
    }
  }
  const options: ExecutorRuleOption[] = [
    { value: SAME_AS_USUAL, label: 'Same as usual' },
    ...executors.map((executor) => ({ value: executorChoice(executor.executor_id), label: executor.name })),
    ...[...labels].map(([value, label]) => ({ value, label })).sort((a, b) => a.label.localeCompare(b.label))
  ];
  const stored = ruleChoice(rules, audience);
  const rule = ruleFor(rules, audience);
  if (rule && !options.some((option) => option.value === stored)) {
    const more = additionalOf(rule).length;
    options.push({ value: stored, label: `${describeBinding(rule, executors)}${more ? ` + ${more} more` : ''}` });
  }
  return options;
}

/** One line below a choice, or nothing: what an agent set up, or that nothing can run now. */
export function ruleNote(
  rules: unknown[],
  audience: ExecutorAudience,
  choice: string,
  executors: ExecutorConfig[]
): string {
  if (choice === SAME_AS_USUAL) return '';
  if (choice === SET_BY_AGENT) {
    const also = additionalOf(ruleFor(rules, audience) ?? {}).map((binding) => describeBinding(binding, executors));
    return also.length > 0 ? `Set up by an agent. It can also use ${also.join(', ')}.` : 'Set up by an agent.';
  }
  const matching = choice.startsWith('executor:')
    ? executors.filter((executor) => executorChoice(executor.executor_id) === choice)
    : executors.filter((executor) =>
        Object.entries(executor.labels ?? {}).some(([key, value]) => labelChoice(key, value) === choice)
      );
  if (matching.some((executor) => executor.available)) return '';
  return choice.startsWith('executor:') ? 'Not available now.' : 'No executor with this label is available now.';
}
