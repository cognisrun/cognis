import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Agent, PackageConfigSchema } from '$lib/types/api';
import Fixture from './SchemaForm.test-fixture.svelte';
import { initialConfig, planFailure, safeText, validateConfig } from '$lib/packages';

const { listAll, libraryList, libraryItem, projects } = vi.hoisted(() => ({
  listAll: vi.fn(), libraryList: vi.fn(), libraryItem: vi.fn(), projects: vi.fn(),
}));
vi.mock('$lib/api/client', () => ({
  api: {
    agents: { listAll },
    library: { list: libraryList, item: libraryItem },
    projects: { list: projects },
    executor: { list: vi.fn().mockResolvedValue([]) },
    credentials: { list: vi.fn().mockResolvedValue([]) },
  },
}));

const agent = (id: string, name: string) => ({ agent_id: id, name, display_name: name, agent_type: 'primary', status: 'active', avatar_url: null }) as unknown as Agent;

const schema: PackageConfigSchema = {
  type: 'object',
  required: ['collector', 'timezone'],
  properties: {
    collector: {
      type: 'object', title: 'Collector', required: ['agent_id', 'cron'],
      properties: {
        agent_id: { type: 'string', title: 'Agent', 'x-cognis': 'agent' },
        cron: { type: 'string', title: 'Schedule', default: '*/30 7-21 * * *', 'x-cognis': 'cron' },
        enabled: { type: 'boolean', title: 'Enabled', default: true },
      },
    },
    handlers: {
      type: 'array', title: 'Handlers', minItems: 1,
      items: {
        type: 'object', title: 'Handler', required: ['agent_id'],
        properties: {
          agent_id: { type: 'string', title: 'Handler agent', 'x-cognis': 'agent' },
          active_days: { type: 'array', title: 'Active days', items: { type: 'integer', enum: [1, 2, 3] }, default: [1, 2, 3] },
        },
      },
    },
    timezone: { type: 'string', title: 'Timezone', 'x-cognis': 'timezone', default: 'Europe/Prague', 'x-cognis-create-only': true },
    language: { type: 'string', title: 'Language', enum: ['en', 'cs'], default: 'en' },
    limit: { type: 'integer', title: 'Limit' },
    export: {
      type: ['object', 'null'], title: 'Export', default: null,
      properties: { target: { type: 'string', title: 'Target file', 'x-cognis': 'artifact', 'x-cognis-filter': { mime_type: 'application/x-duckdb' } } },
    },
    triage_rules: { type: 'string', title: 'Triage rules', 'x-cognis-agent': true },
  },
};

function mount(props: Partial<{ errors: Record<string, string>; locked: boolean; current: Record<string, unknown> }> = {}) {
  const onvalue = vi.fn();
  render(Fixture, { schema, onvalue, ...props });
  const last = () => onvalue.mock.calls.at(-1)![0] as Record<string, unknown>;
  return { last };
}

