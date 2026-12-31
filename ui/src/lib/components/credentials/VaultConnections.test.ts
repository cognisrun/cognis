import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { connection, credential, servers } from '$lib/credential-store.fixtures';
import type { CredentialStoreConnection } from '$lib/types/api';
import VaultConnections from './VaultConnections.svelte';

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  get: vi.fn(),
  servers: vi.fn(),
  create: vi.fn(),
  update: vi.fn(),
  setEnabled: vi.fn(),
  remove: vi.fn(),
  testDraft: vi.fn(),
  test: vi.fn(),
  setOperator: vi.fn(),
  removeOperator: vi.fn(),
  items: vi.fn(),
  upsert: vi.fn(),
  confirm: vi.fn()
}));

vi.mock('$lib/api/client', () => {
  class ApiError extends Error {
    code: string; status: number; details: Record<string, unknown> | null;
    constructor(message: string, options: { code?: string; status: number; details?: Record<string, unknown> | null }) {
      super(message); this.code = options.code ?? 'request_error'; this.status = options.status; this.details = options.details ?? null;
    }
  }
  return {
    ApiError,
    api: {
      credentials: { upsert: mocks.upsert },
      credentialStores: {
        list: mocks.list, get: mocks.get, servers: mocks.servers, create: mocks.create, update: mocks.update,
        setEnabled: mocks.setEnabled, remove: mocks.remove, testDraft: mocks.testDraft, test: mocks.test,
        setOperator: mocks.setOperator, removeOperator: mocks.removeOperator, items: mocks.items
      }
    }
  };
});
vi.mock('$lib/stores/confirm', () => ({ confirmAction: mocks.confirm }));
const { ApiError } = await import('$lib/api/client');

const agents = [
  { agent_id: 'alice', name: 'Alice', allowed_credentials: [] },
  { agent_id: 'bob', name: 'Bob', allowed_credentials: [] },
  { agent_id: 'sys', name: 'System helper', is_system: true },
  { agent_id: 'shared', name: 'Shared agent', is_shared_with_me: true }
];

const secrets = { email: 'owner@example.com', client_id: 'user.client-id', client_secret: 'client-secret-value', master_password: 'hunter2-master' };

function mount(connections: CredentialStoreConnection[] = [], props: Record<string, unknown> = {}) {
  mocks.list.mockResolvedValue(connections);
  const onCredentialsChanged = vi.fn();
  render(VaultConnections, { agents, credentials: [], onCredentialsChanged, ...props });
  return { onCredentialsChanged };
}

async function fillNewAccount(name = 'Home vault') {
  await fireEvent.input(screen.getByLabelText('Name'), { target: { value: name } });
  await fireEvent.input(screen.getByLabelText('Email'), { target: { value: secrets.email } });
  await fireEvent.input(screen.getByLabelText('Client ID'), { target: { value: secrets.client_id } });
  await fireEvent.input(screen.getByLabelText('Client secret'), { target: { value: secrets.client_secret } });
  await fireEvent.input(screen.getByLabelText('Master password'), { target: { value: secrets.master_password } });
}

beforeEach(() => {
  Element.prototype.animate = vi.fn(() => ({ cancel() {}, finish() {}, onfinish: null, finished: Promise.resolve() })) as unknown as typeof Element.prototype.animate;
  for (const mock of Object.values(mocks)) mock.mockReset();
  mocks.servers.mockResolvedValue(servers);
  mocks.confirm.mockResolvedValue(true);
  mocks.upsert.mockResolvedValue(credential({ kind: 'bitwarden_account' }));
});

