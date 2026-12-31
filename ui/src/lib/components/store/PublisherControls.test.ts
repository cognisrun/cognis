import { fireEvent, render, screen } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { packagesSource } from '$lib/packages.fixtures';
import { storeFixtures } from '$lib/store.fixtures';
import PublisherControls from './PublisherControls.svelte';

const { notesApp } = storeFixtures(packagesSource());

const { setVisibility, projectList } = vi.hoisted(() => ({ setVisibility: vi.fn(), projectList: vi.fn() }));
vi.mock('$lib/api/client', () => {
  class ApiError extends Error {
    code: string; status: number; details: Record<string, unknown> | null;
    constructor(message: string, options: { code?: string; status: number; details?: Record<string, unknown> | null }) {
      super(message); this.code = options.code ?? 'request_error'; this.status = options.status; this.details = options.details ?? null;
    }
  }
  return { ApiError, api: { store: { setVisibility }, projects: { list: projectList } } };
});
const { ApiError } = await import('$lib/api/client');

const project = (project_id: string, name: string, caller_role: string) => ({ project_id, name, caller_role, status: 'active' });
const shown = (visibility: 'private' | 'projects' | 'people' | 'everyone' = 'everyone', targets: string[] = []) =>
  notesApp({ publisher_can_manage: true, publisher_visibility: { visibility, targets, target_usernames: Object.fromEntries(targets.filter((item) => item.includes('@')).map((item) => [item, item.split('@')[0]])) } });
const save = () => fireEvent.click(screen.getByRole('button', { name: 'Save' }));

describe('who can see my app', () => {
  beforeEach(() => {
    setVisibility.mockReset(); projectList.mockReset();
    projectList.mockResolvedValue([project('proj_a', 'Marketing', 'member'), project('proj_b', 'Legal', 'viewer'), project('proj_c', 'Design', 'owner')]);
    setVisibility.mockResolvedValue({});
  });

  it('starts from what is saved and offers the four choices', () => {
    render(PublisherControls, { product: shown('everyone'), onChanged: vi.fn() });
    const group = screen.getByRole('radiogroup', { name: 'Who can see this app' });
    expect(Array.from(group.querySelectorAll('label')).map((label) => label.textContent?.trim())).toEqual(['Only me', 'Projects', 'People', 'Everyone']);
    expect(screen.getByRole('radio', { name: 'Everyone' })).toBeChecked();
  });

  it('saves a change to only the publisher', async () => {
    const onChanged = vi.fn();
    render(PublisherControls, { product: shown('everyone'), onChanged });
    await fireEvent.click(screen.getByRole('radio', { name: 'Only me' }));
    await save();
    expect(setVisibility).toHaveBeenCalledExactlyOnceWith('local.alice.notes', { visibility: 'private', targets: [] });
    expect(onChanged).toHaveBeenCalledWith('Who can see this app is now: Only me.');
  });

  it('picks among the projects the person works in, and needs at least one', async () => {
    render(PublisherControls, { product: shown('private'), onChanged: vi.fn() });
    await fireEvent.click(screen.getByRole('radio', { name: 'Projects' }));
    // Legal is a project the person can only read.
    expect(await screen.findByRole('checkbox', { name: 'Marketing' })).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'Design' })).toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: 'Legal' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    await fireEvent.click(screen.getByRole('checkbox', { name: 'Marketing' }));
    await save();
    expect(setVisibility).toHaveBeenCalledExactlyOnceWith('local.alice.notes', { visibility: 'projects', targets: ['proj_a'] });
  });

  it('keeps a saved project the person can no longer choose until they untick it', async () => {
    const onChanged = vi.fn();
    render(PublisherControls, { product: shown('projects', ['proj_a', 'proj_gone']), onChanged });
    const gone = await screen.findByRole('checkbox', { name: 'A project you can no longer choose' });
    expect(gone).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'Marketing' })).toBeChecked();
    await fireEvent.click(gone);
    await save();
    expect(setVisibility).toHaveBeenCalledExactlyOnceWith('local.alice.notes', { visibility: 'projects', targets: ['proj_a'] });
  });

  it('adds people by their email or username and can take one back', async () => {
    render(PublisherControls, { product: shown('private'), onChanged: vi.fn() });
    await fireEvent.click(screen.getByRole('radio', { name: 'People' }));
    const field = screen.getByLabelText('Email or username');
    const add = screen.getByRole('button', { name: 'Add' });
    expect(add).toBeDisabled();
    await fireEvent.input(field, { target: { value: 'not an email' } });
    expect(add).toBeDisabled();
    await fireEvent.input(field, { target: { value: 'Bob@Example.org' } });
    await fireEvent.click(add);
    await fireEvent.input(field, { target: { value: '@Carol' } });
    await fireEvent.click(add);
    const chosen = screen.getByRole('list', { name: 'People that can see it' });
    expect(chosen).toHaveTextContent('Bob@Example.org');
    expect(chosen).toHaveTextContent('@Carol');
    await fireEvent.click(screen.getByRole('button', { name: 'Remove @Carol' }));
    await save();
    expect(setVisibility).toHaveBeenCalledExactlyOnceWith('local.alice.notes', { visibility: 'people', targets: ['Bob@Example.org'] });
  });

  it('shows the plain reason when someone cannot be chosen, and keeps the choice', async () => {
    setVisibility.mockRejectedValue(new ApiError('Choose people with an account.', { code: 'invalid_visibility', status: 422 }));
    const onChanged = vi.fn();
    render(PublisherControls, { product: shown('private'), onChanged });
    await fireEvent.click(screen.getByRole('radio', { name: 'People' }));
    await fireEvent.input(screen.getByLabelText('Email or username'), { target: { value: 'nobody@example.org' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Add' }));
    await save();
    expect(await screen.findByRole('alert')).toHaveTextContent('Choose people with an account.');
    expect(onChanged).not.toHaveBeenCalled();
    expect(screen.getByRole('list', { name: 'People that can see it' })).toHaveTextContent('nobody@example.org');
  });

  it('shows the saved choice again when the product is read again', async () => {
    const { rerender } = render(PublisherControls, { product: shown('everyone'), onChanged: vi.fn() });
    await fireEvent.click(screen.getByRole('radio', { name: 'Only me' }));
    await rerender({ product: shown('people', ['bob@example.org']), onChanged: vi.fn() });
    expect(screen.getByRole('radio', { name: 'People' })).toBeChecked();
    expect(screen.getByRole('list', { name: 'People that can see it' })).toHaveTextContent('bob@example.org (@bob)');
  });
});