describe('package config schema form', () => {
  beforeEach(() => {
    listAll.mockReset(); libraryList.mockReset(); libraryItem.mockReset(); projects.mockReset();
    listAll.mockResolvedValue([agent('agt_1', 'Alice'), agent('agt_2', 'Bob')]);
    libraryList.mockResolvedValue({ items: [{ id: 'att_1', title: 'main.duckdb' }], next_cursor: null });
    libraryItem.mockResolvedValue({ id: 'att_1', title: 'main.duckdb' });
  });

  it('starts from schema defaults', () => {
    const { last } = mount();
    expect(last()).toMatchObject({
      collector: { cron: '*/30 7-21 * * *', enabled: true }, timezone: 'Europe/Prague', language: 'en', export: null, handlers: [],
    });
    expect(screen.getByLabelText(/Schedule/)).toHaveValue('*/30 7-21 * * *');
    expect(screen.getByLabelText('Language')).toHaveValue('en');
  });

  it('prefills the saved configuration over the defaults', () => {
    const { last } = mount({ current: { collector: { agent_id: 'agt_1', cron: '0 8 * * *', enabled: false }, language: 'cs' } });
    expect(last()).toMatchObject({ collector: { agent_id: 'agt_1', cron: '0 8 * * *', enabled: false }, language: 'cs' });
    expect(screen.getByLabelText('Language')).toHaveValue('cs');
  });

  it('picks an agent with the shared agent select', async () => {
    const { last } = mount();
    await waitFor(() => expect(listAll).toHaveBeenCalled());
    await fireEvent.click(screen.getByLabelText(/^Agent/, { selector: 'button' }));
    await fireEvent.click(await screen.findByRole('option', { name: /Bob/ }));
    expect((last().collector as Record<string, unknown>).agent_id).toBe('agt_2');
  });

  it('offers the chosen agent’s profiles, and clears the choice with another agent', async () => {
    listAll.mockResolvedValue([
      { ...agent('agt_1', 'Alice'), agent_profiles: { light: {}, off: { enabled: false } } },
      { ...agent('agt_2', 'Bob'), agent_profiles: { other: {} } },
    ]);
    const withProfile: PackageConfigSchema = {
      type: 'object',
      properties: {
        handlers: {
          type: 'array', title: 'Handlers',
          items: {
            type: 'object',
            properties: {
              agent_id: { type: 'string', title: 'Agent', 'x-cognis': 'agent' },
              agent_profile_id: { type: 'string', title: 'Profile', default: '', 'x-cognis': 'agent_profile', 'x-cognis-profile-of': 'agent_id' },
            },
          },
        },
      },
    };
    const onvalue = vi.fn();
    render(Fixture, { schema: withProfile, onvalue, current: { handlers: [{ agent_id: 'agt_1' }] } });
    const last = () => (onvalue.mock.calls.at(-1)![0] as { handlers: unknown[] }).handlers[0];
    await screen.findByRole('option', { name: 'light' });
    const names = within(screen.getByLabelText('Profile')).getAllByRole('option').map((option) => option.textContent);
    expect(names).toEqual(['The agent’s own setting', 'light']);
    await fireEvent.change(screen.getByLabelText('Profile'), { target: { value: 'light' } });
    expect(last()).toEqual({ agent_id: 'agt_1', agent_profile_id: 'light' });
    await fireEvent.click(screen.getByLabelText(/^Agent/, { selector: 'button' }));
    await fireEvent.click(await screen.findByRole('option', { name: /Bob/ }));
    expect(last()).toEqual({ agent_id: 'agt_2', agent_profile_id: '' });
    expect(await screen.findByRole('option', { name: 'other' })).toBeInTheDocument();
  });

  it('adds and removes array items with their own defaults', async () => {
    const { last } = mount();
    await fireEvent.click(screen.getByRole('button', { name: /Add Handler/ }));
    await fireEvent.click(screen.getByRole('button', { name: /Add Handler/ }));
    expect(last().handlers).toHaveLength(2);
    expect((last().handlers as Array<Record<string, unknown>>)[0].active_days).toEqual([1, 2, 3]);
    await fireEvent.click(screen.getByRole('button', { name: 'Remove Handlers 1' }));
    expect(last().handlers).toHaveLength(1);
  });

  it('keeps the enum order when day choices are toggled', async () => {
    const { last } = mount({ current: { handlers: [{ agent_id: 'agt_1', active_days: [1, 3] }] } });
    const days = within(screen.getByRole('group'));
    await fireEvent.click(days.getByRole('checkbox', { name: '2' }));
    expect((last().handlers as Array<Record<string, unknown>>)[0].active_days).toEqual([1, 2, 3]);
    await fireEvent.click(days.getByRole('checkbox', { name: '1' }));
    expect((last().handlers as Array<Record<string, unknown>>)[0].active_days).toEqual([2, 3]);
  });

  it('writes numbers and selects as typed values', async () => {
    const { last } = mount();
    await fireEvent.input(screen.getByLabelText('Limit'), { target: { value: '12' } });
    expect(last().limit).toBe(12);
    await fireEvent.change(screen.getByLabelText('Language'), { target: { value: 'cs' } });
    expect(last().language).toBe('cs');
  });

  it('turns an optional object on and off', async () => {
    const { last } = mount();
    expect(screen.queryByText('Target file')).not.toBeInTheDocument();
    await fireEvent.click(document.querySelector('[data-field="export"] input[type=checkbox]')!);
    expect(last().export).toEqual({});
    expect(await screen.findByText('Target file')).toBeInTheDocument();
  });

  it('searches Library files of the requested type and stores the chosen one', async () => {
    const { last } = mount({ current: { export: {} } });
    await fireEvent.click(screen.getByRole('button', { name: 'Choose file' }));
    await waitFor(() => expect(libraryList).toHaveBeenCalledWith(expect.objectContaining({ kind: 'artifact', format: 'application/x-duckdb' }), undefined, 20));
    await fireEvent.click(await screen.findByRole('button', { name: /main\.duckdb/ }));
    expect((last().export as Record<string, unknown>).target).toBe('att_1');
    expect(await screen.findByText('main.duckdb')).toBeInTheDocument();
  });

  it('writes the shown timezone into the form and leaves an optional unset one unset', async () => {
    const withZones: PackageConfigSchema = {
      type: 'object', required: ['home'],
      properties: {
        home: { type: 'string', title: 'Home zone', 'x-cognis': 'timezone' },
        other: { type: 'string', title: 'Other zone', 'x-cognis': 'timezone', default: '' },
      },
    };
    const onvalue = vi.fn();
    render(Fixture, { schema: withZones, onvalue });
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
    expect(onvalue.mock.calls.at(-1)![0]).toMatchObject({ home: zone });
    expect(screen.getByLabelText(/^Home zone/)).toHaveValue(zone);
    expect(screen.getByLabelText(/^Other zone/)).toHaveValue('');
    await fireEvent.change(screen.getByLabelText(/^Home zone/), { target: { value: 'UTC' } });
    expect(onvalue.mock.calls.at(-1)![0]).toMatchObject({ home: 'UTC' });
  });

  it('drops the old file list as soon as the search text changes', async () => {
    mount({ current: { export: {} } });
    await fireEvent.click(screen.getByRole('button', { name: 'Choose file' }));
    expect(await screen.findByRole('button', { name: /main\.duckdb/ })).toBeInTheDocument();
    await fireEvent.input(screen.getByRole('searchbox', { name: 'Search files' }), { target: { value: 'other' } });
    expect(screen.queryByRole('button', { name: /main\.duckdb/ })).not.toBeInTheDocument();
  });

  it('hints at cron syntax and at fields that need an agent', async () => {
    mount();
    await fireEvent.input(screen.getByLabelText(/Schedule/), { target: { value: 'often' } });
    expect(screen.getByText(/Five fields/)).toHaveClass('text-warning');
    expect(screen.getByText(/needs judgment/)).toBeInTheDocument();
  });

  it('locks create-only fields of an existing configuration', () => {
    mount({ locked: true });
    expect(screen.getByLabelText(/^Timezone/)).toBeDisabled();
    expect(screen.getByText('Set when the app was created.')).toBeInTheDocument();
  });

  it('shows server errors on their fields, including nested array paths', () => {
    mount({ current: { handlers: [{ agent_id: '' }] }, errors: { language: 'Not a supported language.', 'handlers.0.agent_id': 'Agent not found.' } });
    expect(within(document.querySelector('[data-field="language"]') as HTMLElement).getByRole('alert')).toHaveTextContent('Not a supported language.');
    expect(within(document.querySelector('[data-field="handlers.0.agent_id"]') as HTMLElement).getByRole('alert')).toHaveTextContent('Agent not found.');
  });
});

