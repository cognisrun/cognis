import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '$lib/api/client';
import { HARNESS_TEXT } from '$lib/harness-providers';
import { wsClient } from '$lib/ws/client';
import { confirmAction } from '$lib/stores/confirm';
import { addToast } from '$lib/stores/toasts';
import Settings from './+page.svelte';
import { DEFAULT_USER_PREFERENCES } from '$lib/user-preferences';
import { saveUserPreferences, userPreferences } from '$lib/stores/userPreferences';
import { defaultModelEntry, type ModelEntry } from '$lib/types/api';
import type { ExecutorConfig, HarnessHostReport, LLMProvider, UserPreferences } from '$lib/types/api';

vi.mock('$lib/stores/userPreferences', async () => {
  const { writable, get } = await import('svelte/store');
  const { DEFAULT_USER_PREFERENCES } = await import('$lib/user-preferences');
  const state = writable(structuredClone(DEFAULT_USER_PREFERENCES));
  return {
    userPreferences: state,
    loadUserPreferences: vi.fn(async () => get(state)),
    saveUserPreferences: vi.fn(async (next: UserPreferences) => { state.set(next); return next; })
  };
});

const navigation = vi.hoisted(() => ({
  callback: undefined as undefined | ((event: { cancel: () => void }) => void),
  reset: undefined as undefined | (() => void)
}));
vi.mock('$app/navigation', () => ({
  beforeNavigate: (callback: typeof navigation.callback) => { navigation.callback = callback; },
  goto: vi.fn()
}));
vi.mock('$lib/stores/auth', async () => {
  const { writable } = await import('svelte/store');
  const state = writable({ user: { role: 'admin', email: 'owner@cognis.local', name: 'Owner' } });
  return { auth: {
    subscribe: state.subscribe,
    getSnapshot: vi.fn(() => ({ user: { role: 'admin', email: 'owner@cognis.local', name: 'Owner' } })),
    updateUser: vi.fn()
  } };
});
vi.mock('$lib/stores/tabReset', () => ({
  onTabReset: (_href: string, callback: () => void) => { navigation.reset = callback; return () => {}; }
}));
vi.mock('$lib/stores/confirm', () => ({ confirmAction: vi.fn().mockResolvedValue(true) }));
vi.mock('$lib/stores/toasts', () => ({ addToast: vi.fn() }));

function leavePage(): { prompted: boolean; cancelled: boolean } {
  const cancel = vi.fn();
  navigation.callback?.({ cancel });
  return { prompted: vi.mocked(window.confirm).mock.calls.length > 0, cancelled: cancel.mock.calls.length > 0 };
}

beforeEach(() => {
  vi.restoreAllMocks();
  (userPreferences as unknown as { set(value: UserPreferences): void }).set(structuredClone(DEFAULT_USER_PREFERENCES));
  vi.mocked(saveUserPreferences).mockClear();
  HTMLElement.prototype.scrollIntoView = vi.fn();
  vi.spyOn(window, 'confirm').mockReturnValue(false);
  window.history.replaceState({}, '', '/settings');
  vi.spyOn(api.llmProviders, 'list').mockResolvedValue({ items: [], has_more: false, cursor: null });
  vi.spyOn(api.secrets, 'list').mockResolvedValue([]);
  vi.spyOn(api.credentials, 'list').mockResolvedValue([]);
  vi.spyOn(api.executor, 'list').mockResolvedValue([]);
  vi.spyOn(api.localModels, 'deployments').mockResolvedValue([]);
  vi.spyOn(api.system, 'diagnostics').mockReturnValue(new Promise(() => {}));
  vi.spyOn(api.system, 'health').mockReturnValue(new Promise(() => {}));
  vi.spyOn(api.tools, 'listMcpServerConfigs').mockResolvedValue([]);
  vi.spyOn(api.tools, 'executorTools').mockResolvedValue([]);
  vi.spyOn(api.executor, 'status').mockResolvedValue({
    executor_type: 'websocket', status: 'healthy', active_executors: 0,
    capabilities: {}, native_tools: [], available_executor_types: ['websocket']
  });
  vi.spyOn(api.auth, 'listApiKeys').mockResolvedValue([]);
  vi.spyOn(api.users, 'list').mockResolvedValue({ items: [], cursor: null, has_more: false });
  vi.spyOn(api.settings, 'stepProfiles').mockResolvedValue([]);
  vi.spyOn(api.settings, 'list').mockResolvedValue([]);
});
afterEach(cleanup);

