import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Agent, PackageConfigSchema } from '$lib/types/api';
import { fixture } from '$lib/packages.fixtures';
import { localTimezone } from '$lib/timezones';
import ConfigurationForm from './ConfigurationForm.svelte';
import { agentSeedMessage } from '$lib/packages';

const { createPlan, listAll, projectList, projectDetail } = vi.hoisted(() => ({
  createPlan: vi.fn(), listAll: vi.fn(), projectList: vi.fn().mockResolvedValue([]), projectDetail: vi.fn(),
}));
vi.mock('$lib/api/client', () => ({
  api: {
    packages: { createPlan },
    agents: { listAll },
    projects: { list: projectList, detail: projectDetail },
  },
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

const schema: PackageConfigSchema = {
  type: 'object', required: ['name', 'language'],
  properties: {
    name: { type: 'string', title: 'Name' },
    language: { type: 'string', title: 'Language', enum: ['en', 'cs'], default: 'en' },
    note: { type: 'string', title: 'Note' },
  },
};

describe('configure form', () => {
  beforeEach(() => { createPlan.mockReset(); listAll.mockReset(); listAll.mockResolvedValue([]); });

  it('plans a new configuration with the entered values and without blank optional ones', async () => {
    const plan = { plan_id: 'pplan_1' };
    createPlan.mockResolvedValue(plan);
    const onPlan = vi.fn();
    render(ConfigurationForm, { packageId: 'cognis.example', schema, agentBrief: null, onPlan });
    await fireEvent.input(screen.getByLabelText(/^Name/), { target: { value: 'Home' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    const request = { package_id: 'cognis.example', action: 'configure', config: { name: 'Home', language: 'en' } };
    await waitFor(() => expect(onPlan).toHaveBeenCalledWith(plan, request));
    expect(createPlan).toHaveBeenCalledWith(request);
  });

  it('plans against the existing configuration when changing settings', async () => {
    createPlan.mockResolvedValue({ plan_id: 'pplan_2' });
    render(ConfigurationForm, { packageId: 'cognis.example', schema, agentBrief: null, configurationId: 'pcfg_1', current: { name: 'Home', language: 'cs' }, onPlan: vi.fn() });
    expect(screen.getByLabelText(/^Name/)).toHaveValue('Home');
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    await waitFor(() => expect(createPlan).toHaveBeenCalledWith({ package_id: 'cognis.example', configuration_id: 'pcfg_1', action: 'configure', config: { name: 'Home', language: 'cs' } }));
  });

  it('blocks an empty required field before any request and clears the error once it is fixed', async () => {
    render(ConfigurationForm, { packageId: 'cognis.example', schema, agentBrief: null, onPlan: vi.fn() });
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    expect(createPlan).not.toHaveBeenCalled();
    expect(screen.getByText('Required.')).toBeInTheDocument();
    expect(screen.getByText('Fix the highlighted fields.')).toBeInTheDocument();
    await fireEvent.input(screen.getByLabelText(/^Name/), { target: { value: 'Home' } });
    expect(screen.queryByText('Required.')).not.toBeInTheDocument();
    expect(screen.queryByText('Fix the highlighted fields.')).not.toBeInTheDocument();
  });

  it('shows a server 422 on the named field and keeps the entered values', async () => {
    createPlan.mockRejectedValue(Object.assign(new Error('Request validation failed'), {
      code: 'validation_error', status: 422,
      details: { errors: [{ loc: ['body', 'config', 'name'], msg: 'Name is already used.' }] },
    }));
    render(ConfigurationForm, { packageId: 'cognis.example', schema, agentBrief: null, onPlan: vi.fn() });
    await fireEvent.input(screen.getByLabelText(/^Name/), { target: { value: 'Home' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    expect(await screen.findByText('Name is already used.')).toBeInTheDocument();
    expect(screen.getByLabelText(/^Name/)).toHaveValue('Home');
  });

  it('tells the agent which configuration a settings change targets', () => {
    const message = agentSeedMessage({ packageId: 'cognis.example', configurationId: 'pcfg_1', brief: null, values: {} });
    expect(message).toContain('Configuration ID: pcfg_1');
  });

  it('offers Continue with agent only when a field needs judgment', () => {
    const { unmount } = render(ConfigurationForm, { packageId: 'cognis.example', schema, agentBrief: null, onPlan: vi.fn() });
    expect(screen.queryByRole('button', { name: 'Continue with agent' })).not.toBeInTheDocument();
    unmount();
    render(ConfigurationForm, {
      packageId: 'cognis.example', agentBrief: null, onPlan: vi.fn(),
      schema: { ...schema, properties: { ...schema.properties, rules: { type: 'string', title: 'Rules', 'x-cognis-agent': true } } },
    });
    expect(screen.getByRole('button', { name: 'Continue with agent' })).toBeInTheDocument();
  });
});

const agent = (id: string, name: string) => ({ agent_id: id, name, display_name: name, agent_type: 'primary', status: 'active', avatar_url: null }) as unknown as Agent;

describe('configure form with the real Journal schema', () => {
  beforeEach(() => {
    createPlan.mockReset(); listAll.mockReset();
    listAll.mockResolvedValue([agent('atlas', 'Atlas'), agent('brook', 'Brook')]);
  });

  it('sends the browser time zone and the schema defaults from an untouched form', async () => {
    const detail = fixture((all) => all.package);
    createPlan.mockResolvedValue({ plan_id: 'pplan_1' });
    render(ConfigurationForm, { packageId: detail.id, schema: detail.config_schema, agentBrief: detail.agent_brief, onPlan: vi.fn() });
    expect(screen.getByLabelText(/^Time zone/)).toHaveValue(localTimezone);

    await fireEvent.click(screen.getAllByLabelText(/^Agent/, { selector: 'button' })[0]);
    await fireEvent.click(await screen.findByRole('option', { name: /Atlas/ }));
    await fireEvent.click(screen.getAllByRole('button', { name: 'Add agent' })[0]);
    await fireEvent.click(screen.getAllByLabelText(/^Agent/, { selector: 'button' })[1]);
    await fireEvent.click(await screen.findByRole('option', { name: /Brook/ }));
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));

    await waitFor(() => expect(createPlan).toHaveBeenCalledOnce());
    const { config } = createPlan.mock.calls[0][0];
    expect(config).toMatchObject({
      collector: { agent_id: 'atlas', cron: '*/30 7-21 * * *', enabled: true },
      handlers: [{ agent_id: 'brook', active_days: [1, 2, 3, 4, 5, 6, 7], cron: '0 7-21 * * *', enabled: true }],
      timezone: localTimezone, triage_interval_minutes: 60, quiet_hours: '22-7', review: null, export: null, dashboard: true,
    });
    // Blank text is left out, so the server applies its own default.
    expect(config).not.toHaveProperty('triage_rules');
  });

  it('keeps a saved configuration as it is, without inventing a time zone', async () => {
    const saved = fixture((all) => all.configuration);
    const detail = fixture((all) => all.package);
    createPlan.mockResolvedValue({ plan_id: 'pplan_1' });
    render(ConfigurationForm, {
      packageId: detail.id, schema: detail.config_schema, agentBrief: null, configurationId: saved.id, current: saved.config, onPlan: vi.fn(),
    });
    expect(screen.getByLabelText(/^Time zone/)).toHaveValue(saved.config.timezone as string);
    expect(screen.getByLabelText(/^Time zone/)).toBeDisabled();
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    await waitFor(() => expect(createPlan).toHaveBeenCalledOnce());
    expect(createPlan.mock.calls[0][0].config.timezone).toBe(saved.config.timezone);
  });

  it('offers Continue with agent because of the triage rules', () => {
    const detail = fixture((all) => all.package);
    render(ConfigurationForm, { packageId: detail.id, schema: detail.config_schema, agentBrief: detail.agent_brief, onPlan: vi.fn() });
    expect(screen.getByRole('button', { name: 'Continue with agent' })).toBeInTheDocument();
    expect(screen.getByText(/needs judgment/)).toBeInTheDocument();
  });

  it('shows the server error for a time zone it rejects on that field', async () => {
    const detail = fixture((all) => all.package);
    const { apiError } = await import('$lib/packages.fixtures');
    createPlan.mockRejectedValue(apiError(fixture((all) => all.errors.invalid_config)));
    render(ConfigurationForm, { packageId: detail.id, schema: detail.config_schema, agentBrief: null, onPlan: vi.fn() });
    await fireEvent.click(screen.getAllByLabelText(/^Agent/, { selector: 'button' })[0]);
    await fireEvent.click(await screen.findByRole('option', { name: /Atlas/ }));
    await fireEvent.click(screen.getAllByRole('button', { name: 'Add agent' })[0]);
    await fireEvent.click(screen.getAllByLabelText(/^Agent/, { selector: 'button' })[1]);
    await fireEvent.click(await screen.findByRole('option', { name: /Brook/ }));
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    const field = await screen.findByText('Choose a valid time zone.');
    expect(field.closest('[data-field]')).toHaveAttribute('data-field', 'timezone');
  });
});

describe('agent hand-off message', () => {
  it('carries the package id, the brief and the current values as JSON', () => {
    const message = agentSeedMessage({ packageId: 'cognis.example', brief: 'Ask about triage rules.', values: { name: 'Home', note: '', collector: { agent_id: 'agt_1' } } });
    expect(message).toContain('Package ID: cognis.example');
    expect(message).toContain('Ask about triage rules.');
    expect(message).toContain(JSON.stringify({ name: 'Home', collector: { agent_id: 'agt_1' } }, null, 2));
    expect(message).toContain('package_plan');
    expect(message).not.toContain('Project ID');
  });

  it('names the project of a new setup, and leaves it out for an app that exists', () => {
    const project = agentSeedMessage({ packageId: 'cognis.example', projectId: 'proj_a', brief: null, values: {} });
    expect(project).toContain('Project ID: proj_a');
    expect(project).toContain('project_id');
    const existing = agentSeedMessage({ packageId: 'cognis.example', configurationId: 'pcfg_1', projectId: 'proj_a', brief: null, values: {} });
    expect(existing).not.toContain('Project ID');
  });
});

describe('configure form in a project', () => {
  const journal = () => fixture((all) => all.package);
  const projectOf = (id: string, name: string, role: string, agents: string[] = []) => ({
    project_id: id, name, caller_role: role, status: 'active',
    agents: agents.map((agent_id) => ({ agent_id, is_owned_by_caller: true })),
  });
  const rejection = (status: number, code: string, message: string, details?: unknown) => Object.assign(new Error(message), { code, status, details });
  const agentButton = (index: number) => screen.getAllByLabelText(/^Agent/, { selector: 'button' })[index];
  const pick = async (index: number, name: RegExp) => {
    await fireEvent.click(agentButton(index));
    await fireEvent.click(await screen.findByRole('option', { name }));
  };
  const fillAgents = async () => {
    await pick(0, /Atlas/);
    await fireEvent.click(screen.getAllByRole('button', { name: 'Add agent' })[0]);
    await pick(1, /Atlas/);
  };

  beforeEach(() => {
    createPlan.mockReset(); listAll.mockReset(); projectDetail.mockReset(); projectList.mockReset();
    listAll.mockResolvedValue([agent('atlas', 'Atlas'), agent('brook', 'Brook')]);
    projectList.mockResolvedValue([]);
  });

  it('names the project it started from, lists only the agents that work in it and plans in it', async () => {
    projectDetail.mockResolvedValue({ ...projectOf('proj_a', 'Marketing', 'member', ['atlas']), agents: [
      { agent_id: 'atlas', is_owned_by_caller: true }, { agent_id: 'brook', is_owned_by_caller: false },
    ] });
    createPlan.mockResolvedValue({ plan_id: 'pplan_1' });
    const detail = journal();
    render(ConfigurationForm, { packageId: detail.id, schema: detail.config_schema, agentBrief: null, projectId: 'proj_a', projectLocked: true, onPlan: vi.fn() });
    const field = await screen.findByTestId('project-choice');
    expect(field).toHaveTextContent('Marketing');
    expect(screen.queryByRole('combobox', { name: 'Project' })).not.toBeInTheDocument();
    expect(projectList).not.toHaveBeenCalled();

    // Brook is the person's agent but does not work in the project; the other one is not theirs.
    await waitFor(async () => {
      await fireEvent.click(agentButton(0));
      expect(within(screen.getByRole('listbox')).getAllByRole('option').map((option) => option.textContent?.trim())).toEqual([expect.stringContaining('Atlas')]);
    });
    await fireEvent.keyDown(document, { key: 'Escape' });
    await fillAgents();
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    await waitFor(() => expect(createPlan).toHaveBeenCalledOnce());
    expect(createPlan.mock.calls[0][0]).toMatchObject({ package_id: detail.id, action: 'configure', project_id: 'proj_a' });
    expect(createPlan.mock.calls[0][0]).not.toHaveProperty('configuration_id');
  });

  it('offers the projects the person can work in, and a choice the project does not allow is cleared', async () => {
    projectList.mockResolvedValue([projectOf('proj_a', 'Marketing', 'member'), projectOf('proj_b', 'Legal', 'viewer'), projectOf('proj_c', 'Design', 'manager')]);
    projectDetail.mockResolvedValue(projectOf('proj_a', 'Marketing', 'member', ['atlas']));
    const detail = journal();
    render(ConfigurationForm, { packageId: detail.id, schema: detail.config_schema, agentBrief: null, onPlan: vi.fn() });
    const select = await screen.findByRole('combobox', { name: 'Project' });
    expect(Array.from(select.querySelectorAll('option')).map((option) => option.textContent)).toEqual(['Just for me', 'Marketing', 'Design']);

    await pick(0, /Brook/);
    expect(agentButton(0)).toHaveTextContent('Brook');
    await fireEvent.change(select, { target: { value: 'proj_a' } });
    await waitFor(() => expect(agentButton(0)).toHaveTextContent('Select an agent'));
    expect(screen.queryByText('Required.')).not.toBeInTheDocument();
  });

  it('says so when none of the person’s agents works in the project', async () => {
    projectDetail.mockResolvedValue(projectOf('proj_a', 'Marketing', 'member', []));
    const detail = journal();
    render(ConfigurationForm, { packageId: detail.id, schema: detail.config_schema, agentBrief: null, projectId: 'proj_a', projectLocked: true, onPlan: vi.fn() });
    expect(await screen.findByText(/None of your agents is assigned to this project yet/)).toBeInTheDocument();
  });

  it('plans the setting changes of a project app without naming its project again, and keeps the saved agents', async () => {
    const saved = fixture((all) => all.configuration);
    // No agent of the person works in the project any more: the saved choices stay as they are, for the server to judge.
    const config = saved.config as { collector: { agent_id: string }; handlers: { agent_id: string }[] };
    projectDetail.mockResolvedValue(projectOf('proj_a', 'Marketing', 'member', []));
    createPlan.mockResolvedValue({ plan_id: 'pplan_2' });
    const detail = journal();
    render(ConfigurationForm, {
      packageId: detail.id, schema: detail.config_schema, agentBrief: null, configurationId: saved.id, current: saved.config,
      projectId: 'proj_a', projectLocked: true, onPlan: vi.fn(),
    });
    expect(await screen.findByTestId('project-choice')).toHaveTextContent('Marketing');
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    await waitFor(() => expect(createPlan).toHaveBeenCalledOnce());
    expect(createPlan.mock.calls[0][0]).toMatchObject({ configuration_id: saved.id });
    expect(createPlan.mock.calls[0][0]).not.toHaveProperty('project_id');
    expect(createPlan.mock.calls[0][0].config).toMatchObject({
      collector: { agent_id: config.collector.agent_id }, handlers: config.handlers.map((handler) => ({ agent_id: handler.agent_id })),
    });
  });

  it('plans nothing, and lists no agent, until the agents of the project are read', async () => {
    let finish!: (value: unknown) => void;
    projectDetail.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const detail = journal();
    render(ConfigurationForm, { packageId: detail.id, schema: detail.config_schema, agentBrief: null, projectId: 'proj_a', projectLocked: true, onPlan: vi.fn() });
    expect(screen.getByRole('button', { name: 'Review changes' })).toBeDisabled();
    await fireEvent.click(agentButton(0));
    expect(screen.queryAllByRole('option').filter((option) => /Atlas|Brook/.test(option.textContent ?? ''))).toEqual([]);
    expect(screen.queryByText(/None of your agents is assigned/)).not.toBeInTheDocument();
    finish(projectOf('proj_a', 'Marketing', 'member', ['atlas']));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Review changes' })).toBeEnabled());
  });

  it('never plans for the previous project while the chosen one is being read', async () => {
    projectList.mockResolvedValue([projectOf('proj_a', 'Marketing', 'member'), projectOf('proj_c', 'Design', 'manager')]);
    let finishDesign!: (value: unknown) => void;
    projectDetail.mockImplementation((id: string) => (id === 'proj_a'
      ? Promise.resolve(projectOf('proj_a', 'Marketing', 'member', ['atlas']))
      : new Promise((resolve) => { finishDesign = resolve; })));
    createPlan.mockResolvedValue({ plan_id: 'pplan_1' });
    const detail = journal();
    render(ConfigurationForm, { packageId: detail.id, schema: detail.config_schema, agentBrief: null, onPlan: vi.fn() });
    const select = await screen.findByRole('combobox', { name: 'Project' });
    await fireEvent.change(select, { target: { value: 'proj_a' } });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Review changes' })).toBeEnabled());
    await fillAgents();

    // Design is chosen, and its agents are not known yet: the form cannot plan, and offers no agent of Marketing.
    await fireEvent.change(select, { target: { value: 'proj_c' } });
    expect(screen.getByRole('button', { name: 'Review changes' })).toBeDisabled();
    await fireEvent.submit(screen.getByRole('form', { name: 'Configure' }));
    expect(createPlan).not.toHaveBeenCalled();
    finishDesign(projectOf('proj_c', 'Design', 'manager', ['atlas', 'brook']));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Review changes' })).toBeEnabled());
    // Atlas works in Design as well, so the choice made under Marketing stays.
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    await waitFor(() => expect(createPlan).toHaveBeenCalledOnce());
    expect(createPlan.mock.calls[0][0]).toMatchObject({ project_id: 'proj_c', config: { collector: { agent_id: 'atlas' } } });
  });

  it('does not plan a new setup in a project it could not read, and plans once it can', async () => {
    projectDetail.mockRejectedValueOnce(new Error('offline')).mockResolvedValue(projectOf('proj_a', 'Marketing', 'member', ['atlas']));
    createPlan.mockResolvedValue({ plan_id: 'pplan_1' });
    const detail = journal();
    render(ConfigurationForm, { packageId: detail.id, schema: detail.config_schema, agentBrief: null, projectId: 'proj_a', projectLocked: true, onPlan: vi.fn() });
    expect(await screen.findByText('This project is no longer available to you.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Review changes' })).toBeDisabled();
    await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Review changes' })).toBeEnabled());
    expect(screen.queryByText('This project is no longer available to you.')).not.toBeInTheDocument();
  });

  it('shows an agent the project refuses on that agent’s field, in plain words', async () => {
    projectDetail.mockResolvedValue(projectOf('proj_a', 'Marketing', 'member', ['atlas']));
    createPlan.mockRejectedValue(rejection(422, 'agent_not_usable_in_project', 'This agent is not assigned to the project.', {
      errors: [{ path: 'collector.agent_id', message: 'This agent is not assigned to the project.' }],
    }));
    const detail = journal();
    render(ConfigurationForm, { packageId: detail.id, schema: detail.config_schema, agentBrief: null, projectId: 'proj_a', projectLocked: true, onPlan: vi.fn() });
    await screen.findByTestId('project-choice');
    await waitFor(() => expect(projectDetail).toHaveBeenCalled());
    await fillAgents();
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    const field = await screen.findByText('This agent is not assigned to the project.');
    expect(field.closest('[data-field]')).toHaveAttribute('data-field', 'collector.agent_id');
    expect(screen.getByText('Choose agents that are assigned to this project.')).toBeInTheDocument();
    expect(screen.queryByText(/agent_not_usable_in_project|Planning failed|server rejected/)).not.toBeInTheDocument();
  });

  it.each([
    [403, 'project_forbidden', 'You need to be a member of this project to set up an app in it.'],
    [404, 'project_not_found', 'This project is no longer available to you.'],
  ])('says in one sentence why a %i for the project stops the setup', async (status, code, sentence) => {
    projectDetail.mockResolvedValue(projectOf('proj_a', 'Marketing', 'member', ['atlas']));
    createPlan.mockRejectedValue(rejection(status, code, 'internal text that must not show'));
    const detail = journal();
    render(ConfigurationForm, { packageId: detail.id, schema: detail.config_schema, agentBrief: null, projectId: 'proj_a', projectLocked: true, onPlan: vi.fn() });
    await screen.findByTestId('project-choice');
    await waitFor(() => expect(projectDetail).toHaveBeenCalled());
    await fillAgents();
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    expect(await screen.findByText(sentence, { selector: '[role="alert"]' })).toBeInTheDocument();
    expect(screen.queryByText(/internal text|Planning failed/)).not.toBeInTheDocument();
  });

  it('keeps the project picker still while the setup is being planned', async () => {
    projectList.mockResolvedValue([projectOf('proj_a', 'Marketing', 'member'), projectOf('proj_c', 'Design', 'manager')]);
    projectDetail.mockImplementation((id: string) => Promise.resolve(projectOf(id, id === 'proj_a' ? 'Marketing' : 'Design', 'member', ['atlas', 'brook'])));
    let finish!: (value: unknown) => void;
    createPlan.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const detail = journal();
    const onPlan = vi.fn();
    render(ConfigurationForm, { packageId: detail.id, schema: detail.config_schema, agentBrief: null, onPlan });
    const select = await screen.findByRole('combobox', { name: 'Project' });
    await fireEvent.change(select, { target: { value: 'proj_a' } });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Review changes' })).toBeEnabled());
    await fillAgents();
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    // The request for Marketing is in flight: the project cannot be switched to Design under it.
    expect(await screen.findByRole('button', { name: 'Planning…' })).toBeDisabled();
    expect(select).toBeDisabled();
    finish({ plan_id: 'pplan_1' });
    await waitFor(() => expect(onPlan).toHaveBeenCalledOnce());
    expect(onPlan.mock.calls[0][1]).toMatchObject({ project_id: 'proj_a' });
    expect(select).toBeEnabled();
  });

  it('still plans the settings of an existing project app when its project cannot be read, listing only its saved agents', async () => {
    projectDetail.mockRejectedValue(new Error('offline'));
    createPlan.mockResolvedValue({ plan_id: 'pplan_2' });
    listAll.mockResolvedValue([agent('atlas', 'Atlas'), agent('brook', 'Brook'), agent('cedar', 'Cedar'), agent('dune', 'Dune')]);
    const saved = fixture((all) => all.configuration);
    const detail = journal();
    render(ConfigurationForm, {
      packageId: detail.id, schema: detail.config_schema, agentBrief: null, configurationId: saved.id, current: saved.config,
      projectId: 'proj_a', projectLocked: true, onPlan: vi.fn(),
    });
    // The error shows inline, and no agent that was not already chosen is offered as a replacement.
    expect(await screen.findByText('This project is no longer available to you.')).toBeInTheDocument();
    await fireEvent.click(agentButton(0));
    expect(within(screen.getByRole('listbox')).getAllByRole('option').map((option) => option.textContent?.trim())).toEqual([
      expect.stringContaining('Atlas'), expect.stringContaining('Brook'), expect.stringContaining('Cedar'),
    ]);
    await fireEvent.keyDown(document, { key: 'Escape' });
    await fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    await waitFor(() => expect(createPlan).toHaveBeenCalledOnce());
    expect(createPlan.mock.calls[0][0]).not.toHaveProperty('project_id');
  });
});
