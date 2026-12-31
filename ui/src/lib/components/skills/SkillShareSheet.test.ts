import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SkillShareSheet from './SkillShareSheet.svelte';

const { addShare, projectList, session } = vi.hoisted(() => ({ addShare: vi.fn(), projectList: vi.fn(), session: { role: 'user' } }));
vi.mock('$lib/stores/auth', () => ({ auth: { subscribe: (run: (value: unknown) => void) => { run({ user: { email: 'owner@example.com', role: session.role } }); return () => {}; } } }));
vi.mock('$lib/api/client', () => ({
  ApiError: class extends Error {
    status: number; code: string;
    constructor(message: string, options: { status: number; code?: string }) { super(message); this.status = options.status; this.code = options.code ?? 'request_error'; }
  },
  api: { skills: { addShare }, projects: { list: projectList } },
}));

import { ApiError } from '$lib/api/client';

const project = (name: string, role: string, status = 'active') => ({ project_id: `proj_${name.toLowerCase()}`, name, caller_role: role, status });
const created = { share_id: 'shr_1', skill_id: 'skill_1', audience_type: 'user', audience_id: 'alice@example.org', audience_label: 'Alice', granted_by: 'owner@example.com', granted_at: '2026-12-10T10:00:00Z' };

function open() {
  const onClose = vi.fn();
  const onShared = vi.fn();
  render(SkillShareSheet, { open: true, skillId: 'skill_1', skillName: 'Release notes', onClose, onShared });
  return { onClose, onShared };
}
const choice = (name: string) => screen.getByRole('radio', { name });

