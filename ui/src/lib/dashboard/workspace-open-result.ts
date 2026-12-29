import type { WorkspaceOpenResult } from './workspace';

type WorkspaceOpenFailure = Exclude<WorkspaceOpenResult, { key: string }>;

export function workspaceOpenFailure(reason: string): WorkspaceOpenFailure {
  return { status: 'failed', reason };
}

export function workspaceOpenErrorReason(error: unknown): string {
  return error instanceof Error ? error.message : 'open-failed';
}

export function workspaceOpenFailureMessage(result: WorkspaceOpenFailure): string {
  return result.reason === 'uncertain'
    ? 'Window open outcome is uncertain. Wait for workspace synchronization before trying again.'
    : `Could not open workspace window (${result.reason}).`;
}
