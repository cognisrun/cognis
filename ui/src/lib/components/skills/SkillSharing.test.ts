import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { tick } from 'svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SkillSharing from './SkillSharing.svelte';

const { shares, addShare, removeShare, projectList } = vi.hoisted(() => ({ shares: vi.fn(), addShare: vi.fn(), removeShare: vi.fn(), projectList: vi.fn() }));
vi.mock('$lib/stores/auth', () => ({ auth: { subscribe: (run: (value: unknown) => void) => { run({ user: { email: 'owner@example.com', role: 'user' } }); return () => {}; } } }));
vi.mock('$lib/api/client', () => ({
  ApiError: class extends Error {
    status: number; code: string;
    constructor(message: string, options: { status: number; code?: string }) { super(message); this.status = options.status; this.code = options.code ?? 'request_error'; }
  },
  api: { skills: { shares, addShare, removeShare }, projects: { list: projectList } },
}));

import { ApiError } from '$lib/api/client';

const share = (id: string, type: string, label: string, grantedBy = 'owner@example.com') => ({
  share_id: id, skill_id: 'skill_1', audience_type: type, audience_id: type === 'instance' ? null : `${type}_id`, audience_label: label,
  granted_by: grantedBy, granted_at: '2026-12-10T10:00:00Z',
});

