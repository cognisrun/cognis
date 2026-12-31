import { describe, expect, it } from 'vitest';
import { remoteActivityLabel } from './remote-activity';

describe('what an agent of another instance does', () => {
  it('says nothing while it only thinks or writes', () => {
    expect(remoteActivityLabel(undefined)).toBeNull();
    expect(remoteActivityLabel({ working_on: [], waits_for_owner: false })).toBeNull();
  });

  it('names the kinds of work, and no word that it does not know', () => {
    expect(remoteActivityLabel({ working_on: ['web search', 'a tool', 'crm_export'], waits_for_owner: false }))
      .toBe('Searching the web · Using a tool');
  });

  it('says that the owner has to decide something, and not what', () => {
    expect(remoteActivityLabel({ working_on: ['web search'], waits_for_owner: true }))
      .toBe('Waiting for the owner of the agent');
  });
});
