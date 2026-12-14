import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { packagesSource } from '$lib/packages.fixtures';
import { storeFixtures } from '$lib/store.fixtures';
import StoreAudiences from './StoreAudiences.svelte';

const { notesApp } = storeFixtures(packagesSource());

const { remove } = vi.hoisted(() => ({ remove: vi.fn() }));
vi.mock('$lib/api/client', () => {
  class ApiError extends Error {
    code: string; status: number; details: Record<string, unknown> | null;
    constructor(message: string, options: { code?: string; status: number; details?: Record<string, unknown> | null }) {
      super(message); this.code = options.code ?? 'request_error'; this.status = options.status; this.details = options.details ?? null;
    }
  }
  return { ApiError, api: { store: { remove } } };
});
const { ApiError } = await import('$lib/api/client');

const product = () => notesApp({
  audiences: [
    { audience: { type: 'user', id: null }, label: 'You', version: '1.0.0', pending_version: null, can_manage: true, update: null },
    { audience: { type: 'project', id: 'proj_a' }, label: 'Marketing', version: '1.0.0', pending_version: null, can_manage: true, update: null },
    { audience: { type: 'instance', id: null }, label: 'Everyone in this Cognis', version: '1.0.0', pending_version: null, can_manage: false, update: null },
  ],
});

describe('who has the app', () => {
  beforeEach(() => {
    Element.prototype.animate = vi.fn(() => ({ cancel() {}, finish() {}, onfinish: null, finished: Promise.resolve() })) as unknown as typeof Element.prototype.animate;
    remove.mockReset();
  });

  it('lists each audience with its version and offers Remove only where the person manages it', () => {
    render(StoreAudiences, { product: product(), onChanged: vi.fn() });
    const rows = screen.getAllByTestId('store-audience');
    expect(rows.map((row) => row.querySelector('p')?.textContent)).toEqual(['You', 'Marketing', 'Everyone in this Cognis']);
    for (const row of rows) expect(row).toHaveTextContent('Version 1.0.0');
    expect(within(rows[0]).getByRole('button', { name: 'Remove from You' })).toBeInTheDocument();
    expect(within(rows[1]).getByRole('button', { name: 'Remove from Marketing' })).toBeInTheDocument();
    expect(within(rows[2]).queryByRole('button')).not.toBeInTheDocument();
  });

  it('asks what removing means, then removes the audience that was chosen', async () => {
    remove.mockResolvedValue(undefined);
    const onChanged = vi.fn();
    render(StoreAudiences, { product: product(), onChanged });
    await fireEvent.click(screen.getByRole('button', { name: 'Remove from Marketing' }));
    const sheet = screen.getByRole('dialog', { name: 'Remove the app' });
    expect(sheet).toHaveTextContent('Remove Notes from Marketing?');
    expect(remove).not.toHaveBeenCalled();
    await fireEvent.click(within(sheet).getByRole('button', { name: 'Remove' }));
    expect(remove).toHaveBeenCalledExactlyOnceWith('local.alice.notes', { audience: { type: 'project', id: 'proj_a' } });
    expect(onChanged).toHaveBeenCalledWith('Removed from Marketing.');
  });

  it('removes the person’s own copy without naming an audience ID', async () => {
    remove.mockResolvedValue(undefined);
    const onChanged = vi.fn();
    render(StoreAudiences, { product: product(), onChanged });
    await fireEvent.click(screen.getByRole('button', { name: 'Remove from You' }));
    expect(screen.getByRole('dialog', { name: 'Remove the app' })).toHaveTextContent('Remove Notes for you?');
    await fireEvent.click(within(screen.getByRole('dialog', { name: 'Remove the app' })).getByRole('button', { name: 'Remove' }));
    expect(remove).toHaveBeenCalledExactlyOnceWith('local.alice.notes', { audience: { type: 'user' } });
    expect(onChanged).toHaveBeenCalledWith('Removed for you.');
  });

  it('says how many setups still use the app, and reads the app again', async () => {
    remove.mockRejectedValue(new ApiError('2 setup(s) still use this app. Remove them first.', { code: 'in_use', status: 409, details: { configurations: 2 } }));
    const onChanged = vi.fn();
    render(StoreAudiences, { product: product(), onChanged });
    await fireEvent.click(screen.getByRole('button', { name: 'Remove from Marketing' }));
    await fireEvent.click(within(screen.getByRole('dialog', { name: 'Remove the app' })).getByRole('button', { name: 'Remove' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('2 setups still use this app. Remove them first.');
    expect(onChanged).toHaveBeenCalledWith('');
  });

  it('says that tasks are still running, in the singular', async () => {
    remove.mockRejectedValue(new ApiError('1 task(s) started by this app are still running.', { code: 'tasks_running', status: 409, details: { count: 1 } }));
    const onChanged = vi.fn();
    render(StoreAudiences, { product: product(), onChanged });
    await fireEvent.click(screen.getByRole('button', { name: 'Remove from You' }));
    await fireEvent.click(within(screen.getByRole('dialog', { name: 'Remove the app' })).getByRole('button', { name: 'Remove' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('1 task started by this app is still running. Try again when it finishes.');
    expect(onChanged).not.toHaveBeenCalled();
  });

  it('shows an update waiting for the person’s OK next to the audience', () => {
    const waiting = product();
    waiting.audiences[0] = { ...waiting.audiences[0], pending_version: '1.1.0' };
    render(StoreAudiences, { product: waiting, onChanged: vi.fn() });
    expect(screen.getAllByTestId('store-audience')[0]).toHaveTextContent('Update to 1.1.0 needs your OK');
  });
});
