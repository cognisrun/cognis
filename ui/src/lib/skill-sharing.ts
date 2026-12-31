import { ApiError } from '$lib/api/client';
import type { Project, SkillShare, SkillShareAudience } from '$lib/types/api';
import { usernameHandle } from '$lib/user-identity';

/** "Shared with Marketing" for a person or project, "Everyone in this Cognis" for the whole instance. */
export function shareText(share: Pick<SkillShare, 'audience_type' | 'audience_label' | 'audience_username'>): string {
  if (share.audience_type === 'instance') return 'Everyone in this Cognis';
  return `Shared with ${share.audience_label}${share.audience_username ? ` (${usernameHandle(share.audience_username)})` : ''}`;
}

/** Projects the person may share into: the ones they own or manage. */
export function sharableProjects(projects: Project[]): Project[] {
  return projects.filter((project) => project.status === 'active' && (project.caller_role === 'owner' || project.caller_role === 'manager'));
}

export type ShareAction = SkillShareAudience | 'remove' | 'load';

/** What went wrong, in words for people: never the server's wording, an ID or a status code. */
export function shareFailure(error: unknown, action: ShareAction): string {
  const status = error instanceof ApiError ? error.status : 0;
  const code = error instanceof ApiError ? error.code : '';
  if (status === 0) return 'Could not reach Cognis. Check your connection and try again.';
  if (code === 'skill_already_global') return 'This skill is already available to everyone.';
  if (action === 'load') return status === 404 ? 'This skill is no longer available.' : 'Could not load who this skill is shared with.';
  if (action === 'remove') {
    if (status === 404) return 'This share is no longer available to you.';
    return status === 403 ? 'You are not allowed to remove this share.' : 'The share could not be removed. Try again.';
  }
  if (status === 403) {
    if (action === 'project') return 'You can only share with projects you manage or own.';
    if (action === 'instance') return 'Only an admin can share a skill with everyone.';
    return 'Only the person who owns this skill can share it.';
  }
  if (status === 404) return action === 'project' ? 'That project or this skill is no longer available.' : 'This skill is no longer available.';
  if (status === 422) return action === 'user' ? 'Enter the email or username of another active Cognis user.' : 'This skill cannot be shared that way.';
  return 'The skill could not be shared. Try again.';
}
