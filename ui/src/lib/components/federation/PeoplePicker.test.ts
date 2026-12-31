import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';

import { api } from '$lib/api/client';
import { workspaceHealth } from '$lib/system';
import type { RemotePeopleResult, RemotePerson } from '$lib/types/api';
import PeoplePicker from './PeoplePicker.svelte';

// The instance's address, which a native app does not share with its pages.
vi.mock('$lib/config', async (original) => ({
  ...(await original<typeof import('$lib/config')>()),
  apiUrl: (path: string) => `https://here.example.org${path}`
}));

const alice: RemotePerson = {
  target_ref: 'fpr_1', handle: '@alice@cognis.example.org', display_name: 'Alice Remote',
  instance: 'cognis.example.org', short_handle: null, bio: null, avatar_url: null
};
const HANDLE = '@alice@cognis.example.org';

let search: MockInstance<typeof api.federation.searchPeople>;
const answer = (result: Partial<RemotePeopleResult>) =>
  search.mockResolvedValue({ people: [], lookup: null, local_username: null, ...result });

async function federation(active: boolean): Promise<void> {
  vi.spyOn(api.system, 'health').mockResolvedValue({
    status: 'healthy', providers: {}, federation: { active, reason: active ? null : 'federation_disabled' }
  });
  await workspaceHealth.refresh();
}

const input = () => screen.getByRole('combobox', { name: 'Person' });
const type = (value: string) => fireEvent.input(input(), { target: { value } });
const press = (key: string) => fireEvent.keyDown(input(), { key });
const pause = (milliseconds: number) => vi.advanceTimersByTimeAsync(milliseconds);