describe('config validation and server errors', () => {
  it('reports missing required fields and minimum items by path', () => {
    expect(validateConfig(schema, { collector: { cron: '' }, handlers: [], timezone: 'UTC' })).toEqual({
      'collector.agent_id': 'Required.', 'collector.cron': 'Required.', handlers: 'Add at least 1.',
    });
  });

  it('keeps a saved configuration without a timezone as it is', () => {
    const zoned: PackageConfigSchema = { type: 'object', properties: { zone: { type: 'string', 'x-cognis': 'timezone' }, language: { type: 'string', default: 'en' } } };
    expect(initialConfig(zoned, { language: 'cs' })).toEqual({ language: 'cs' });
    expect(initialConfig(zoned)).toMatchObject({ language: 'en', zone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC' });
  });

  it('describes failures in the UI\'s own words, never the server text', () => {
    const failure = (status: number, code: string, details: unknown = null) =>
      planFailure(Object.assign(new Error('relation "t" failed, token abc'), { code, status, details }));
    expect(failure(409, 'plan_stale').message).toBe('Things changed since this was prepared.');
    expect(failure(403, 'forbidden').message).toBe('Only the owner can do this.');
    expect(failure(500, 'internal_error').message).toBe('The server could not complete the request (internal_error).');
    expect(failure(400, 'request_error').message).toBe('The server could not complete the request (status 400).');
    expect(failure(422, 'validation_error', { errors: [{ msg: 'value abc leaked' }] }).general).toEqual(['Some values were rejected.']);
    // Field messages are read from validation responses only.
    expect(failure(500, 'internal_error', { errors: [{ loc: ['name'], msg: 'secret detail' }] }).fields).toEqual({});
  });

  it('copies saved values that are reactive proxies', () => {
    const saved = new Proxy({ collector: { cron: '0 8 * * *' }, handlers: [{ agent_id: 'agt_1' }] }, {});
    expect(initialConfig(schema, saved)).toMatchObject({ collector: { cron: '0 8 * * *' }, handlers: [{ agent_id: 'agt_1' }] });
  });

  it('shows server text as one bounded line', () => {
    expect(safeText(`first\n   second ${'y'.repeat(500)}`, 40)).toHaveLength(40);
    expect(safeText('  a \n b ')).toBe('a b');
  });

  it('maps a 422 body to field paths below the config', () => {
    const error = Object.assign(new Error('Request validation failed'), {
      code: 'validation_error', status: 422,
      details: { errors: [
        { loc: ['body', 'config', 'collector', 'cron'], msg: 'Invalid cron expression' },
        { path: 'handlers/0/agent_id', message: 'Unknown agent' },
        { msg: 'Journal is owned by someone else' },
      ] },
    });
    expect(planFailure(error)).toMatchObject({
      code: 'validation_error',
      fields: { 'collector.cron': 'Invalid cron expression', 'handlers.0.agent_id': 'Unknown agent' },
      general: ['Some values were rejected.'],
    });
  });
});