describe('connection list', () => {
  it('explains an empty list and offers to connect a vault', async () => {
    mount();
    expect(await screen.findByText(/No vault connected/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Connect a vault' })).toBeInTheDocument();
  });

  it('shows each connection with its state and summary', async () => {
    mount([
      connection({ name: 'Home', replica_state: 'ready', link_count: 12, operators: [{ agent_id: 'alice', mode: 'read' }, { agent_id: 'bob', mode: 'read' }] }),
      connection({ connection_id: 'cs_2', name: 'Work', replica_state: 'error', last_error_code: 'unreachable' }),
      connection({ connection_id: 'cs_3', name: 'Spare', enabled: false })
    ]);
    expect(await screen.findByText('12 linked · 2 operators')).toBeInTheDocument();
    expect(screen.getByText('Connected')).toBeInTheDocument();
    expect(screen.getByText('The vault server could not be reached.')).toBeInTheDocument();
    expect(screen.getByText('Off')).toBeInTheDocument();
  });
});

describe('connect a vault', () => {
  it('saves a new account first, then the read-only connection that references it, operators included', async () => {
    mount();
    await fireEvent.click(await screen.findByRole('button', { name: 'Connect a vault' }));
    const created = connection({ credential_id: 'ignored' });
    mocks.create.mockResolvedValue(created);

    // New-account fields are the default when there is no account yet; the secrets are masked.
    for (const label of ['Client ID', 'Client secret', 'Master password']) {
      expect(screen.getByLabelText(label)).toHaveAttribute('type', 'password');
    }
    await fillNewAccount();
    await fireEvent.click(screen.getByLabelText('Alice'));
    expect(screen.queryByLabelText('System helper')).toBeNull();
    expect(screen.queryByLabelText('Shared agent')).toBeNull();
    await fireEvent.change(screen.getByLabelText('Server'), { target: { value: 'bitwarden_eu' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Connect' }));

    await waitFor(() => expect(mocks.create).toHaveBeenCalledOnce());
    expect(mocks.upsert).toHaveBeenCalledOnce();
    const account = mocks.upsert.mock.calls[0][0];
    expect(account).toMatchObject({ kind: 'bitwarden_account', scope: 'user', payload: secrets });
    expect(account.credential_id).toMatch(/^vault_account_[0-9a-f]{8}$/);
    expect(mocks.upsert.mock.invocationCallOrder[0]).toBeLessThan(mocks.create.mock.invocationCallOrder[0]);
    expect(mocks.create).toHaveBeenCalledWith({
      name: 'Home vault',
      credential_id: account.credential_id,
      server: 'bitwarden_eu',
      base_url: null,
      enabled: true,
      read_only: true,
      operators: [{ agent_id: 'alice', mode: 'read' }]
    });
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Connect a vault' })).toBeNull());
    expect(screen.queryByDisplayValue(secrets.master_password)).toBeNull();
  });

  it('keeps the form and reuses the saved account when the connection fails', async () => {
    const { onCredentialsChanged } = mount();
    await fireEvent.click(await screen.findByRole('button', { name: 'Connect a vault' }));
    mocks.create
      .mockRejectedValueOnce(new ApiError('A connection with this name already exists', { code: 'name_conflict', status: 409 }))
      .mockResolvedValueOnce(connection());
    await fillNewAccount();
    await fireEvent.click(screen.getByRole('button', { name: 'Connect' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('A connection with this name already exists.');
    expect(mocks.upsert).toHaveBeenCalledOnce();
    expect(onCredentialsChanged).toHaveBeenCalled();
    // The secrets are gone from the open form; the saved account is selected instead.
    for (const value of Object.values(secrets)) expect(screen.queryByDisplayValue(value)).toBeNull();
    expect(screen.queryByLabelText('Master password')).toBeNull();

    await fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(2));
    expect(mocks.upsert).toHaveBeenCalledOnce();
    expect(mocks.create.mock.calls[1][0].credential_id).toBe(mocks.upsert.mock.calls[0][0].credential_id);
  });

  it('connects with an existing account without writing one', async () => {
    mount([], { credentials: [credential({ credential_id: 'vault_account_x', kind: 'bitwarden_account', label: 'Old account' })] });
    await fireEvent.click(await screen.findByRole('button', { name: 'Connect a vault' }));
    mocks.create.mockResolvedValue(connection());
    await fireEvent.input(screen.getByLabelText('Name'), { target: { value: 'Home' } });
    expect(screen.getByLabelText('Account')).toHaveValue('vault_account_x');
    await fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledOnce());
    expect(mocks.upsert).not.toHaveBeenCalled();
    expect(mocks.create.mock.calls[0][0]).toMatchObject({ credential_id: 'vault_account_x', operators: [] });
  });

  it('forgets new account details abandoned for an existing account', async () => {
    mount([], { credentials: [credential({ credential_id: 'vault_account_x', kind: 'bitwarden_account', label: 'Old account' })] });
    await fireEvent.click(await screen.findByRole('button', { name: 'Connect a vault' }));
    mocks.create.mockResolvedValue(connection());
    await fireEvent.change(screen.getByLabelText('Account'), { target: { value: '__new__' } });
    await fillNewAccount('Home');
    await fireEvent.change(screen.getByLabelText('Account'), { target: { value: 'vault_account_x' } });
    await fireEvent.change(screen.getByLabelText('Account'), { target: { value: '__new__' } });
    // Switching back shows empty fields: the abandoned details are gone.
    for (const label of ['Email', 'Client ID', 'Client secret', 'Master password']) {
      expect(screen.getByLabelText(label)).toHaveValue('');
    }
    await fireEvent.change(screen.getByLabelText('Account'), { target: { value: 'vault_account_x' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledOnce());
    expect(mocks.upsert).not.toHaveBeenCalled();
    expect(JSON.stringify(mocks.create.mock.calls[0][0])).not.toContain(secrets.master_password);
  });

  it('asks for the https address of a custom server and tests the draft', async () => {
    mount();
    await fireEvent.click(await screen.findByRole('button', { name: 'Connect a vault' }));
    await fireEvent.change(screen.getByLabelText('Server'), { target: { value: 'custom' } });
    await fillNewAccount();
    await fireEvent.input(screen.getByLabelText('Server address'), { target: { value: 'http://vault.example.org' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Test' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('starting with https://');
    expect(mocks.testDraft).not.toHaveBeenCalled();

    mocks.testDraft.mockResolvedValue({ ok: true, item_count: 7, collection_count: 2, error_code: null });
    await fireEvent.input(screen.getByLabelText('Server address'), { target: { value: 'https://vault.example.org' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Test' }));
    expect(await screen.findByTestId('vault-test-result')).toHaveTextContent('Connected: 7 items, 2 collections.');
    expect(mocks.testDraft.mock.calls[0][0]).toMatchObject({ server: 'custom', base_url: 'https://vault.example.org' });
  });

  it('marks the servers no test has exercised as unverified', async () => {
    mount();
    await fireEvent.click(await screen.findByRole('button', { name: 'Connect a vault' }));
    expect(screen.getByRole('option', { name: 'Bitwarden (US) (Unverified)' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Vaultwarden (custom server)' })).toBeInTheDocument();
  });
});

describe('a connection', () => {
  async function openDetail(patch: Partial<CredentialStoreConnection> = {}) {
    mount([connection({ link_count: 3, operators: [{ agent_id: 'alice', mode: 'read' }], ...patch })]);
    await fireEvent.click(await screen.findByRole('button', { name: 'Personal vault' }));
    return screen.getByRole('dialog', { name: 'Personal vault vault connection' });
  }

  it('shows the account label, the access, the links and the operators', async () => {
    const detail = await openDetail();
    expect(within(detail).getByText('Bitwarden (EU)')).toBeInTheDocument();
    expect(within(detail).getByText('Personal account')).toBeInTheDocument();
    expect(within(detail).getByText('Alice')).toBeInTheDocument();
    expect(within(detail).getByText('Read-only')).toBeInTheDocument();
    expect(within(detail).queryByText('Read and write')).toBeNull();
  });

  async function openEditor(overrides: Partial<CredentialStoreConnection> = {}) {
    await openDetail(overrides);
    await fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    return screen.findByRole('dialog', { name: 'Edit vault connection' });
  }

  const listing = {
    state: 'ok',
    items: [],
    truncated: false,
    collections: [
      { collection_id: 'col-agents', name: 'Agents', writable: true },
      { collection_id: 'col-finance', name: 'Finance', writable: false }
    ]
  };

  it('opens a vault for changes and offers only collections the account may add to', async () => {
    mocks.items.mockResolvedValue(listing);
    mocks.update.mockResolvedValue(connection({ read_only: false, new_items_collection_id: 'col-agents' }));
    const editor = await openEditor();
    expect(within(editor).getByRole('switch', { name: 'Read-only' })).toBeChecked();
    expect(within(editor).queryByLabelText('New items go to')).toBeNull();
    expect(mocks.items).not.toHaveBeenCalled();

    await fireEvent.click(within(editor).getByRole('switch', { name: 'Read-only' }));
    const target = await within(editor).findByLabelText('New items go to');
    await within(editor).findByRole('option', { name: 'Agents' });
    expect(within(editor).queryByRole('option', { name: 'Finance' })).toBeNull();
    expect(within(editor).getByText('Only the vault account sees them.')).toBeInTheDocument();
    await fireEvent.change(target, { target: { value: 'col-agents' } });
    mocks.list.mockResolvedValue([connection({ read_only: false, new_items_collection_id: 'col-agents' })]);
    await fireEvent.click(within(editor).getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(mocks.update).toHaveBeenCalledOnce());
    expect(mocks.update.mock.calls[0][1]).toMatchObject({ read_only: false, new_items_collection_id: 'col-agents' });
    expect(await screen.findByText(/changes allowed/)).toBeInTheDocument();
  });

  it('keeps the chosen collection when the vault cannot be read, and forgets it with the vault', async () => {
    mocks.items.mockResolvedValue({ ...listing, state: 'source_unavailable', collections: [] });
    mocks.update.mockResolvedValue(connection({ read_only: false }));
    const editor = await openEditor({ read_only: false, new_items_collection_id: 'col-agents' });
    expect(await within(editor).findByText(/The vault is not answering/)).toBeInTheDocument();
    expect(within(editor).getByLabelText('New items go to')).toHaveValue('col-agents');

    // Another server is another vault: the server clears the collection with it.
    await fireEvent.change(within(editor).getByLabelText('Server'), { target: { value: 'bitwarden_us' } });
    expect(within(editor).queryByLabelText('New items go to')).toBeNull();
    await fireEvent.click(within(editor).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledOnce());
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty('new_items_collection_id');
  });

  it('tests the saved connection and reports the counts', async () => {
    const detail = await openDetail();
    mocks.test.mockResolvedValue({ ok: false, item_count: null, collection_count: null, error_code: 'tls_error' });
    await fireEvent.click(within(detail).getByRole('button', { name: 'Test connection' }));
    expect(await within(detail).findByTestId('vault-test-result')).toHaveTextContent('The secure connection to the vault failed');
    expect(mocks.test).toHaveBeenCalledWith('cs_1');
  });

  it('turns a connection off and the switch and badge agree', async () => {
    const detail = await openDetail({ replica_state: 'ready' });
    expect(within(detail).getAllByText('Connected').length).toBeGreaterThan(0);
    mocks.setEnabled.mockResolvedValue(connection({ enabled: false, replica_state: 'ready' }));
    await fireEvent.click(within(detail).getByRole('switch', { name: 'Enabled' }));
    await waitFor(() => expect(mocks.setEnabled).toHaveBeenCalledWith('cs_1', false));
    await waitFor(() => expect(within(detail).getByRole('switch', { name: 'Enabled' })).not.toBeChecked());
    expect(within(detail).getAllByText('Off').length).toBeGreaterThan(0);
    expect(within(detail).queryByText('Connected')).toBeNull();
  });

  it('keeps the switch and badge on what the server holds when the change is refused', async () => {
    const detail = await openDetail({ replica_state: 'ready' });
    mocks.setEnabled.mockRejectedValue(new ApiError('nope', { code: 'not_found', status: 404 }));
    await fireEvent.click(within(detail).getByRole('switch', { name: 'Enabled' }));
    expect(await within(detail).findByRole('alert')).toHaveTextContent('This vault connection no longer exists.');
    expect(within(detail).getByRole('switch', { name: 'Enabled' })).toBeChecked();
    expect(within(detail).getAllByText('Connected').length).toBeGreaterThan(0);
    expect(within(detail).queryByText('Off')).toBeNull();
  });

  it('reads the current link count, says everything linked is deleted, then deletes the row', async () => {
    const detail = await openDetail({ link_count: 3 });
    mocks.get.mockResolvedValue(connection({ link_count: 5 }));
    mocks.remove.mockResolvedValue({ ok: true });
    await fireEvent.click(within(detail).getByRole('button', { name: 'Delete connection' }));
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalled());
    const message = mocks.confirm.mock.calls[0][0].message as string;
    expect(message).toContain('deletes every credential linked to it (5 right now)');
    expect(message).toContain('agent access');
    expect(message).toContain('items stay in your vault');
    await waitFor(() => expect(mocks.remove).toHaveBeenCalledWith('cs_1', true));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Personal vault' })).toBeNull());
    expect(screen.queryByRole('dialog', { name: 'Personal vault vault connection' })).toBeNull();
  });

  it('deletes without remove_links when nothing is linked any more', async () => {
    const detail = await openDetail({ link_count: 2 });
    mocks.get.mockResolvedValue(connection({ link_count: 0 }));
    mocks.remove.mockResolvedValue({ ok: true });
    await fireEvent.click(within(detail).getByRole('button', { name: 'Delete connection' }));
    await waitFor(() => expect(mocks.remove).toHaveBeenCalledWith('cs_1', false));
    expect(mocks.confirm.mock.calls[0][0].message).toContain('No credentials are linked');
  });

  it('shows a readable error and does not retry when links appeared during the delete', async () => {
    const detail = await openDetail({ link_count: 0 });
    mocks.get.mockResolvedValue(connection({ link_count: 0 }));
    mocks.remove.mockRejectedValue(new ApiError('Credentials are linked to this connection', { code: 'credential_store_has_links', status: 409 }));
    await fireEvent.click(within(detail).getByRole('button', { name: 'Delete connection' }));
    expect(await within(detail).findByRole('alert')).toHaveTextContent('Credentials were linked to this vault just now.');
    expect(mocks.remove).toHaveBeenCalledOnce();
    expect(screen.getByRole('button', { name: 'Personal vault' })).toBeInTheDocument();
  });

  it('does not delete when the confirmation is declined', async () => {
    const detail = await openDetail();
    mocks.get.mockResolvedValue(connection());
    mocks.confirm.mockResolvedValue(false);
    await fireEvent.click(within(detail).getByRole('button', { name: 'Delete connection' }));
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalled());
    expect(mocks.remove).not.toHaveBeenCalled();
  });

  it('keeps focus inside the sheet while an action is pending', async () => {
    const detail = await openDetail();
    let release!: (value: unknown) => void;
    mocks.test.mockReturnValue(new Promise((resolve) => { release = resolve; }));
    const button = within(detail).getByRole('button', { name: 'Test connection' });
    button.focus();
    await fireEvent.click(button);
    await waitFor(() => expect(within(detail).getByRole('button', { name: 'Testing…' })).toBeDisabled());
    expect(detail.contains(document.activeElement)).toBe(true);
    expect(document.activeElement).not.toBe(document.body);
    release({ ok: true, item_count: 1, collection_count: 1, error_code: null });
    await within(detail).findByTestId('vault-test-result');
  });

  it('offers no collection of the previous account while its details are replaced', async () => {
    mocks.items.mockResolvedValue(listing);
    mocks.update.mockResolvedValue(connection({ read_only: false, new_items_collection_id: 'col-agents' }));
    const editor = await openEditor({ read_only: false, new_items_collection_id: 'col-agents' });
    expect(await within(editor).findByLabelText('New items go to')).toHaveValue('col-agents');

    await fireEvent.click(within(editor).getByLabelText('Replace the account details'));
    expect(within(editor).queryByLabelText('New items go to')).toBeNull();
    expect(within(editor).getByText(/keep going to the current collection/)).toBeInTheDocument();
    for (const [label, value] of [['Email', secrets.email], ['Client ID', secrets.client_id], ['Client secret', secrets.client_secret], ['Master password', secrets.master_password]]) {
      await fireEvent.input(within(editor).getByLabelText(label), { target: { value } });
    }
    await fireEvent.click(within(editor).getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(mocks.update).toHaveBeenCalledOnce());
    expect(mocks.update.mock.calls[0][1]).not.toHaveProperty('new_items_collection_id');
  });

  it('edits operators one at a time', async () => {
    await openDetail();
    await fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    const editor = await screen.findByRole('dialog', { name: 'Edit vault connection' });
    mocks.setOperator.mockResolvedValue([{ agent_id: 'alice', mode: 'read' }, { agent_id: 'bob', mode: 'read' }]);
    await fireEvent.click(within(editor).getByLabelText('Bob'));
    await waitFor(() => expect(mocks.setOperator).toHaveBeenCalledWith('cs_1', 'bob'));
    expect(mocks.setOperator.mock.calls[0]).toHaveLength(2);

    mocks.removeOperator.mockResolvedValue([{ agent_id: 'bob', mode: 'read' }]);
    await fireEvent.click(within(editor).getByLabelText('Alice'));
    await waitFor(() => expect(mocks.removeOperator).toHaveBeenCalledWith('cs_1', 'alice'));
  });

  it('replaces the account with new values that are never pre-filled', async () => {
    await openDetail();
    await fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    const editor = await screen.findByRole('dialog', { name: 'Edit vault connection' });
    expect(within(editor).queryByLabelText('Master password')).toBeNull();
    await fireEvent.click(within(editor).getByLabelText('Replace the account details'));
    for (const label of ['Email', 'Client ID', 'Client secret', 'Master password']) {
      expect(within(editor).getByLabelText(label)).toHaveValue('');
    }
    mocks.update.mockResolvedValue(connection());
    await fireEvent.input(within(editor).getByLabelText('Email'), { target: { value: secrets.email } });
    await fireEvent.input(within(editor).getByLabelText('Client ID'), { target: { value: secrets.client_id } });
    await fireEvent.input(within(editor).getByLabelText('Client secret'), { target: { value: secrets.client_secret } });
    await fireEvent.input(within(editor).getByLabelText('Master password'), { target: { value: secrets.master_password } });
    await fireEvent.click(within(editor).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledOnce());
    expect(mocks.upsert.mock.calls[0][0]).toMatchObject({ credential_id: 'vault_account_1', kind: 'bitwarden_account', label: 'Personal account', payload: secrets });
    expect(mocks.update.mock.calls[0][1]).toMatchObject({ name: 'Personal vault', credential_id: 'vault_account_1' });
    expect(document.body.innerHTML).not.toContain(secrets.master_password);
  });

  it('cannot test new account details over the live account; Save first', async () => {
    await openDetail();
    await fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    const editor = await screen.findByRole('dialog', { name: 'Edit vault connection' });
    // Without a replacement the saved account is tested.
    mocks.testDraft.mockResolvedValue({ ok: true, item_count: 1, collection_count: 1, error_code: null });
    await fireEvent.click(within(editor).getByRole('button', { name: 'Test' }));
    await waitFor(() => expect(mocks.testDraft).toHaveBeenCalledWith({ server: 'bitwarden_eu', base_url: null, credential_id: 'vault_account_1' }));

    mocks.testDraft.mockClear();
    await fireEvent.click(within(editor).getByLabelText('Replace the account details'));
    await fireEvent.input(within(editor).getByLabelText('Email'), { target: { value: secrets.email } });
    await fireEvent.input(within(editor).getByLabelText('Client ID'), { target: { value: secrets.client_id } });
    await fireEvent.input(within(editor).getByLabelText('Client secret'), { target: { value: secrets.client_secret } });
    await fireEvent.input(within(editor).getByLabelText('Master password'), { target: { value: secrets.master_password } });
    const test = within(editor).getByRole('button', { name: 'Test' });
    expect(test).toBeDisabled();
    expect(within(editor).getByText('Save first to test new account details')).toBeInTheDocument();
    test.click();
    await Promise.resolve();
    expect(mocks.upsert).not.toHaveBeenCalled();
    expect(mocks.testDraft).not.toHaveBeenCalled();
    expect(mocks.test).not.toHaveBeenCalled();
  });
});

describe('a pending submit', () => {
  it('runs once from one snapshot, whatever is clicked or typed meanwhile', async () => {
    mount();
    await fireEvent.click(await screen.findByRole('button', { name: 'Connect a vault' }));
    let releaseUpsert!: (value: unknown) => void;
    let releaseCreate!: (value: unknown) => void;
    mocks.upsert.mockReturnValue(new Promise((resolve) => { releaseUpsert = resolve; }));
    mocks.create.mockReturnValue(new Promise((resolve) => { releaseCreate = resolve; }));
    await fillNewAccount('Home vault');
    const dialog = screen.getByRole('dialog', { name: 'Connect a vault' });
    const connect = within(dialog).getByRole('button', { name: 'Connect' });
    connect.focus();
    connect.click();
    connect.click();

    await waitFor(() => expect(mocks.upsert).toHaveBeenCalledOnce());
    for (const control of [...dialog.querySelectorAll('input, select'), ...within(within(dialog).getByTestId('sheet-footer-surface')).getAllByRole('button')]) {
      expect(control).toBeDisabled();
    }
    expect(dialog.contains(document.activeElement)).toBe(true);
    // A late edit changes nothing that is sent.
    await fireEvent.input(screen.getByLabelText('Name'), { target: { value: 'Changed' } });
    await fireEvent.input(screen.getByLabelText('Master password'), { target: { value: 'changed-password' } });
    await fireEvent.change(screen.getByLabelText('Server'), { target: { value: 'custom' } });
    releaseUpsert(credential({ kind: 'bitwarden_account' }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledOnce());
    releaseCreate(connection());

    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Connect a vault' })).toBeNull());
    expect(mocks.upsert).toHaveBeenCalledOnce();
    expect(mocks.upsert.mock.calls[0][0].payload).toEqual(secrets);
    expect(mocks.create).toHaveBeenCalledOnce();
    expect(mocks.create.mock.calls[0][0]).toMatchObject({ name: 'Home vault', server: 'bitwarden_us', base_url: null });
  });

  it('drops the secrets right after the account is written, on success and on refusal', async () => {
    mount();
    await fireEvent.click(await screen.findByRole('button', { name: 'Connect a vault' }));
    let releaseUpsert!: (value: unknown) => void;
    let releaseCreate!: (value: unknown) => void;
    mocks.upsert.mockReturnValue(new Promise((resolve) => { releaseUpsert = resolve; }));
    mocks.create.mockReturnValue(new Promise((resolve) => { releaseCreate = resolve; }));
    await fillNewAccount('Home vault');
    await fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
    await waitFor(() => expect(mocks.upsert).toHaveBeenCalledOnce());
    releaseUpsert(credential({ kind: 'bitwarden_account' }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledOnce());

    // What the connection step sends, and what the open form still holds, has no secret.
    const sent = JSON.stringify(mocks.create.mock.calls[0]);
    for (const value of [secrets.client_secret, secrets.master_password, secrets.client_id]) {
      expect(sent).not.toContain(value);
      expect(screen.queryByDisplayValue(value)).toBeNull();
    }
    releaseCreate(connection());
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Connect a vault' })).toBeNull());
  });

  it('keeps the typed fields for correction when the account write is refused, and sends nothing further', async () => {
    mount();
    await fireEvent.click(await screen.findByRole('button', { name: 'Connect a vault' }));
    mocks.upsert.mockRejectedValue(new ApiError('bad', { code: 'credential_invalid_payload', status: 400 }));
    await fillNewAccount('Home vault');
    await fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The account needs an email');
    expect(mocks.create).not.toHaveBeenCalled();
    expect(screen.getByLabelText('Master password')).toHaveValue(secrets.master_password);
    expect(screen.getByLabelText('Email')).toHaveValue(secrets.email);
  });
});

describe('focus', () => {
  it('returns to the control that started an action when the sheet stays open', async () => {
    mount([connection()]);
    await fireEvent.click(await screen.findByRole('button', { name: 'Personal vault' }));
    const detail = screen.getByRole('dialog', { name: 'Personal vault vault connection' });
    let release!: (value: unknown) => void;
    mocks.test.mockReturnValue(new Promise((resolve) => { release = resolve; }));
    const button = within(detail).getByRole('button', { name: 'Test connection' });
    button.focus();
    await fireEvent.click(button);
    await waitFor(() => expect(button).toBeDisabled());
    release({ ok: true, item_count: 1, collection_count: 1, error_code: null });
    await within(detail).findByTestId('vault-test-result');
    await waitFor(() => expect(document.activeElement).toBe(within(detail).getByRole('button', { name: 'Test connection' })));
  });

  it('moves to the card heading after a create and after a delete, before the refresh ends', async () => {
    mount();
    await fireEvent.click(await screen.findByRole('button', { name: 'Connect a vault' }));
    mocks.create.mockResolvedValue(connection());
    let finishReload!: (value: unknown) => void;
    await fillNewAccount('Home vault');
    mocks.list.mockReturnValue(new Promise((resolve) => { finishReload = resolve; }));
    await fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: 'Vault connections' })));
    finishReload([connection()]);

    await fireEvent.click(await screen.findByRole('button', { name: 'Personal vault' }));
    mocks.get.mockResolvedValue(connection());
    mocks.remove.mockResolvedValue({ ok: true });
    await fireEvent.click(screen.getByRole('button', { name: 'Delete connection' }));
    await waitFor(() => expect(mocks.remove).toHaveBeenCalled());
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: 'Vault connections' })));
  });
});
