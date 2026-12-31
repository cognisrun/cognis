import { render, screen } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { api } from '$lib/api/client';
import { workspaceHealth } from '$lib/system';
import type { HealthResponse } from '$lib/types/api';
import WorkingForOthers from './WorkingForOthers.svelte';

async function federation(active: boolean): Promise<void> {
  vi.spyOn(api.system, 'health').mockResolvedValue({ status: 'healthy', providers: {}, federation: { active, reason: null } } as unknown as HealthResponse);
  await workspaceHealth.refresh();
}
const elsewhere = () => screen.queryByRole('combobox', { name: 'Executor for people and programs elsewhere' });

describe('where an agent runs when it works for others', () => {
  beforeEach(() => vi.restoreAllMocks());

  it('offers people on other instances only where they can use it', async () => {
    await federation(false);
    const { unmount } = render(WorkingForOthers, { rules: [], choices: {}, executors: [] });
    expect(screen.getAllByRole('combobox')).toHaveLength(2);
    expect(elsewhere()).toBeNull();
    unmount();
    await federation(true);
    render(WorkingForOthers, { rules: [], choices: {}, executors: [] });
    expect(elsewhere()).not.toBeNull();
  });

  it('keeps showing a rule for them that was made before federation was turned off', async () => {
    await federation(false);
    const rules = [{ when: { audience: ['federated'] }, executor_id: 'isolated' }];
    render(WorkingForOthers, { rules, choices: {}, executors: [] });
    expect(elsewhere()).not.toBeNull();
  });
});
