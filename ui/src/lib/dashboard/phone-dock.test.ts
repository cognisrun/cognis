import { describe, expect, it } from 'vitest';

import type { DockLauncher } from './dock';
import { phoneDockScope, phoneWindowHref } from './phone-dock';
import type { WorkspaceWindowState } from './workspace';

describe('phoneDockScope', () => {
  it('is the project inside a project and on the items opened from it, and the main dock elsewhere', () => {
    expect(phoneDockScope('/projects/proj%20a', null)).toBe('proj a');
    expect(phoneDockScope('/chat/c1', 'proj-a')).toBe('proj-a');
    expect(phoneDockScope('/d/dlv_1', 'proj-a')).toBe('proj-a');
    expect(phoneDockScope('/chat/c1', null)).toBeNull();
    expect(phoneDockScope('/apps', 'proj-a')).toBeNull();
    expect(phoneDockScope('/projects', 'proj-a')).toBeNull();
    expect(phoneDockScope('/', 'proj-a')).toBeNull();
  });
});

describe('phoneWindowHref', () => {
  const launcher = { apps: [{ app: { id: 'pc_day', entry: { id: 'dlv_entry' } } }] } as unknown as DockLauncher;
  const window = (kind: WorkspaceWindowState['kind'], entityId: string) => ({ kind, entityId, canonicalHref: `/d/${entityId}` }) as WorkspaceWindowState;

  it('opens an app\'s entry document at the app\'s launch address, anything else at its own', () => {
    expect(phoneWindowHref(window('deliverable', 'dlv_entry'), launcher)).toBe('/d/dlv_entry?from=apps');
    expect(phoneWindowHref(window('deliverable', 'dlv_other'), launcher)).toBe('/d/dlv_other');
    expect(phoneWindowHref(window('deliverable', 'dlv_entry'), null)).toBe('/d/dlv_entry');
  });
});