describe('Settings loading and unsaved changes', () => {
  it('saves independent Family and Appearance choices without replacing unrelated preferences', async () => {
    window.history.replaceState({}, '', '/settings?tab=display');
    render(Settings);
    const family = await screen.findByRole('combobox', { name: /^Family/ });
    const appearance = screen.getByRole('combobox', { name: /^Appearance/ });
    expect(family).toHaveValue('porcelain');
    expect(appearance).toHaveValue('system');
    expect([...family.querySelectorAll('option')].map((option) => option.textContent)).toEqual([
      'Porcelain', 'Classic', 'Gruvbox', 'Paper'
    ]);
    await fireEvent.change(family, { target: { value: 'paper' } });
    await waitFor(() => expect(family).not.toBeDisabled());
    expect(saveUserPreferences).toHaveBeenLastCalledWith({
      ...DEFAULT_USER_PREFERENCES,
      display: { ...DEFAULT_USER_PREFERENCES.display, theme_family: 'paper' }
    });
    await fireEvent.change(appearance, { target: { value: 'dark' } });
    await waitFor(() => expect(appearance).not.toBeDisabled());
    expect(saveUserPreferences).toHaveBeenLastCalledWith({
      ...DEFAULT_USER_PREFERENCES,
      display: { ...DEFAULT_USER_PREFERENCES.display, theme_family: 'paper', theme: 'dark' }
    });
    expect(family).toHaveValue('paper');
  });
  it('loads provider settings without diagnostics, other tabs or rollout targets', async () => {
    vi.mocked(api.localModels.deployments).mockReturnValue(new Promise(() => {}));
    render(Settings);
    await screen.findByRole('heading', { name: 'LLM providers' });
    await tick();
    expect(api.system.diagnostics).not.toHaveBeenCalled();
    expect(api.system.health).not.toHaveBeenCalled();
    expect(api.auth.listApiKeys).not.toHaveBeenCalled();
    expect(api.tools.listMcpServerConfigs).not.toHaveBeenCalled();
    expect(api.users.list).not.toHaveBeenCalled();
    expect(leavePage()).toEqual({ prompted: false, cancelled: false });
  });

  it('does not warn on leaving while data is pending or after a failed load', async () => {
    let reject!: (error: Error) => void;
    vi.mocked(api.llmProviders.list).mockReturnValue(new Promise((_resolve, rejectRequest) => { reject = rejectRequest; }));
    render(Settings);
    expect(leavePage().prompted).toBe(false);
    reject(new Error('Provider registry unavailable'));
    await screen.findByRole('button', { name: 'Retry settings' });
    expect(leavePage().prompted).toBe(false);
    expect(screen.queryByPlaceholderText('My OpenAI')).not.toBeInTheDocument();
  });

  it('warns on genuine provider edits, but not after reverting them', async () => {
    render(Settings);
    const name = await screen.findByPlaceholderText('My OpenAI');
    await tick();
    await fireEvent.input(name, { target: { value: 'Edited provider' } });
    expect(leavePage()).toEqual({ prompted: true, cancelled: true });
    vi.mocked(window.confirm).mockClear();
    await fireEvent.input(name, { target: { value: '' } });
    expect(leavePage()).toEqual({ prompted: false, cancelled: false });
  });

  it('keeps a new provider credential with the owner of the provider and offers only readable ones', async () => {
    const secret = (name: string, scope: string) => ({ name, scope, agent_id: null, description: null, revoked: false });
    vi.mocked(api.secrets.list).mockResolvedValue([
      secret('own-key', 'user'), secret('instance-key', 'system'), secret('hidden-key', 'system'), secret('legacy-key', 'global'),
      { ...secret('hidden-key', 'user'), revoked: true }
    ]);
    const upsert = vi.spyOn(api.secrets, 'upsert').mockResolvedValue({ ok: true });
    render(Settings);
    await screen.findByPlaceholderText('My OpenAI');
    await fireEvent.change(screen.getByRole('combobox', { name: /^Auth mode/ }), { target: { value: 'secret' } });
    const offered = () => screen.getAllByRole('option').map((option) => (option as HTMLOptionElement).value)
      .filter((value) => value.endsWith('-key'));
    const saveNew = async (name: string) => {
      await fireEvent.click(screen.getByRole('button', { name: 'New' }));
      await fireEvent.input(screen.getByPlaceholderText('openai_api_key'), { target: { value: name } });
      await fireEvent.input(screen.getByPlaceholderText('sk-...'), { target: { value: 'synthetic-value' } });
      await fireEvent.click(screen.getByRole('button', { name: 'Save credential' }));
      await waitFor(() => expect(screen.queryByPlaceholderText('sk-...')).not.toBeInTheDocument());
    };

    expect(offered()).toEqual(['own-key', 'instance-key', 'legacy-key']); // not hidden-key: the revoked personal one wins
    await saveNew('own-key');
    expect(upsert).toHaveBeenLastCalledWith(expect.objectContaining({ name: 'own-key', scope: 'user' }));

    await fireEvent.change(screen.getByRole('combobox', { name: /^Ownership/ }), { target: { value: 'system' } });
    expect(offered()).toEqual(['instance-key', 'hidden-key']);
    expect(screen.queryByText('Using credential: own-key')).not.toBeInTheDocument();
    await saveNew('instance-key');
    expect(upsert).toHaveBeenLastCalledWith(expect.objectContaining({ name: 'instance-key', scope: 'system' }));
  });

  it('keeps the result of a provider test when the refreshed list does not know it', async () => {
    const provider = {
      provider_id: 'openai', display_name: 'Synthetic OpenAI', location: 'controller', backend: 'litellm', status: 'active',
      owner_email: 'owner@cognis.local', is_default: false, models: [], config: { preset: 'openai', models: [] }, last_test: null
    };
    vi.mocked(api.llmProviders.list).mockResolvedValue({ items: [provider], has_more: false, cursor: null } as never);
    vi.spyOn(api.llmProviders, 'test').mockResolvedValue({
      ok: false, provider_id: 'openai', model_resolved: null, latency_ms: 5, error_detail: 'The key was rejected.'
    } as never);
    render(Settings);
    await fireEvent.click((await screen.findAllByRole('button', { name: /Synthetic OpenAI/ }))[0]);
    await fireEvent.click(await screen.findByRole('button', { name: /^Test/ }));
    await waitFor(() => expect(addToast).toHaveBeenCalledWith('Provider test failed.', 'warning'));
    expect(screen.getByText('The key was rejected.')).toBeInTheDocument();
  });

  it('reports a failed list reload after a provider test as what it is', async () => {
    const provider = {
      provider_id: 'openai', display_name: 'Synthetic OpenAI', location: 'controller', backend: 'litellm', status: 'active',
      owner_email: 'owner@cognis.local', is_default: false, models: [], config: { preset: 'openai', models: [] }, last_test: null
    };
    const list = vi.mocked(api.llmProviders.list).mockResolvedValue({ items: [provider], has_more: false, cursor: null } as never);
    vi.spyOn(api.llmProviders, 'test').mockResolvedValue({
      ok: true, provider_id: 'openai', model_resolved: 'gpt-synthetic', latency_ms: 5
    } as never);
    vi.mocked(addToast).mockClear();
    render(Settings);
    await fireEvent.click((await screen.findAllByRole('button', { name: /Synthetic OpenAI/ }))[0]);
    list.mockRejectedValue(new Error('offline'));
    await fireEvent.click(await screen.findByRole('button', { name: /^Test/ }));
    await waitFor(() => expect(addToast).toHaveBeenCalledWith('Provider test succeeded.', 'success'));
    expect(vi.mocked(addToast).mock.calls.map((call) => call[3]).filter(Boolean)).toEqual(['Unable to reload the providers']);
    expect(screen.getByText('Resolved model: gpt-synthetic')).toBeInTheDocument();
  });

  it('does not show the result of a provider test under another provider', async () => {
    const provider = (id: string) => ({
      provider_id: id, display_name: `Synthetic ${id}`, location: 'controller', backend: 'litellm', status: 'active',
      owner_email: 'owner@cognis.local', is_default: false, models: [], config: { preset: 'openai', models: [] }, last_test: null
    });
    vi.mocked(api.llmProviders.list).mockResolvedValue({ items: [provider('one'), provider('two')], has_more: false, cursor: null } as never);
    let finish!: (result: never) => void;
    vi.spyOn(api.llmProviders, 'test').mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    render(Settings);
    await fireEvent.click((await screen.findAllByRole('button', { name: /Synthetic one/ }))[0]);
    await fireEvent.click(await screen.findByRole('button', { name: /^Test/ }));
    await fireEvent.click(screen.getAllByRole('button', { name: /Synthetic two/ })[0]);
    finish({ ok: false, provider_id: 'one', model_resolved: null, latency_ms: 5, error_detail: 'The key was rejected.' } as never);
    await waitFor(() => expect(addToast).toHaveBeenCalledWith('Provider test failed.', 'warning'));
    expect(screen.queryByText('The key was rejected.')).not.toBeInTheDocument();
  });

  it('loads account deep links without provider or executor registries and initializes a clean baseline', async () => {
    window.history.replaceState({}, '', '/settings?tab=account');
    render(Settings);
    await screen.findByText('Change password');
    await tick();
    expect(api.auth.listApiKeys).toHaveBeenCalledTimes(1);
    expect(api.llmProviders.list).not.toHaveBeenCalled();
    expect(api.executor.list).not.toHaveBeenCalled();
    expect(leavePage().prompted).toBe(false);
  });

  it('loads another tab on demand without counting mounted bindings as edits', async () => {
    render(Settings);
    await screen.findByRole('heading', { name: 'LLM providers' });
    await tick();
    await fireEvent.click(screen.getAllByRole('tab', { name: /^account$/ })[0]);
    await screen.findByText('Change password');
    await tick();
    expect(confirmAction).not.toHaveBeenCalled();
    expect(api.auth.listApiKeys).toHaveBeenCalledTimes(1);
    expect(leavePage().prompted).toBe(false);
  });

  it('reloads the default tab and clean baseline through the mobile Settings reset', async () => {
    window.history.replaceState({}, '', '/settings?tab=account');
    render(Settings);
    await screen.findByText('Change password');
    await tick();
    navigation.reset?.();
    await screen.findByRole('heading', { name: 'LLM providers' });
    await tick();
    expect(api.llmProviders.list).toHaveBeenCalledTimes(1);
    expect(leavePage().prompted).toBe(false);
  });

  describe('executor settings draft', () => {
    const executor = {
      executor_id: 'maitrea', name: 'Maitrea', executor_type: 'websocket', available: true,
      unavailable_reason: null, labels: {}, enabled_tools: ['*'], enabled_tool_groups: [],
      config: { lsp_python_type_diagnostics: true }, status: 'active', runtime_state: 'active',
      desired_config_version: 459, applied_config_version: 459, runtime_metadata: {},
      resource_snapshot: null, last_observed_at: null, is_default: false, shared: false,
      owner_email: 'owner@cognis.local', created_at: null, updated_at: '2026-11-18T20:00:00Z',
      local_inference_enabled: false, ollama_management_enabled: false, ollama_port: 11434,
      ollama_endpoint: null, local_inference_config_status: 'confirmed'
    } as never;

    async function openRuntime(loaded: unknown = executor): Promise<HTMLInputElement> {
      vi.mocked(api.executor.list).mockResolvedValue([loaded as never]);
      window.history.replaceState({}, '', '/settings?tab=executors');
      render(Settings);
      await fireEvent.click(await screen.findByTestId('executor-card-maitrea'));
      await fireEvent.click(await screen.findByRole('button', { name: 'Runtime' }));
      return (await screen.findByTestId('executor-program-runtime-toggle')) as HTMLInputElement;
    }

    it('collects edits locally and saves them once with the loaded config version', async () => {
      const update = vi.spyOn(api.executor, 'update').mockResolvedValue(executor);
      const toggle = await openRuntime();
      expect(toggle.checked).toBe(true);

      await fireEvent.click(toggle);
      await fireEvent.click(toggle);
      await fireEvent.click(toggle);
      expect(update).not.toHaveBeenCalled();
      expect(toggle.checked).toBe(false);

      await fireEvent.click(screen.getByRole('button', { name: 'Save' }));
      await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
      expect(update).toHaveBeenCalledWith('maitrea', {
        config: { lsp_python_type_diagnostics: true, program_runtime: { host_enabled: false } },
        expected_config_version: 459,
        expected_updated_at: '2026-11-18T20:00:00Z'
      });
    });

    it('keeps an edit made while Save is in flight as a new draft', async () => {
      let finish: (value: never) => void = () => {};
      const update = vi.spyOn(api.executor, 'update').mockReturnValue(
        new Promise((resolve) => { finish = resolve; })
      );
      // Start from an explicit value so the reverted draft equals the stale baseline.
      const toggle = await openRuntime({
        ...(executor as object),
        config: { lsp_python_type_diagnostics: true, program_runtime: { host_enabled: true } }
      });
      await fireEvent.click(toggle);
      await fireEvent.click(screen.getByRole('button', { name: 'Save' }));
      await fireEvent.click(toggle);
      // The follow-up refresh fails; the saved response alone must drive the UI.
      vi.mocked(api.executor.list).mockRejectedValue(new Error('offline'));
      finish({
        ...(executor as object),
        config: { lsp_python_type_diagnostics: true, program_runtime: { host_enabled: false } },
        desired_config_version: 460,
        updated_at: '2026-11-18T20:05:00Z'
      } as never);

      await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled());
      expect(toggle.checked).toBe(true);
      await fireEvent.click(screen.getByRole('button', { name: 'Save' }));
      await waitFor(() => expect(update).toHaveBeenCalledTimes(2));
      expect(update).toHaveBeenLastCalledWith('maitrea', expect.objectContaining({
        config: { lsp_python_type_diagnostics: true, program_runtime: { host_enabled: true } },
        expected_config_version: 460,
        expected_updated_at: '2026-11-18T20:05:00Z'
      }));
    });

    it('discards a draft without writing', async () => {
      const update = vi.spyOn(api.executor, 'update').mockResolvedValue(executor);
      const toggle = await openRuntime();
      await fireEvent.click(toggle);
      await fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
      expect(toggle.checked).toBe(true);
      expect(screen.queryByTestId('executor-draft-bar')).not.toBeInTheDocument();
      expect(update).not.toHaveBeenCalled();
    });

    it('shows a real conflict and keeps the draft instead of overwriting', async () => {
      const conflict = Object.assign(new Error('Executor configuration changed; reload it before saving'), {
        status: 409, code: 'executor_config_conflict'
      });
      const update = vi.spyOn(api.executor, 'update').mockRejectedValue(conflict);
      const toggle = await openRuntime();
      await fireEvent.click(toggle);
      await fireEvent.click(screen.getByRole('button', { name: 'Save' }));

      expect(await screen.findByRole('alert')).toHaveTextContent('configuration changed since you started editing');
      expect(update).toHaveBeenCalledTimes(1);
      expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
      expect(toggle.checked).toBe(false);
    });
  });

  describe('MCP server executor assignment', () => {
    const settled = () => new Promise((resolve) => setTimeout(resolve, 50));
    const baseExecutor = {
      executor_type: 'websocket', available: true, unavailable_reason: null, labels: {},
      enabled_tools: ['*'], enabled_tool_groups: [], status: 'active', runtime_state: 'active',
      applied_config_version: 7, runtime_metadata: {}, resource_snapshot: null, last_observed_at: null,
      is_default: false, shared: false, owner_email: 'owner@cognis.local', created_at: null,
      local_inference_enabled: false, ollama_management_enabled: false, ollama_port: 11434,
      ollama_endpoint: null, local_inference_config_status: 'confirmed'
    };
    const maitrea = {
      ...baseExecutor, executor_id: 'maitrea', name: 'Maitrea', desired_config_version: 7,
      updated_at: '2026-11-20T10:00:00Z', config: { mcp_server_ids: ['github', 'todoist'], lsp_enabled: true }
    } as never;
    const olorin = {
      ...baseExecutor, executor_id: 'olorin', name: 'Olorin', desired_config_version: 3,
      updated_at: null, config: {}
    } as never;
    const server = {
      server_id: 'github', name: 'github', transport: 'stdio', command: 'npx', args: [], url: null,
      env: {}, headers: {}, auth_config: { type: 'none' }, timeout_seconds: 30, description: null,
      status: 'active', shared: false, owner_email: 'owner@cognis.local', invalid_reason: null, value_issues: []
    } as never;

    it('shows where a server is assigned and saves a changed assignment per executor', async () => {
      vi.mocked(api.executor.list).mockResolvedValue([maitrea, olorin]);
      vi.mocked(api.tools.listMcpServerConfigs).mockResolvedValue([server]);
      const update = vi.spyOn(api.executor, 'update').mockImplementation(async (id) => (id === 'maitrea' ? maitrea : olorin));
      window.history.replaceState({}, '', '/settings?tab=tools');
      render(Settings);

      expect(await screen.findByTestId('mcp-server-executors')).toHaveTextContent('Executors: Maitrea');
      await fireEvent.click(screen.getByRole('button', { name: 'Assign github to executors' }));
      const dialog = await screen.findByRole('dialog', { name: 'Executors for github' });
      const boxes = dialog.querySelectorAll<HTMLInputElement>('input[type="checkbox"]');
      expect([...boxes].map((box) => box.checked)).toEqual([true, false]);

      await fireEvent.click(boxes[0]);
      await fireEvent.click(boxes[1]);
      expect(update).not.toHaveBeenCalled();
      await fireEvent.click(screen.getByRole('button', { name: 'Save' }));

      await waitFor(() => expect(update).toHaveBeenCalledTimes(2));
      expect(update).toHaveBeenCalledWith('maitrea', {
        config: { mcp_server_ids: ['todoist'], lsp_enabled: true },
        expected_config_version: 7,
        expected_updated_at: '2026-11-20T10:00:00Z'
      });
      expect(update).toHaveBeenCalledWith('olorin', {
        config: { mcp_server_ids: ['github'] },
        expected_config_version: 3
      });
      await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Executors for github' })).not.toBeInTheDocument());
    });

    it('lists the servers while the values for their form are loading and when they fail to', async () => {
      let fail: (error: Error) => void = () => {};
      vi.mocked(api.tools.listMcpServerConfigs).mockResolvedValue([server]);
      vi.spyOn(api.agents, 'list').mockResolvedValue({ items: [], cursor: null, has_more: false });
      vi.spyOn(api.credentialStores, 'list').mockReturnValue(new Promise((_, reject) => { fail = reject; }));
      window.history.replaceState({}, '', '/settings?tab=tools');
      render(Settings);

      expect(await screen.findByTestId('mcp-server-executors')).toHaveTextContent('Not assigned to any executor');
      fail(new Error('The vaults did not answer'));
      await waitFor(() => expect(addToast).toHaveBeenCalledWith(
        'The vaults did not answer', 'error', 6_000, 'Unable to load stored values'
      ));
      expect(screen.getByTestId('mcp-server-executors')).toBeInTheDocument();
    });

    it('leaves the vaults to the tab of secrets when its own list of them arrives late', async () => {
      let answer: (list: never[]) => void = () => {};
      vi.spyOn(api.agents, 'list').mockResolvedValue({ items: [], cursor: null, has_more: false });
      vi.spyOn(api.credentialStores, 'servers').mockResolvedValue([]);
      vi.spyOn(api.credentialStores, 'list')
        .mockReturnValueOnce(new Promise((resolve) => { answer = resolve; })).mockResolvedValue([]);
      window.history.replaceState({}, '', '/settings?tab=tools');
      const { container } = render(Settings);
      await screen.findByRole('button', { name: 'New MCP server' });
      await fireEvent.click(container.querySelector('[data-settings-tab="secrets"]')!);
      expect(await screen.findByText('No secrets yet.')).toBeInTheDocument();
      expect(await screen.findByText(/^No vault connected/)).toBeInTheDocument();

      answer([{
        connection_id: 'gone', name: 'Removed vault', provider: 'vaultwarden', server: 'custom',
        base_url: 'https://vault.example.org', enabled: true, link_count: 0, replica_state: 'ready', operators: []
      } as never]);
      await settled();

      expect(screen.queryByText('Removed vault')).not.toBeInTheDocument();
    });

    it('keeps a value saved in the form when an older list of values arrives after it', async () => {
      let answer: (list: never[]) => void = () => {};
      const stored: never[] = [];
      vi.mocked(api.credentials.list).mockReset()
        .mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }))
        .mockImplementation(async () => [...stored]);
      vi.spyOn(api.credentials, 'upsert').mockImplementation(async () => {
        stored.push({
          credential_id: 'weather-key', label: 'Weather key', kind: 'token', source: 'builtin', field_names: ['token']
        } as never);
        return stored[0];
      });
      vi.spyOn(api.agents, 'list').mockResolvedValue({ items: [], cursor: null, has_more: false });
      vi.spyOn(api.credentialStores, 'list').mockResolvedValue([]);
      window.history.replaceState({}, '', '/settings?tab=tools');
      render(Settings);
      await fireEvent.click(await screen.findByRole('button', { name: 'New MCP server' }));
      await fireEvent.click(screen.getByRole('button', { name: 'Add variable' }));
      await fireEvent.change(screen.getByLabelText('Source'), { target: { value: 'stored' } });
      await fireEvent.click(screen.getByRole('button', { name: /^Choose the value of/ }));
      await fireEvent.click(screen.getByRole('button', { name: 'New value' }));
      const picker = screen.getByRole('dialog', { name: /^Choose a value/ });
      await fireEvent.input(within(picker).getByLabelText('Name'), { target: { value: 'Weather key' } });
      await fireEvent.input(within(picker).getByLabelText('Value'), { target: { value: 'synthetic-value' } });
      await fireEvent.click(screen.getByRole('button', { name: 'Save and use' }));
      expect(await screen.findByTestId('stored-value')).toHaveTextContent('Weather key · Token');

      answer([]);
      await settled();

      expect(screen.getByTestId('stored-value')).toHaveTextContent('Weather key · Token');
    });

    it('flags an unassigned server and keeps a private server off shared executors', async () => {
      const sharedExecutor = { ...(olorin as object), executor_id: 'shared', name: 'Shared', shared: true } as never;
      vi.mocked(api.executor.list).mockResolvedValue([olorin, sharedExecutor]);
      vi.mocked(api.tools.listMcpServerConfigs).mockResolvedValue([server]);
      window.history.replaceState({}, '', '/settings?tab=tools');
      render(Settings);
      expect(await screen.findByTestId('mcp-server-executors')).toHaveTextContent('Not assigned to any executor');

      await fireEvent.click(screen.getByRole('button', { name: 'Assign github to executors' }));
      const dialog = await screen.findByRole('dialog', { name: 'Executors for github' });
      const boxes = dialog.querySelectorAll<HTMLInputElement>('input[type="checkbox"]');
      expect([...boxes].map((box) => box.disabled)).toEqual([false, true]);
      expect(dialog).toHaveTextContent('Private servers cannot run on shared executors');
    });
  });

  it('creates a secret from its dialog and keeps the dialog open on validation errors', async () => {
    const upsert = vi.spyOn(api.secrets, 'upsert').mockImplementation(async () => {
      vi.mocked(api.secrets.list).mockResolvedValue([
        { name: 'github_token', scope: 'user', agent_id: null, description: null }
      ]);
      return {} as never;
    });
    vi.spyOn(api.agents, 'list').mockResolvedValue({ items: [] } as never);
    window.history.replaceState({}, '', '/settings?tab=secrets');
    render(Settings);

    expect(await screen.findByText('No secrets yet.')).toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: 'New secret' }));
    const dialog = await screen.findByRole('dialog', { name: 'New secret' });
    await fireEvent.click(screen.getByRole('button', { name: 'Save secret' }));
    expect(dialog).toHaveTextContent('Secret name and value are required.');
    expect(upsert).not.toHaveBeenCalled();

    const [name, value] = dialog.querySelectorAll('input');
    await fireEvent.input(name, { target: { value: 'github_token' } });
    await fireEvent.input(value, { target: { value: 's3cret' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Save secret' }));

    await waitFor(() => expect(upsert).toHaveBeenCalledWith({
      name: 'github_token', value: 's3cret', scope: 'user', agent_id: null, description: null
    }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'New secret' })).not.toBeInTheDocument());
    expect(await screen.findByText('github_token')).toBeInTheDocument();
  });

  it('saves a secret of the user without the agent that was chosen before the scope changed', async () => {
    const upsert = vi.spyOn(api.secrets, 'upsert').mockResolvedValue({} as never);
    vi.spyOn(api.agents, 'list').mockResolvedValue({
      items: [{ agent_id: 'research', name: 'Research' }], cursor: null, has_more: false
    } as never);
    window.history.replaceState({}, '', '/settings?tab=secrets');
    render(Settings);
    await screen.findByText('No secrets yet.');
    await fireEvent.click(screen.getByRole('button', { name: 'New secret' }));
    const dialog = await screen.findByRole('dialog', { name: 'New secret' });
    await fireEvent.input(within(dialog).getByLabelText(/^Name/), { target: { value: 'github_token' } });
    await fireEvent.input(within(dialog).getByLabelText(/^Value/), { target: { value: 's3cret' } });
    await fireEvent.change(within(dialog).getByLabelText('Scope'), { target: { value: 'agent' } });
    await fireEvent.change(await within(dialog).findByLabelText('Agent'), { target: { value: 'research' } });
    await fireEvent.change(within(dialog).getByLabelText('Scope'), { target: { value: 'user' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Save secret' }));

    await waitFor(() => expect(upsert).toHaveBeenCalledWith({
      name: 'github_token', value: 's3cret', scope: 'user', agent_id: null, description: null
    }));
  });

  it.each(['tools', 'executors'])('loads cross-panel tool dependencies on a fresh %s deep link', async (tab) => {
    window.history.replaceState({}, '', `/settings?tab=${tab}`);
    render(Settings);
    await waitFor(() => expect(api.tools.executorTools).toHaveBeenCalled());
    await waitFor(() => expect(api.tools.listMcpServerConfigs).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByText('Loading settings')).not.toBeInTheDocument());
  });
});

