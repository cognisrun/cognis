import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ProjectSkillList } from './project-skills.svelte';

const { projectSkills, removeShare } = vi.hoisted(() => ({ projectSkills: vi.fn(), removeShare: vi.fn() }));
vi.mock('$lib/api/client', () => ({
  ApiError: class extends Error {},
  api: { projects: { skills: projectSkills }, skills: { removeShare } },
}));

const skill = (id: string) => ({
  skill_id: id, name: `Skill ${id}`, description: null, owner_email: 'owner@example.com', share_id: `shr_${id}`, granted_by: 'owner@example.com', granted_at: '2026-12-10T10:00:00Z',
});
const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
};

describe('the project skill list', () => {
  beforeEach(() => { projectSkills.mockReset(); removeShare.mockReset(); });

  it('starts from the list the project detail carries and keeps it when the same project is opened again', () => {
    const list = new ProjectSkillList();
    list.open('proj_a', [skill('1'), skill('2')]);
    expect(list.items?.map((item) => item.skill_id)).toEqual(['1', '2']);
    list.open('proj_a', [skill('1')]);
    expect(list.items).toHaveLength(2);
    list.open('proj_b', undefined);
    expect(list.projectId).toBe('proj_b');
    expect(list.items).toBeNull();
  });

  it('removes a skill from the list the count is read from', async () => {
    removeShare.mockResolvedValue(undefined);
    const list = new ProjectSkillList();
    list.open('proj_a', [skill('1'), skill('2')]);
    await list.remove(skill('2'));
    expect(removeShare).toHaveBeenCalledWith('2', 'shr_2');
    expect(list.items?.map((item) => item.skill_id)).toEqual(['1']);
    expect(list.removingId).toBeNull();
  });

  it('does not let a read that started before a removal bring the skill back', async () => {
    const read = deferred<ReturnType<typeof skill>[]>();
    projectSkills.mockReturnValue(read.promise);
    removeShare.mockResolvedValue(undefined);
    const list = new ProjectSkillList();
    list.open('proj_a', [skill('1'), skill('2')]);
    const loading = list.load();
    await list.remove(skill('2'));
    read.resolve([skill('1'), skill('2')]);
    await loading;
    expect(list.items?.map((item) => item.skill_id)).toEqual(['1']);
  });

  it('reads the list when a removal finishes while there was none to remove from', async () => {
    removeShare.mockResolvedValue(undefined);
    projectSkills.mockResolvedValue([skill('1')]);
    const list = new ProjectSkillList();
    list.open('proj_a', undefined);
    await list.remove(skill('2'));
    await vi.waitFor(() => expect(list.items?.map((item) => item.skill_id)).toEqual(['1']));
  });

  it('ignores every answer that belongs to a project that is no longer open', async () => {
    const read = deferred<ReturnType<typeof skill>[]>();
    const removal = deferred<void>();
    projectSkills.mockReturnValue(read.promise);
    removeShare.mockReturnValue(removal.promise);
    const list = new ProjectSkillList();
    list.open('proj_a', [skill('1'), skill('2')]);
    const loading = list.load();
    const removing = list.remove(skill('2'));
    list.open('proj_b', [skill('9')]);
    read.resolve([skill('1')]);
    removal.resolve();
    await Promise.all([loading, removing]);
    expect(list.projectId).toBe('proj_b');
    expect(list.items?.map((item) => item.skill_id)).toEqual(['9']);
    expect(list.removingId).toBeNull();
    expect(list.error).toBe('');
  });

  it('keeps the pending state and a clean error when an earlier visit’s failed removal settles during a new one', async () => {
    const first = deferred<void>();
    const second = deferred<void>();
    removeShare.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const list = new ProjectSkillList();
    list.open('proj_a', [skill('1'), skill('2'), skill('3')]);
    const removingFirst = list.remove(skill('2'));
    // Away to another project and back, then a second removal starts.
    list.open('proj_b', [skill('9')]);
    list.open('proj_a', [skill('1'), skill('2'), skill('3')]);
    const removingSecond = list.remove(skill('3'));
    expect(list.removingId).toBe('shr_3');
    first.reject(new Error('late failure'));
    await removingFirst;
    // The first removal belongs to the earlier visit: it neither frees the button nor shows its error here.
    expect(list.removingId).toBe('shr_3');
    expect(list.error).toBe('');
    expect(list.items?.map((item) => item.skill_id)).toEqual(['1', '2', '3']);
    second.resolve();
    await removingSecond;
    expect(list.removingId).toBeNull();
    expect(list.items?.map((item) => item.skill_id)).toEqual(['1', '2']);
  });

  it('lets the open project’s read publish when a removal of the previous project finishes meanwhile', async () => {
    const removal = deferred<void>();
    const read = deferred<ReturnType<typeof skill>[]>();
    removeShare.mockReturnValue(removal.promise);
    projectSkills.mockReturnValue(read.promise);
    const list = new ProjectSkillList();
    list.open('proj_a', [skill('1'), skill('2')]);
    const removing = list.remove(skill('2'));
    list.open('proj_b', [skill('9')]);
    const loading = list.load();
    removal.resolve();
    await removing;
    read.resolve([skill('9'), skill('10')]);
    await loading;
    expect(list.items?.map((item) => item.skill_id)).toEqual(['9', '10']);
  });
});
