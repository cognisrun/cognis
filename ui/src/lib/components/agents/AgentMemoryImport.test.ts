import { fireEvent, render, screen } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { api } from '$lib/api/client';
import AgentMemoryImport from './AgentMemoryImport.svelte';

describe('importing memories into an agent', () => {
  beforeEach(() => vi.restoreAllMocks());

  it('imports from the other installed backend and says what happened', async () => {
    const importMemories = vi.spyOn(api.agents, 'importMemories').mockResolvedValue({
      source: 'mnemory',
      target: 'notes',
      copied: 12,
      already_copied: 1,
      skipped: { over_budget: 3 }
    });
    render(AgentMemoryImport, { agentId: 'atlas', backend: 'notes', installed: ['mnemory', 'notes', 'none'] });

    await fireEvent.click(screen.getByRole('button', { name: 'Import from Mnemory' }));

    expect(importMemories).toHaveBeenCalledWith('atlas', 'mnemory');
    expect((await screen.findByRole('status')).textContent).toBe(
      'Copied 12 memories. 1 memory was copied before. 3 memories do not fit; the agent consolidates its notes and you can import again.'
    );
  });

  it('says so when a repeated import finds nothing new', async () => {
    vi.spyOn(api.agents, 'importMemories').mockResolvedValue({
      source: 'notes',
      target: 'mnemory',
      copied: 0,
      already_copied: 6,
      skipped: {}
    });
    render(AgentMemoryImport, { agentId: 'atlas', backend: 'mnemory', installed: ['mnemory', 'notes'] });

    await fireEvent.click(screen.getByRole('button', { name: 'Import from Notes' }));

    expect((await screen.findByRole('status')).textContent).toBe('Nothing new to copy. 6 memories were copied before.');
  });

  it('offers nothing when there is no other backend to import from', () => {
    render(AgentMemoryImport, { agentId: 'atlas', backend: 'notes', installed: ['notes', 'none'] });
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('names a failed import', async () => {
    vi.spyOn(api.agents, 'importMemories').mockRejectedValue(new Error('Memory backend not installed: mnemory'));
    render(AgentMemoryImport, { agentId: 'atlas', backend: 'mnemory', installed: ['mnemory', 'notes'] });

    await fireEvent.click(screen.getByRole('button', { name: 'Import from Notes' }));

    expect((await screen.findByRole('alert')).textContent).toBe('Import failed: Memory backend not installed: mnemory');
  });
});
