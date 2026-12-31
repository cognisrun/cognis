import { fireEvent, render, screen } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { packagesSource } from '$lib/packages.fixtures';
import { storeFixtures } from '$lib/store.fixtures';
import InstanceOffer from './InstanceOffer.svelte';

const { federatedProduct } = storeFixtures(packagesSource());

const { setOffered } = vi.hoisted(() => ({ setOffered: vi.fn() }));
vi.mock('$lib/api/client', () => {
  class ApiError extends Error {
    code: string; status: number; details: Record<string, unknown> | null;
    constructor(message: string, options: { code?: string; status: number; details?: Record<string, unknown> | null }) {
      super(message); this.code = options.code ?? 'request_error'; this.status = options.status; this.details = options.details ?? null;
    }
  }
  return { ApiError, api: { store: { setOffered } } };
});
const { ApiError } = await import('$lib/api/client');

const toggle = () => screen.getByRole('switch', { name: 'Offer on trusted instances' });

describe('offering my app on trusted instances', () => {
  beforeEach(() => { setOffered.mockReset(); setOffered.mockResolvedValue(undefined); });

  it('is off until the person turns it on, and says so', async () => {
    const onChanged = vi.fn();
    const { rerender } = render(InstanceOffer, { product: federatedProduct('own'), onChanged });
    expect(toggle()).not.toBeChecked();
    await fireEvent.click(toggle());
    expect(setOffered).toHaveBeenCalledExactlyOnceWith('local.alice.notes', true);
    expect(onChanged).toHaveBeenCalledWith('People on trusted instances can get this app now.');
    // It shows what is saved, not what was pressed.
    expect(toggle()).not.toBeChecked();
    await rerender({ product: federatedProduct('own_offered'), onChanged });
    expect(toggle()).toBeChecked();
    await fireEvent.click(toggle());
    expect(setOffered).toHaveBeenLastCalledWith('local.alice.notes', false);
  });

  it('needs an app that everyone here can see', () => {
    const own = federatedProduct('own');
    render(InstanceOffer, { product: { ...own, publisher_visibility: { visibility: 'private', targets: [] } }, onChanged: vi.fn() });
    expect(toggle()).toBeDisabled();
    expect(toggle()).toHaveAccessibleDescription('Let everyone in this Cognis see the app first.');
  });

  it('goes back when the change fails, and says why', async () => {
    setOffered.mockRejectedValue(new ApiError('internal text', { status: 409, code: 'federation_inactive' }));
    const onChanged = vi.fn();
    render(InstanceOffer, { product: federatedProduct('own'), onChanged });
    await fireEvent.click(toggle());
    expect(await screen.findByRole('alert')).toHaveTextContent('This Cognis isn’t connected to other Cognis instances.');
    expect(toggle()).not.toBeChecked();
    expect(onChanged).toHaveBeenCalledExactlyOnceWith('');
  });
});
