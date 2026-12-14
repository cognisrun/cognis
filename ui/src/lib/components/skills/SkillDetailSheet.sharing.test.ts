import { render, screen } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SkillDetailSheet from './SkillDetailSheet.svelte';
import type { Skill } from '$lib/types/api';

const { versions, shares, session } = vi.hoisted(() => ({ versions: vi.fn(), shares: vi.fn(), session: { email: 'owner@example.com', role: 'user' } }));
vi.mock('$lib/stores/auth', () => ({ auth: { subscribe: (run: (value: unknown) => void) => { run({ user: { email: session.email, role: session.role } }); return () => {}; } } }));
vi.mock('$lib/api/client', () => ({ ApiError: class extends Error {}, api: { skills: { versions, shares }, projects: { list: vi.fn().mockResolvedValue([]) } } }));

const skill = (ownerEmail: string | null): Skill => ({
  skill_id: 'skill_1', name: 'Release notes', description: null, instructions: 'Write release notes.', tools: null, linked_tool_ids: null,
  prompt_templates: null, steps: null, tags: null, attach_to_all_agents: false, is_system: false, source: 'db', current_version_id: null,
  current_version: null, owner_email: ownerEmail, created_at: null, updated_at: null,
});

describe('skill detail sheet sharing', () => {
  beforeEach(() => {
    session.email = 'owner@example.com'; session.role = 'user';
    versions.mockReset(); shares.mockReset();
    versions.mockResolvedValue([]);
    shares.mockResolvedValue([]);
  });

  it('shows Sharing to the person who owns the skill', async () => {
    render(SkillDetailSheet, { open: true, skill: skill('owner@example.com'), onClose: () => {} });
    expect(await screen.findByRole('region', { name: 'Sharing' })).toBeInTheDocument();
    expect(shares).toHaveBeenCalledWith('skill_1');
  });

  it.each([
    ['a skill someone else owns', 'alice@example.org', 'user'],
    ['a skill that ships with Cognis', null, 'user'],
    ['a viewer account', 'owner@example.com', 'viewer'],
  ])('shows no Sharing for %s', async (_label, ownerEmail, role) => {
    session.role = role;
    render(SkillDetailSheet, { open: true, skill: skill(ownerEmail), onClose: () => {} });
    await screen.findByText('Instructions');
    expect(screen.queryByRole('region', { name: 'Sharing' })).not.toBeInTheDocument();
    expect(shares).not.toHaveBeenCalled();
  });
});