describe('Claude Code and Codex providers', () => {
  function report(overrides: Partial<HarnessHostReport> = {}): HarnessHostReport {
    return {
      harness: 'claude_code', supported: true, state: 'ready', version: '2.1.0', code: null,
      message: 'Claude Code (2.1.0) is ready.', can_retry: false, shared_provider_message: null, ...overrides
    };
  }
  function executor(id: string, harnesses: HarnessHostReport[], overrides: Partial<ExecutorConfig> = {}): ExecutorConfig {
    return {
      executor_id: id, name: `Machine ${id}`, executor_type: 'websocket', available: true, unavailable_reason: null,
      labels: { zone: 'lab' }, enabled_tools: [], enabled_tool_groups: [], config: {}, local_inference_enabled: true,
      ollama_management_enabled: false, ollama_port: 11434, ollama_endpoint: '', local_inference_config_status: 'confirmed',
      status: 'active', runtime_state: 'active', desired_config_version: 1, applied_config_version: 1,
      runtime_metadata: {}, resource_snapshot: null, harnesses, last_observed_at: null, is_default: false,
      shared: true, owner_email: null, created_at: null, updated_at: null, ...overrides
    } as ExecutorConfig;
  }
  const saved = {
    provider_id: 'claude', display_name: 'Claude', location: 'executor', backend: 'litellm', status: 'active',
    owner_email: 'owner@cognis.local', is_default: false, models: [],
    config: {
      preset: 'claude_code', credential_kind: 'subscription_token', executor_id: 'one', models: [], default_model: '',
      auth_config: { mode: 'secret', secret_name: 'claude-token' }
    }
  } as unknown as LLMProvider;
  const select = (name: RegExp, value: string) =>
    fireEvent.change(screen.getByRole('combobox', { name }), { target: { value } });
  const values = (name: RegExp) => [...screen.getByRole('combobox', { name }).querySelectorAll('option')].map((option) => option.value);

  beforeEach(() => {
    vi.mocked(api.secrets.list).mockResolvedValue([
      { name: 'claude-token', scope: 'system', agent_id: null, description: null, revoked: false }
    ]);
    vi.spyOn(api.llmProviders, 'discoverModelsPreview').mockImplementation(async ({ preset }) => ({
      models: (preset === 'codex_cli' ? ['codex-model'] : ['model-a', 'model-b']).map(defaultModelEntry),
      default_model: preset === 'codex_cli' ? 'codex-model' : 'model-b'
    }));
    vi.spyOn(api.llmProviders, 'anthropicOAuthStatus').mockResolvedValue({
      provider_id: 'claude', status: 'not_started', verification_url: null, authorization_url: null,
      redirect_uri: null, user_code: null, interval: null, expires_at: null, token_expires_at: null
    });
  });

  it('shows the sign-in of a saved provider and keeps its pasted token at hand', async () => {
    vi.mocked(api.llmProviders.list).mockResolvedValue({ items: [saved], has_more: false, cursor: null });
    vi.mocked(api.secrets.list).mockResolvedValue(['claude-token', 'other-token'].map((name) => (
      { name, scope: 'user', agent_id: null, description: null, revoked: false }
    )) as never);
    vi.mocked(api.executor.list).mockResolvedValue([executor('one', [report()])]);
    vi.mocked(api.llmProviders.anthropicOAuthStatus).mockResolvedValue({
      provider_id: 'claude', status: 'authorized', verification_url: null, authorization_url: null,
      redirect_uri: null, user_code: null, interval: null, expires_at: null,
      token_expires_at: Date.UTC(2027, 2, 1, 12) / 1000
    });
    render(Settings);
    await fireEvent.click((await screen.findAllByRole('button', { name: /Claude/ }))[0]);
    expect(await screen.findByText(/Signed in with Claude\. The token works until .*2027/)).toBeInTheDocument();
    expect(api.llmProviders.anthropicOAuthStatus).toHaveBeenCalledWith('claude');
    // The provider reads a token that was pasted by hand, so its picker stays open.
    expect(screen.getByText(/Use a token from/).closest('details')).toHaveAttribute('open');

    // Another credential is chosen but not saved yet: signing in now would write the saved one.
    const credential = screen.getByText(/Use a token from/).closest('details')!.querySelector('select')!;
    await fireEvent.change(credential, { target: { value: 'other-token' } });
    expect(await screen.findByText('Save the provider, then sign in with Claude.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Sign in again|Sign out/ })).not.toBeInTheDocument();
  });

  it('creates a Claude Code provider on an executor without offering the controller', async () => {
    vi.mocked(api.executor.list).mockResolvedValue([executor('one', [report()])]);
    const create = vi.spyOn(api.llmProviders, 'create').mockResolvedValue({ provider_id: 'team-claude' } as never);
    render(Settings);
    await fireEvent.input(await screen.findByPlaceholderText('My OpenAI'), { target: { value: 'Team Claude' } });
    await select(/^Provider type/, 'claude_code');

    expect(screen.queryByRole('combobox', { name: /^Execution location/ })).not.toBeInTheDocument();
    expect(screen.queryByText('Auth mode')).not.toBeInTheDocument();
    expect(values(/^Credential type/)).toEqual(['subscription_token', 'api_key']);
    expect(screen.getByText('Save the provider, then sign in with Claude.')).toBeInTheDocument();
    expect(screen.getByText(/Use a token from/).closest('details')).not.toHaveAttribute('open');
    expect(screen.getByTestId('harness-api-note')).toHaveTextContent("Anthropic's terms don't clearly cover using this subscription for other programs through the Cognis API.");
    expect(screen.getByText("Cognis downloads Claude Code from Anthropic's package. Anthropic's terms apply.")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('combobox', { name: /^Default model/ })).toHaveValue('model-b'));
    expect(screen.queryByText(/No comparison is available/)).not.toBeInTheDocument();
    const list = screen.getByTestId('provider-model-list');
    expect(list).not.toHaveAttribute('open');
    await fireEvent.click(within(list).getByText('2 models'));
    expect(list).toHaveAttribute('open');
    await fireEvent.click(within(list).getAllByRole('button', { name: 'Remove' })[0]);
    expect(within(list).getByText('1 model')).toBeInTheDocument();
    expect(list).toHaveAttribute('open');
    expect(screen.queryByTestId('harness-shared-note')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create provider' })).toBeDisabled();

    await select(/^Executor$/, 'one');
    expect(screen.getByTestId('harness-executor-one')).toHaveTextContent('Ready · 2.1.0');
    await fireEvent.change(screen.getByRole('option', { name: 'claude-token' }).closest('select')!, { target: { value: 'claude-token' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Create provider' }));

    await waitFor(() => expect(create).toHaveBeenCalledOnce());
    const payload = create.mock.calls[0][0] as { location: string; config: Record<string, unknown> };
    expect(payload.location).toBe('executor');
    expect(payload.config).toMatchObject({
      preset: 'claude_code', credential_kind: 'subscription_token', executor_id: 'one',
      auth_config: { mode: 'secret', secret_name: 'claude-token' }, default_model: 'model-b'
    });
    expect((payload.config.models as { model_id: string }[]).map((model) => model.model_id)).toEqual(['model-b']);
    expect(payload.config).not.toHaveProperty('use_responses_api');
  });

  it('opens the model list by itself for a model whose details failed to load', async () => {
    const failed = {
      model_id: 'model-x', provider_metadata: { field_sources: {}, catalog_status: 'enrichment_failed' }
    };
    vi.mocked(api.llmProviders.list).mockResolvedValue({
      items: [{ ...saved, config: { ...saved.config, models: [failed], default_model: 'model-x' } } as LLMProvider],
      has_more: false, cursor: null
    });
    vi.mocked(api.executor.list).mockResolvedValue([executor('one', [report()])]);
    render(Settings);
    await fireEvent.click((await screen.findAllByRole('button', { name: /Claude/ }))[0]);
    const list = await screen.findByTestId('provider-model-list');
    await waitFor(() => expect(list).toHaveAttribute('open'));
    expect(within(list).getByText(/could not be loaded/)).toBeInTheDocument();
    await fireEvent.click(within(list).getByText('1 model'));
    expect(list).not.toHaveAttribute('open');
  });

  it('opens the model list when discovery does not return a configured model', async () => {
    vi.mocked(api.executor.list).mockResolvedValue([executor('one', [report()])]);
    render(Settings);
    await screen.findByPlaceholderText('My OpenAI');
    await select(/^Provider type/, 'claude_code');
    await screen.findByText('2 models');
    vi.mocked(api.llmProviders.discoverModelsPreview).mockResolvedValue({ models: [defaultModelEntry('model-b')] });
    await fireEvent.click(screen.getByRole('button', { name: 'Discover' }));
    const list = screen.getByTestId('provider-model-list');
    await waitFor(() => expect(list).toHaveAttribute('open'));
    expect(within(list).getByText(/Not returned by this discovery/)).toBeInTheDocument();
  });

  it('warns about a shared subscription and a shared key in the agreed words', async () => {
    vi.mocked(api.executor.list).mockResolvedValue([executor('one', [report()])]);
    render(Settings);
    await screen.findByPlaceholderText('My OpenAI');
    await select(/^Provider type/, 'claude_code');
    await select(/^Ownership/, 'system');
    expect(screen.getByTestId('harness-shared-note')).toHaveTextContent("Everyone on this instance will use this Claude subscription. Anthropic's terms don't cover sharing a subscription, and Anthropic may act on it without notice. We recommend that everyone adds their own provider.");
    await select(/^Credential type/, 'api_key');
    expect(screen.getByTestId('harness-shared-note')).toHaveTextContent("Usage by everyone on this instance is billed to this key. People outside your organization need their own key under Anthropic's terms.");
    expect(screen.queryByTestId('harness-api-note')).not.toBeInTheDocument();
    expect(screen.queryByTestId('claude-code-sign-in')).not.toBeInTheDocument();

    await select(/^Provider type/, 'openai');
    expect(screen.getByRole('combobox', { name: /^Execution location/ })).toHaveValue('controller');
    expect(screen.queryByRole('combobox', { name: /^Default model/ })).not.toBeInTheDocument();
    expect(screen.queryByTestId('provider-model-list')).not.toBeInTheDocument();
    expect(screen.getByText(/No comparison is available/)).toBeInTheDocument();
  });

  it('says that a shared provider cannot use a private executor', async () => {
    vi.mocked(api.executor.list).mockResolvedValue([
      executor('one', [report({ shared_provider_message: 'This executor is private.' })], { shared: false })
    ]);
    render(Settings);
    await screen.findByPlaceholderText('My OpenAI');
    await select(/^Provider type/, 'claude_code');
    await select(/^Executor$/, 'one');
    expect(screen.getByTestId('harness-executor-one')).toHaveTextContent('Ready · 2.1.0');

    await select(/^Ownership/, 'system');
    expect(screen.getByTestId('harness-executor-one')).toHaveTextContent("Can't be used");
    expect(screen.getByTestId('harness-executor-one')).toHaveTextContent('This executor is private.');
  });

  it('says for each executor behind the labels why it cannot be used', async () => {
    vi.mocked(api.executor.list).mockResolvedValue([
      executor('one', [report({ state: 'unusable', version: null, code: 'executor_offline', message: 'The executor is not connected.' })]),
      executor('two', [report({ state: 'installing', version: null, message: 'The executor is installing Claude Code.' })], { local_inference_enabled: false, runtime_metadata: { capabilities: { harness_without_local_inference: true } } }),
      executor('elsewhere', [report()], { labels: { zone: 'office' } }),
      executor('old', [report()], { labels: { zone: 'office' }, local_inference_enabled: false })
    ]);
    render(Settings);
    await screen.findByPlaceholderText('My OpenAI');
    await select(/^Provider type/, 'claude_code');
    // Its labels are offered although its local inference is off, but not those of one that needs it.
    expect(screen.getByRole('button', { name: 'Machine two' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Machine old' })).not.toBeInTheDocument();
    await fireEvent.input(screen.getByPlaceholderText('location=local, tier=gpu'), { target: { value: 'zone=lab' } });
    expect(screen.getByTestId('harness-executor-one')).toHaveTextContent("Can't be used");
    expect(screen.getByTestId('harness-executor-one')).toHaveTextContent('The executor is not connected.');
    expect(screen.getByTestId('harness-executor-two')).toHaveTextContent('Installing');
    expect(screen.queryByTestId('harness-executor-elsewhere')).not.toBeInTheDocument();
    await fireEvent.input(screen.getByPlaceholderText('location=local, tier=gpu'), { target: { value: 'zone=none' } });
    expect(screen.getByText('No executor has these labels.')).toBeInTheDocument();
  });

  it('retries a failed installation and follows it without a reload', async () => {
    const listeners: ((event: never) => void)[] = [];
    vi.spyOn(wsClient, 'subscribe').mockImplementation((listener) => { listeners.push(listener as never); return () => {}; });
    vi.mocked(api.llmProviders.list).mockResolvedValue({ items: [saved], has_more: false, cursor: null });
    const list = vi.mocked(api.executor.list).mockResolvedValue([executor('one', [report({
      state: 'install_failed', version: null, code: 'download_failed', message: 'The download failed.', can_retry: true
    })])]);
    const prepare = vi.spyOn(api.llmProviders, 'prepareHarness').mockResolvedValue({} as never);
    render(Settings);
    await fireEvent.click((await screen.findAllByRole('button', { name: /Claude/ }))[0]);
    expect(await screen.findByTestId('harness-executor-one')).toHaveTextContent('The download failed.');
    const executorChoice = screen.getByRole('combobox', { name: /^Executor$/ });
    await fireEvent.change(executorChoice, { target: { value: '' } });
    await fireEvent.input(screen.getByPlaceholderText('location=local, tier=gpu'), { target: { value: 'zone=lab' } });
    expect(screen.getByTestId('harness-executor-one')).toHaveTextContent('The download failed.');
    expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument();
    await fireEvent.input(screen.getByPlaceholderText('location=local, tier=gpu'), { target: { value: '' } });
    await fireEvent.change(executorChoice, { target: { value: 'one' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(prepare).toHaveBeenCalledWith('claude');

    list.mockResolvedValue([executor('one', [report()])]);
    for (const listener of listeners) {
      listener({ type: 'executor_monitor_update', executor_id: 'one', applied_config_version: 1, details_revision: 'next' } as never);
    }
    await waitFor(() => expect(screen.getByTestId('harness-executor-one')).toHaveTextContent('Ready · 2.1.0'));
    expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument();
  });

  it('says that the connection test did not call the model', async () => {
    vi.mocked(api.llmProviders.list).mockResolvedValue({ items: [saved], has_more: false, cursor: null });
    vi.mocked(api.executor.list).mockResolvedValue([executor('one', [report()])]);
    vi.spyOn(api.llmProviders, 'test').mockResolvedValue({
      ok: true, provider_id: 'claude', model_resolved: 'claude-sonnet-5', latency_ms: 40, executor_routed: true,
      executor_id: 'one', executor_backend: 'harness', message: 'Claude Code started. The model was not called.'
    } as never);
    render(Settings);
    await fireEvent.click((await screen.findAllByRole('button', { name: /Claude/ }))[0]);
    await fireEvent.click(await screen.findByRole('button', { name: /^Test/ }));
    expect(await screen.findByText('Claude Code started. The model was not called.')).toBeInTheDocument();
  });

  it('ignores the models of a type that was left while they were loading', async () => {
    vi.mocked(api.executor.list).mockResolvedValue([executor('one', [report()])]);
    let finish!: (result: { models: ModelEntry[]; default_model: string }) => void;
    vi.mocked(api.llmProviders.discoverModelsPreview).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    render(Settings);
    await screen.findByPlaceholderText('My OpenAI');
    await select(/^Provider type/, 'claude_code');
    await select(/^Provider type/, 'openai');
    finish({ models: [defaultModelEntry('model-a')], default_model: 'model-a' });
    await new Promise((resolve) => setTimeout(resolve));
    expect(screen.queryByRole('combobox', { name: /^Default model/ })).not.toBeInTheDocument();
  });

  it('offers Codex once an executor supports it and signs in with ChatGPT', async () => {
    const list = vi.mocked(api.executor.list).mockResolvedValue([executor('one', [report()])]);
    render(Settings);
    await screen.findByPlaceholderText('My OpenAI');
    expect(values(/^Provider type/)).not.toContain('codex_cli');
    cleanup();

    list.mockResolvedValue([executor('one', [report(), report({ harness: 'codex_cli', message: 'Codex is ready.' })])]);
    render(Settings);
    await screen.findByPlaceholderText('My OpenAI');
    await select(/^Provider type/, 'codex_cli');
    expect(screen.getByText('Create the provider first, then start OAuth.')).toBeInTheDocument();
    expect(screen.getByText("Cognis downloads Codex from OpenAI's release. OpenAI's terms apply.")).toBeInTheDocument();
    await waitFor(() => expect(values(/^Default model/)).toContain('codex-model'));
    expect(screen.getByTestId('harness-api-note')).toHaveTextContent(HARNESS_TEXT.codex_cli.apiUse);
    await select(/^Credential type/, 'api_key');
    expect(screen.getByRole('button', { name: 'New' })).toBeInTheDocument();
  });
});