describe('share sheet', () => {
  beforeEach(() => {
    Element.prototype.animate = vi.fn(() => ({ cancel() {}, finish() {}, onfinish: null, finished: Promise.resolve() })) as unknown as typeof Element.prototype.animate;
    session.role = 'user';
    addShare.mockReset(); projectList.mockReset();
    projectList.mockResolvedValue([
      project('Marketing', 'owner'), project('Design', 'manager'), project('Sales', 'member'), project('Legal', 'viewer'), project('Archive', 'owner', 'archived'),
    ]);
  });

  it('offers people and projects to everyone, and everyone only to admins', async () => {
    open();
    expect(screen.getAllByRole('radio').map((radio) => (radio as HTMLInputElement).parentElement?.textContent?.trim())).toEqual(['People', 'Project']);
  });

  it('offers everyone to an admin', async () => {
    session.role = 'admin';
    open();
    expect(screen.getAllByRole('radio').map((radio) => (radio as HTMLInputElement).parentElement?.textContent?.trim())).toEqual(['People', 'Project', 'Everyone']);
  });

  it('lists only the projects the person manages or owns', async () => {
    open();
    await fireEvent.click(choice('Project'));
    const select = await screen.findByRole('combobox', { name: 'Project' });
    expect(within(select).getAllByRole('option').map((option) => option.textContent)).toEqual(['Choose a project', 'Marketing', 'Design']);
  });

  it('says so when the person manages no project', async () => {
    projectList.mockResolvedValue([project('Sales', 'member')]);
    open();
    await fireEvent.click(choice('Project'));
    expect(await screen.findByText(/You are not a manager or owner of any project yet/)).toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: 'Project' })).not.toBeInTheDocument();
  });

  it('shares with a person by email and closes', async () => {
    addShare.mockResolvedValue(created);
    const { onClose, onShared } = open();
    const share = screen.getByRole('button', { name: 'Share' });
    expect(share).toBeDisabled();
    await fireEvent.input(screen.getByLabelText('Email or username'), { target: { value: ' Alice@Example.org ' } });
    await fireEvent.click(share);
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(addShare).toHaveBeenCalledWith('skill_1', { audience_type: 'user', audience_id: 'Alice@Example.org' });
    expect(onShared).toHaveBeenCalledWith(created);
  });

  it('shares with a project', async () => {
    addShare.mockResolvedValue({ ...created, audience_type: 'project', audience_id: 'proj_design', audience_label: 'Design' });
    const { onShared } = open();
    await fireEvent.click(choice('Project'));
    await fireEvent.change(await screen.findByRole('combobox', { name: 'Project' }), { target: { value: 'proj_design' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Share' }));
    await waitFor(() => expect(onShared).toHaveBeenCalled());
    expect(addShare).toHaveBeenCalledWith('skill_1', { audience_type: 'project', audience_id: 'proj_design' });
  });

  it('shares with everyone, for an admin', async () => {
    session.role = 'admin';
    addShare.mockResolvedValue({ ...created, audience_type: 'instance', audience_id: null, audience_label: 'Everyone' });
    const { onShared } = open();
    await fireEvent.click(choice('Everyone'));
    expect(screen.getByText('Everyone in this Cognis can find and use this skill.')).toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: 'Share with everyone' }));
    await waitFor(() => expect(onShared).toHaveBeenCalled());
    expect(addShare).toHaveBeenCalledWith('skill_1', { audience_type: 'instance' });
  });

  it('creates the share once and cannot be dismissed while it is being created', async () => {
    let finish!: (value: typeof created) => void;
    addShare.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const { onClose, onShared } = open();
    await fireEvent.input(screen.getByLabelText('Email or username'), { target: { value: 'alice@example.org' } });
    const share = screen.getByRole('button', { name: 'Share' });
    await fireEvent.click(share);
    // A control stays focusable for the focus trap, and a second press does nothing.
    const sharing = await screen.findByRole('button', { name: 'Sharing…' });
    expect(sharing).toBeEnabled();
    await fireEvent.click(sharing);
    await fireEvent.keyDown(document, { key: 'Escape' });
    expect(addShare).toHaveBeenCalledOnce();
    expect(onClose).not.toHaveBeenCalled();
    finish(created);
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
    expect(onShared).toHaveBeenCalledWith(created);
  });

  it('keeps focus inside the sheet when Enter submits from the email field', async () => {
    let finish!: (value: typeof created) => void;
    addShare.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const { onClose } = open();
    const field = screen.getByLabelText('Email or username');
    await fireEvent.input(field, { target: { value: 'alice@example.org' } });
    (field as HTMLInputElement).focus();
    // Enter in a field submits the form.
    await fireEvent.submit(field.closest('form')!);
    const sharing = await screen.findByRole('button', { name: 'Sharing…' });
    // The field is disabled now: focus has moved to the one control left, and Tab stays on it.
    expect(field).toBeDisabled();
    expect(document.activeElement).toBe(sharing);
    expect(await fireEvent.keyDown(sharing, { key: 'Tab' })).toBe(false);
    expect(await fireEvent.keyDown(sharing, { key: 'Tab', shiftKey: true })).toBe(false);
    finish(created);
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
  });

  it.each([
    ['project', 403, 'You can only share with projects you manage or own.'],
    ['project', 404, 'That project or this skill is no longer available.'],
    ['user', 404, 'This skill is no longer available.'],
    ['user', 422, 'Enter the email or username of another active Cognis user.'],
    ['user', 403, 'Only the person who owns this skill can share it.'],
  ])('shows a %s share that failed with %i in plain words, and stays open', async (kind, status, message) => {
    addShare.mockRejectedValue(new ApiError('internal detail with skill_1 and proj_design', { status, code: 'x' }));
    const { onClose, onShared } = open();
    if (kind === 'project') {
      await fireEvent.click(choice('Project'));
      await fireEvent.change(await screen.findByRole('combobox', { name: 'Project' }), { target: { value: 'proj_design' } });
    } else {
      await fireEvent.input(screen.getByLabelText('Email or username'), { target: { value: 'bob@example.org' } });
    }
    await fireEvent.click(screen.getByRole('button', { name: 'Share' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(screen.getByRole('alert')).not.toHaveTextContent(/skill_1|proj_|internal/);
    expect(onClose).not.toHaveBeenCalled();
    expect(onShared).not.toHaveBeenCalled();
  });
});
