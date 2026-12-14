import { api } from '$lib/api/client';
import { shareFailure } from '$lib/skill-sharing';
import type { ProjectSkill } from '$lib/types/api';

/**
 * The skills shared with the open project: one list and one count for the whole page, whichever tab is showing.
 * Answers that belong to a project that is no longer open, or to a read that a removal has overtaken, never publish.
 */
export class ProjectSkillList {
  items = $state.raw<ProjectSkill[] | null>(null);
  error = $state('');
  removingId = $state<string | null>(null);
  private current = '';
  private epoch = 0;
  /** One per time a project is opened, including a return to an earlier one: a removal belongs to the visit it began in. */
  private visit = 0;

  /** The project this list belongs to. */
  get projectId(): string { return this.current; }

  /** Starts a project, or keeps it: the project detail already carries the list, which saves the first read. */
  open(projectId: string, initial: ProjectSkill[] | undefined): void {
    if (projectId !== this.current) {
      this.current = projectId;
      this.visit += 1;
      this.epoch += 1;
      this.items = initial ?? null;
      this.error = '';
      this.removingId = null;
    } else if (this.items === null && initial) {
      this.items = initial;
    }
  }

  async load(): Promise<void> {
    const projectId = this.current;
    const epoch = this.epoch;
    if (!projectId) return;
    this.error = '';
    try {
      const loaded = await api.projects.skills(projectId);
      if (epoch === this.epoch) this.items = loaded;
    } catch {
      if (epoch === this.epoch) this.error = 'Could not load the skills shared with this project.';
    }
  }

  async remove(skill: ProjectSkill): Promise<void> {
    if (this.removingId) return;
    const visit = this.visit;
    this.removingId = skill.share_id;
    this.error = '';
    try {
      await api.skills.removeShare(skill.skill_id, skill.share_id);
      if (visit !== this.visit) return;
      // A read that started before the removal may still list the skill: it must not publish.
      this.epoch += 1;
      if (this.items === null) void this.load();
      else this.items = this.items.filter((item) => item.share_id !== skill.share_id);
    } catch (caught) {
      if (visit === this.visit) this.error = shareFailure(caught, 'remove');
    } finally {
      if (visit === this.visit) this.removingId = null;
    }
  }
}