describe('skill sharing section', () => {
  beforeEach(() => {
    Element.prototype.animate = vi.fn(() => ({ cancel() {}, finish() {}, onfinish: null, finished: Promise.resolve() })) as unknown as typeof Element.prototype.animate;
    shares.mockReset(); addShare.mockReset(); removeShare.mockReset(); projectList.mockReset();
    projectList.mockResolvedValue([]);
  });

  it('lists who the skill is shared with in plain words', async () => {
    shares.mockResolvedValue([share('shr_1', 'project', 'Marketing'), share('shr_2', 'instance', 'Everyone'), { ...share('shr_3', 'user', 'Alice', 'admin@example.com'), audience_username: 'alice' }]);
    render(SkillSharing, { skillId: 'skill_1', skillName: 'Release notes' });
    const list = await screen.findByRole('list', { name: 'Shared with' });
    const rows = within(list).getAllByRole('listitem');
    expect(rows.map((row) => row.querySelector('p')?.textContent)).toEqual(['Shared with Marketing', 'Everyone in this Cognis', 'Shared with Alice (@alice)']);
    expect(rows[0]).toHaveTextContent('Added by you');
    expect(rows[2]).toHaveTextContent('Added by admin@example.com');
    expect(list).not.toHaveTextContent(/project_id|instance|audience|shr_/);
  });

  it('says so when nobody else can use the skill', async () => {
    shares.mockResolvedValue([]);
    render(SkillSharing, { skillId: 'skill_1', skillName: 'Release notes' });
    expect(await screen.findByText('Only you can use this skill.')).toBeInTheDocument();
  });

  it('removes a share and drops it from the list', async () => {
    shares.mockResolvedValue([share('shr_1', 'project', 'Marketing'), share('shr_2', 'instance', 'Everyone')]);
    removeShare.mockResolvedValue(undefined);
    render(SkillSharing, { skillId: 'skill_1', skillName: 'Release notes' });
    await fireEvent.click(await screen.findByRole('button', { name: 'Remove: Shared with Marketing' }));
    await waitFor(() => expect(screen.queryByText('Shared with Marketing')).not.toBeInTheDocument());
    expect(removeShare).toHaveBeenCalledWith('skill_1', 'shr_1');
    expect(screen.getByText('Everyone in this Cognis')).toBeInTheDocument();
  });

  it('keeps the share and explains a failed removal', async () => {
    shares.mockResolvedValue([share('shr_1', 'project', 'Marketing')]);
    removeShare.mockRejectedValue(new ApiError('Share not found', { status: 404, code: 'not_found' }));
    render(SkillSharing, { skillId: 'skill_1', skillName: 'Release notes' });
    await fireEvent.click(await screen.findByRole('button', { name: 'Remove: Shared with Marketing' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('This share is no longer available to you.');
    expect(screen.getByText('Shared with Marketing')).toBeInTheDocument();
  });

  it('adds the new share to the list from the Share sheet', async () => {
    shares.mockResolvedValue([]);
    addShare.mockResolvedValue(share('shr_9', 'user', 'Alice'));
    render(SkillSharing, { skillId: 'skill_1', skillName: 'Release notes' });
    await screen.findByText('Only you can use this skill.');
    await fireEvent.click(screen.getByRole('button', { name: 'Share' }));
    await fireEvent.input(await screen.findByLabelText('Email or username'), { target: { value: 'alice@example.org' } });
    await fireEvent.click(within(screen.getByRole('dialog', { name: /Share/ })).getByRole('button', { name: 'Share' }));
    expect(await screen.findByText('Shared with Alice')).toBeInTheDocument();
    expect(screen.queryByText('Only you can use this skill.')).not.toBeInTheDocument();
  });

  it('reads the list again when a share is added after the list failed, so earlier shares stay visible', async () => {
    shares.mockRejectedValueOnce(new ApiError('boom', { status: 500 }))
      .mockResolvedValueOnce([share('shr_1', 'project', 'Marketing'), share('shr_9', 'user', 'Alice')]);
    addShare.mockResolvedValue(share('shr_9', 'user', 'Alice'));
    render(SkillSharing, { skillId: 'skill_1', skillName: 'Release notes' });
    await screen.findByRole('alert');
    await fireEvent.click(screen.getByRole('button', { name: /^Share$/ }));
    await fireEvent.input(await screen.findByLabelText('Email or username'), { target: { value: 'alice@example.org' } });
    await fireEvent.click(within(screen.getByRole('dialog', { name: /Share/ })).getByRole('button', { name: /^Share$/ }));
    const list = await screen.findByRole('list', { name: 'Shared with' });
    expect(within(list).getAllByRole('listitem').map((row) => row.querySelector('p')?.textContent)).toEqual(['Shared with Marketing', 'Shared with Alice']);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('does not put a share made for one skill into the list of the skill that replaced it', async () => {
    let finish!: (value: ReturnType<typeof share>) => void;
    const saving = new Promise<ReturnType<typeof share>>((resolve) => { finish = resolve; });
    shares.mockImplementation(async (id: string) => (id === 'skill_1' ? [] : [{ ...share('shr_b', 'project', 'Design'), skill_id: 'skill_2' }]));
    addShare.mockReturnValue(saving);
    const view = render(SkillSharing, { skillId: 'skill_1', skillName: 'Release notes' });
    await screen.findByText('Only you can use this skill.');
    await fireEvent.click(screen.getByRole('button', { name: /^Share$/ }));
    await fireEvent.input(await screen.findByLabelText('Email or username'), { target: { value: 'alice@example.org' } });
    await fireEvent.click(within(screen.getByRole('dialog', { name: /Share/ })).getByRole('button', { name: /^Share$/ }));
    // The detail sheet moves on to another skill while the save is still running.
    await view.rerender({ skillId: 'skill_2', skillName: 'Style guide' });
    expect(await screen.findByText('Shared with Design')).toBeInTheDocument();
    finish(share('shr_9', 'user', 'Alice'));
    // The sheet reacted to the save before this wait ends: its continuation was registered first. Then the DOM settles.
    await saving;
    await tick();
    expect(screen.queryByText('Shared with Alice')).not.toBeInTheDocument();
    expect(screen.getAllByTestId('skill-share')).toHaveLength(1);
  });

  it('explains a list that could not be loaded and retries', async () => {
    shares.mockRejectedValueOnce(new ApiError('boom', { status: 500 })).mockResolvedValueOnce([]);
    render(SkillSharing, { skillId: 'skill_1', skillName: 'Release notes' });
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load who this skill is shared with.');
    await fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('Only you can use this skill.')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
