import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { api } from '$lib/api/client';
import StoredValuePicker from '$lib/components/settings/StoredValuePicker.svelte';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

async function saveNewValue(shared: boolean) {
  const onpick = vi.fn();
  render(StoredValuePicker, {
    // The page has not loaded what already exists.
    catalog: { credentials: [], connections: [], secrets: [], update: vi.fn() },
    value: '', label: 'API_KEY', shared, secrets: 'all', suggestedName: 'weather-key', onClose: vi.fn(), onpick
  });
  await fireEvent.click(screen.getByRole('button', { name: 'New value' }));
  await fireEvent.input(screen.getByLabelText('Value'), { target: { value: 'synthetic-value' } });
  await fireEvent.click(screen.getByRole('button', { name: 'Save and use' }));
  return onpick;
}

it('uses a linked vault item although the lists cannot be read again', async () => {
  vi.spyOn(api.credentialStores, 'items').mockResolvedValue({
    state: 'ok', collections: [], truncated: false,
    items: [{ item_id: 'item-1', name: 'Weather API', item_type: 'login', field_names: ['password'], linked_credential_id: null }]
  } as never);
  vi.spyOn(api.credentials, 'link').mockResolvedValue({ credential_id: 'weather' } as never);
  vi.spyOn(api.credentials, 'list').mockRejectedValue(new Error('not now'));
  const onpick = vi.fn();
  const update = vi.fn();
  render(StoredValuePicker, {
    catalog: { credentials: [], connections: [{ connection_id: 'home', name: 'Home vault', enabled: true } as never], secrets: [], update },
    value: '', label: 'API_KEY', shared: false, secrets: 'all', suggestedName: '', onClose: vi.fn(), onpick
  });
  await fireEvent.click(screen.getByText('Home vault'));
  await fireEvent.click(await screen.findByRole('radio', { name: /Weather API/ }));
  await fireEvent.click(screen.getByRole('button', { name: 'Use' }));

  await vi.waitFor(() => expect(onpick).toHaveBeenCalledWith('$credential:weather.password'));
  expect(update).toHaveBeenCalledWith({ credentials: [{ credential_id: 'weather' }] });
});

describe('a new stored value', () => {
  it.each([false, true])('does not replace one that the page did not know about (shared: %s)', async (shared) => {
    vi.spyOn(api.credentials, 'list').mockResolvedValue([{ credential_id: 'weather-key' } as never]);
    vi.spyOn(api.secrets, 'list').mockResolvedValue([{ name: 'weather-key', scope: 'system', agent_id: null, description: null }]);
    const saveCredential = vi.spyOn(api.credentials, 'upsert').mockResolvedValue({ credential_id: 'weather-key' } as never);
    const saveSecret = vi.spyOn(api.secrets, 'upsert').mockResolvedValue({ ok: true } as never);

    const onpick = await saveNewValue(shared);

    expect(await screen.findByRole('alert')).toHaveTextContent('A value with this name already exists.');
    expect(saveCredential).not.toHaveBeenCalled();
    expect(saveSecret).not.toHaveBeenCalled();
    expect(onpick).not.toHaveBeenCalled();
  });

  it('is saved as it was submitted and used under a free name', async () => {
    let answer: (list: never[]) => void = () => {};
    vi.spyOn(api.credentials, 'list').mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    const save = vi.spyOn(api.credentials, 'upsert').mockResolvedValue({ credential_id: 'weather-key' } as never);

    const onpick = await saveNewValue(false);
    await fireEvent.input(screen.getByLabelText('Value'), { target: { value: 'typed afterwards' } });
    answer([]);

    await vi.waitFor(() => expect(onpick).toHaveBeenCalledWith('$credential:weather-key.token'));
    expect(save.mock.calls[0][0].payload).toEqual({ token: 'synthetic-value' });
  });
});
