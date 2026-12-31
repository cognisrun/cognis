import { describe, expect, it } from 'vitest';
import { agentToFormState, formStateToPayload } from '$lib/agents';
import { ruleChoice, ruleNote, ruleOptions, rulesWithChoices } from '$lib/executor-rules';
import type { Agent, ExecutorConfig } from '$lib/types/api';

const executors = [
  { executor_id: 'exec-home', name: 'Home', labels: { place: 'home' }, available: true },
  { executor_id: 'exec-isolated', name: 'Isolated', labels: { place: 'isolated' }, available: false }
] as unknown as ExecutorConfig[];

const simple = { when: { audience: ['shared'] }, executor_id: 'exec-isolated' };
const combined = { when: { audience: ['federated', 'contacts'] }, executor_selector: { place: 'isolated' } };
const additional = {
  when: { audience: ['federated', 'contacts'] },
  executor_id: 'exec-isolated',
  additional_executors: [{ executor_id: 'exec-home', description: 'Has the tools' }]
};

function storedExecution(rules: unknown[] | undefined, choices = {}): Record<string, unknown> {
  const form = agentToFormState({
    agent_id: 'a', name: 'A', agent_type: 'primary', execution: { executor_id: 'exec-home', executor_rules: rules }
  } as unknown as Agent);
  form.executorRuleChoices = choices;
  return JSON.parse(JSON.stringify(formStateToPayload(form).execution));
}

describe('executor rules in the agent editor', () => {
  it('reads one choice for each audience', () => {
    const rules = [simple, combined];
    expect(ruleChoice(rules, 'shared')).toBe('executor:exec-isolated');
    expect(ruleChoice(rules, 'federated')).toBe('label:["place","isolated"]');
    expect(ruleChoice([simple], 'contacts')).toBe('');
    expect(ruleChoice([additional], 'contacts')).toBe('agent');
    expect(ruleChoice([{ ...combined, executor_selector: { place: 'isolated', os: 'linux' } }], 'contacts')).toBe('agent');
  });

  it('does not send rules it was not asked to change, so an old page cannot restore them', () => {
    expect(storedExecution([additional, simple])).not.toHaveProperty('executor_rules');
    expect(storedExecution(undefined)).not.toHaveProperty('executor_rules');
  });

  it('changes one audience and leaves the others of the same rule alone', () => {
    expect(rulesWithChoices([additional, simple], { contacts: 'executor:exec-home' })).toEqual([
      { ...additional, when: { audience: ['federated'] } },
      simple,
      { when: { audience: ['contacts'] }, executor_id: 'exec-home' }
    ]);
  });

  it('removes the last rule with an empty list, which the server needs to forget it', () => {
    expect(storedExecution([simple], { shared: '' }).executor_rules).toEqual([]);
  });

  it('leaves out a rule that could no longer apply', () => {
    const later = { when: { audience: ['shared', 'contacts'] }, executor_id: 'exec-home' };
    expect(rulesWithChoices([simple, later], { contacts: 'label:["place","home"]' })).toEqual([
      simple,
      { when: { audience: ['contacts'] }, executor_selector: { place: 'home' } }
    ]);
  });

  it('offers executors and labels, and a stored choice that no executor offers any more', () => {
    expect(ruleOptions([], 'shared', executors).map((option) => option.label)).toEqual([
      'Same as usual', 'Home', 'Isolated', 'Label place=home', 'Label place=isolated'
    ]);
    const gone = { when: { audience: ['shared'] }, executor_id: 'exec-gone' };
    expect(ruleOptions([gone], 'shared', executors).at(-1)).toEqual({ value: 'executor:exec-gone', label: 'exec-gone' });
    expect(ruleOptions([additional], 'contacts', executors).at(-1)).toEqual({ value: 'agent', label: 'Isolated + 1 more' });
  });

  it('says only what needs attention', () => {
    expect(ruleNote([], 'shared', '', executors)).toBe('');
    expect(ruleNote([], 'shared', 'executor:exec-home', executors)).toBe('');
    expect(ruleNote([], 'shared', 'executor:exec-isolated', executors)).toBe('Not available now.');
    expect(ruleNote([], 'shared', 'label:["place","isolated"]', executors)).toBe('No executor with this label is available now.');
    expect(ruleNote([additional], 'contacts', 'agent', executors)).toBe('Set up by an agent. It can also use Home.');
  });
});
