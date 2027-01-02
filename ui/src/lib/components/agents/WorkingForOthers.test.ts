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

  it('offers the choice for programs with a key also without federation', async () => {
    await federation(false);
    render(WorkingForOthers, { rules: [], choices: {}, executors: [] });
    expect(screen.getAllByRole('combobox')).toHaveLength(3);
    expect(elsewhere()).not.toBeNull();
  });
});
