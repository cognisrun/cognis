import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ProjectSkills from './ProjectSkills.svelte';
import { ProjectSkillList } from '$lib/projects/project-skills.svelte';

const { projectSkills, removeShare, session } = vi.hoisted(() => ({ projectSkills: vi.fn(), removeShare: vi.fn(), session: { role: 'user' } }));
vi.mock('$lib/stores/auth', () => ({ auth: { subscribe: (run: (value: unknown) => void) => { run({ user: { email: 'owner@example.com', role: session.role } }); return () => {}; } } }));
vi.mock('$lib/api/client', () => ({
  ApiError: class extends Error {
    status: number; code: string;
    constructor(message: string, options: { status: number; code?: string }) { super(message); this.status = options.status; this.code = options.code ?? 'request_error'; }
  },
  api: { projects: { skills: projectSkills }, skills: { removeShare } },
}));

import { ApiError } from '$lib/api/client';

const skill = (id: string, name: string, ownerEmail: string | null, grantedBy = ownerEmail ?? 'owner@example.com') => ({
  skill_id: id, name, description: `${name} helps with releases.`, owner_email: ownerEmail, share_id: `shr_${id}`, granted_by: grantedBy, granted_at: '2026-12-10T10:00:00Z',
});

function listOf(projectId = 'proj_1') {
  const list = new ProjectSkillList();
  list.open(projectId, undefined);
  return list;
}

describe('project skills section', () => {
  beforeEach(() => {
    session.role = 'user';
    projectSkills.mockReset(); removeShare.mockReset();
    projectSkills.mockResolvedValue([skill('s1', 'Release notes', 'owner@example.com'), skill('s2', 'Style guide', 'alice@example.org')]);
  });

  it('lists the shared skills with who owns and shared them', async () => {
    render(ProjectSkills, { list: listOf(), canManage: true });
    const rows = await screen.findAllByTestId('project-skill');
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('Release notes');
    expect(rows[0]).toHaveTextContent('Release notes helps with releases.');
    expect(rows[0]).toHaveTextContent('Owned by you · Shared by you');
    expect(rows[1]).toHaveTextContent('Owned by alice@example.org · Shared by alice@example.org');
    expect(projectSkills).toHaveBeenCalledWith('proj_1');
  });

  it('lets a manager take a skill out of the project', async () => {
    removeShare.mockResolvedValue(undefined);
    const list = listOf();
    render(ProjectSkills, { list, canManage: true });
    await fireEvent.click(await screen.findByRole('button', { name: 'Remove Style guide from this project' }));
    await waitFor(() => expect(screen.queryByText('Style guide')).not.toBeInTheDocument());
    expect(removeShare).toHaveBeenCalledWith('s2', 'shr_s2');
    expect(screen.getByText('Release notes')).toBeInTheDocument();
    // The count the page shows comes from the same list.
    expect(list.items).toHaveLength(1);
  });

  it('keeps the removal when the person leaves the tab and comes back before it finished', async () => {
    let finish!: () => void;
    removeShare.mockReturnValue(new Promise<void>((resolve) => { finish = resolve; }));
    const list = listOf();
    const first = render(ProjectSkills, { list, canManage: true });
    await fireEvent.click(await screen.findByRole('button', { name: 'Remove Style guide from this project' }));
    first.unmount();
    // Back on the tab: the read still lists the skill, and Remove shows as busy.
    render(ProjectSkills, { list, canManage: true });
    expect(await screen.findAllByTestId('project-skill')).toHaveLength(2);
    expect(screen.getByRole('button', { name: 'Remove Style guide from this project' })).toHaveTextContent('Removing…');
    finish();
    await waitFor(() => expect(screen.getAllByTestId('project-skill')).toHaveLength(1));
    expect(screen.queryByText('Style guide')).not.toBeInTheDocument();
    expect(list.items).toHaveLength(1);
  });

  it('offers no removal to members and viewers', async () => {
    const { unmount } = render(ProjectSkills, { list: listOf(), canManage: false });
    await screen.findAllByTestId('project-skill');
    expect(screen.queryByRole('button', { name: /Remove/ })).not.toBeInTheDocument();
    unmount();
    session.role = 'viewer';
    render(ProjectSkills, { list: listOf(), canManage: true });
    await screen.findAllByTestId('project-skill');
    expect(screen.queryByRole('button', { name: /Remove/ })).not.toBeInTheDocument();
  });

  it.each([
    [404, 'This share is no longer available to you.'],
    [403, 'You are not allowed to remove this share.'],
    [500, 'The share could not be removed. Try again.'],
  ])('explains a removal refused with %i without claiming who may remove, and keeps the skill', async (status, message) => {
    removeShare.mockRejectedValue(new ApiError('internal detail', { status }));
    render(ProjectSkills, { list: listOf(), canManage: true });
    await fireEvent.click(await screen.findByRole('button', { name: 'Remove Release notes from this project' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(screen.getAllByTestId('project-skill')).toHaveLength(2);
  });

  it('says so when no skill is shared, and when the list cannot be loaded', async () => {
    projectSkills.mockResolvedValueOnce([]);
    const { unmount } = render(ProjectSkills, { list: listOf(), canManage: true });
    expect(await screen.findByText(/No skills are shared with this project yet/)).toBeInTheDocument();
    unmount();
    projectSkills.mockRejectedValueOnce(new ApiError('boom', { status: 500 }));
    render(ProjectSkills, { list: listOf(), canManage: true });
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load the skills shared with this project.');
    await fireEvent.click(within(document.body).getByRole('button', { name: 'Retry' }));
    expect(await screen.findAllByTestId('project-skill')).toHaveLength(2);
  });
});
