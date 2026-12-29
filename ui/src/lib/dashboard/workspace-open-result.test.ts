import { describe, expect, it } from 'vitest';
import { workspaceOpenFailure, workspaceOpenFailureMessage } from './workspace-open-result';

describe('workspace open failure contract', () => {
  it.each(['capacity', 'permission-denied', 'scope-changed', 'uncertain', 'owner-unavailable', 'unknown'])(
    'reports %s as a failure, never as a window limit', (reason) => {
      expect(workspaceOpenFailure(reason)).toEqual({ status: 'failed', reason });
    },
  );
  it('reports uncertainty without advising automatic mutation retries', () => {
    expect(workspaceOpenFailureMessage({ status: 'failed', reason: 'uncertain' })).toContain('Wait for workspace synchronization');
  });
});