describe('people picker', () => {
  beforeEach(async () => {
    search = vi.spyOn(api.federation, 'searchPeople');
    answer({});
    await federation(true);
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('asks another instance once, for the handle the person stopped typing', async () => {
    answer({ people: [alice], lookup: 'found' });
    render(PeoplePicker, { remote: true });
    for (let length = 1; length <= HANDLE.length; length += 1) {
      await type(HANDLE.slice(0, length));
      await pause(200);
    }
    expect(search).not.toHaveBeenCalled();

    await pause(1000);
    expect(search).toHaveBeenCalledExactlyOnceWith(HANDLE);
    expect(screen.getByRole('option')).toHaveAccessibleName(
      /^Alice Remote\s*on the instance\s*cognis\.example\.org\s*@alice@cognis\.example\.org$/
    );
  });

  it('asks for what was typed once federation turns out to be active', async () => {
    await federation(false);
    answer({ people: [alice], lookup: 'found' });
    render(PeoplePicker, { remote: true });
    await type(HANDLE);
    await pause(2000);
    expect(search).not.toHaveBeenCalled();

    await federation(true);
    await pause(1100);
    expect(search).toHaveBeenCalledExactlyOnceWith(HANDLE);
    expect(screen.getByRole('option')).toHaveTextContent('Alice Remote');
  });

  it('asks at once when the handle is submitted, and chooses with the keyboard', async () => {
    answer({ people: [alice], lookup: 'found' });
    const onchange = vi.fn();
    render(PeoplePicker, { remote: true, onchange });
    await type(HANDLE);
    await press('Enter');
    expect(search).toHaveBeenCalledExactlyOnceWith(HANDLE);
    await pause(1000);
    expect(search).toHaveBeenCalledTimes(1);

    const option = screen.getByRole('option');
    expect(input()).toHaveAttribute('aria-expanded', 'true');
    expect(input()).toHaveAttribute('aria-activedescendant', option.id);
    await press('Enter');
    await tick();

    expect(onchange).toHaveBeenCalledExactlyOnceWith({ scope: 'remote', ref: 'fpr_1', person: alice });
    const picked = screen.getByRole('group', { name: 'Person' });
    expect(picked).toHaveTextContent('Alice Remote');
    expect(picked).toHaveTextContent('cognis.example.org');
    expect(screen.getByRole('button', { name: 'Choose someone else' })).toHaveFocus();

    await fireEvent.click(screen.getByRole('button', { name: 'Choose someone else' }));
    await tick();
    expect(onchange).toHaveBeenLastCalledWith(null);
    expect(input()).toHaveFocus();
  });

  it('offers people here first and remote people after them, with their instance', async () => {
    answer({ people: [alice], lookup: null });
    const onchange = vi.fn();
    render(PeoplePicker, { remote: true, onchange, localPeople: [{ email: 'alice@example.org', name: 'Alice Local' }] });
    await type('ali');
    await pause(400);

    expect(search).toHaveBeenCalledExactlyOnceWith('ali');
    const [local, remote] = screen.getAllByRole('group');
    expect(local).toHaveAccessibleName('On this instance');
    expect(within(local).getAllByRole('option')[0]).toHaveTextContent('Alice Local');
    expect(remote).toHaveAccessibleName('On other instances');
    expect(within(remote).getByRole('option')).toHaveTextContent('cognis.example.org');

    await press('ArrowDown');
    await press('ArrowDown');
    await press('Enter');
    expect(onchange).toHaveBeenCalledExactlyOnceWith({ scope: 'remote', ref: 'fpr_1', person: alice });
  });

  it('shows a short handle with the instance and the full handle', async () => {
    answer({ people: [{ ...alice, short_handle: '@alice@example.org' }], lookup: 'found' });
    render(PeoplePicker, { remote: true });
    await type('@alice@example.org');
    await pause(1100);
    expect(screen.getByRole('option')).toHaveAccessibleName(
      /^Alice Remote\s*on the instance\s*cognis\.example\.org\s*@alice@example\.org\s*@alice@cognis\.example\.org$/
    );
  });

  it('offers the person here whose short handle was typed', async () => {
    answer({ lookup: 'found', local_username: 'carol' });
    const onchange = vi.fn();
    render(PeoplePicker, { remote: true, onchange, localPeople: [{ email: 'carol@example.org', name: 'Carol Local', username: 'carol' }] });
    await type('@carol@example.org');
    await pause(1100);
    expect(screen.getByRole('group')).toHaveAccessibleName('On this instance');
    expect(screen.getByRole('option')).toHaveTextContent('Carol Local');
    await press('Enter');
    expect(onchange).toHaveBeenCalledExactlyOnceWith({ scope: 'local', ref: 'carol', name: 'Carol Local' });
  });

  it('takes a handle of this instance as a person here', async () => {
    const onchange = vi.fn();
    render(PeoplePicker, { remote: true, onchange });
    await type('@carol@here.example.org');
    await press('Enter');
    await pause(2000);

    expect(search).not.toHaveBeenCalled();
    expect(onchange).toHaveBeenCalledExactlyOnceWith({ scope: 'local', ref: 'carol', name: 'carol' });
  });

  it('takes an email or username as a person here and sends no email anywhere', async () => {
    const onchange = vi.fn();
    render(PeoplePicker, { remote: true, onchange });
    await type('carol@example.org');
    await press('Enter');
    await pause(2000);

    expect(search).not.toHaveBeenCalled();
    expect(onchange).toHaveBeenCalledExactlyOnceWith({ scope: 'local', ref: 'carol@example.org', name: 'carol@example.org' });
  });

  it.each([
    ['nobody is found', 'not_found', /Nobody found\. There is no @alice on cognis\.example\.org/, false],
    ['their instance cannot be reached', 'unreachable', /cognis\.example\.org cannot be reached right now\. Try again later\./, true],
    ['sharing with their instance is off here', null, /Sharing with cognis\.example\.org is off on this Cognis\./, false]
  ] as const)('says when %s', async (_case, lookup, message, retry) => {
    answer({ people: [], lookup });
    render(PeoplePicker, { remote: true });
    await type(HANDLE);
    await pause(1100);

    expect(screen.getByRole('status')).toHaveTextContent(message);
    expect(screen.queryByRole('option')).not.toBeInTheDocument();
    expect(Boolean(screen.queryByRole('button', { name: 'Try again' }))).toBe(retry);
  });

  it('keeps what is known about a person while their instance is away, and can ask again', async () => {
    answer({ people: [alice], lookup: 'unreachable' });
    render(PeoplePicker, { remote: true });
    await type(HANDLE);
    await pause(1100);

    expect(screen.getByRole('status')).toHaveTextContent('Shown is what was known before.');
    expect(screen.getByRole('option')).toHaveTextContent('Alice Remote');

    answer({ people: [alice], lookup: 'found' });
    await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await pause(0);
    expect(search).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('status')).toHaveTextContent('1 suggestion');
  });

  it('tells a failed search from an empty one', async () => {
    search.mockRejectedValue(new Error('Server unavailable'));
    render(PeoplePicker, { remote: true });
    await type(HANDLE);
    await pause(1100);

    expect(screen.getByRole('status')).toHaveTextContent('The search did not work.');
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
  });

  it('closes its suggestions on Escape and leaves the next Escape to the dialog', async () => {
    const outside = vi.fn();
    window.addEventListener('keydown', outside);
    render(PeoplePicker, { remote: false });
    await type('bob');
    expect(screen.getByRole('option')).toBeInTheDocument();

    await press('Escape');
    expect(screen.queryByRole('option')).not.toBeInTheDocument();
    expect(outside).not.toHaveBeenCalled();
    await press('Escape');
    expect(outside).toHaveBeenCalledTimes(1);
    window.removeEventListener('keydown', outside);
  });

  it.each([
    ['the resource cannot be shared with remote people', false, true],
    ['federation is inactive', true, false]
  ])('neither offers nor asks for remote people when %s', async (_case, remote, active) => {
    await federation(active);
    render(PeoplePicker, { remote });
    await type(HANDLE);
    await press('Enter');
    await type('alice');
    await pause(2000);

    expect(search).not.toHaveBeenCalled();
    expect(input()).toHaveAttribute('placeholder', 'Email or username');
    expect(screen.queryByText(/another instance/)).not.toBeInTheDocument();
  });
});
