import { get } from 'svelte/store';

import { ApiError, api, request } from '$lib/api/client';
import { federationAvailable } from '$lib/federation';
import { workspaceHealth } from '$lib/system';
import type {
  Project, SharedProject, SharedProjectChat, SharedProjectChatView, SharedProjectDetail, SharedProjectDocument,
  SharedProjectPage, SharedProjectPart, SharedProjectTask, SharedProjectTaskView,
} from '$lib/types/api';
import { wsClient } from '$lib/ws/client';

/**
 * Projects of other Cognis instances that the person takes part in (docs/specs/08-federation.md, section 12).
 * They are in the lists of projects next to those here and open under the same address.
 */

/** Whether a project ID names a project of another instance. */
export function isSharedProjectId(projectId: string): boolean {
  return projectId.startsWith('fit_');
}

/** A project in a list. `elsewhere` is set for one of another instance, which has nothing else than its name here. */
export type ListedProject = Project & { elsewhere?: SharedProject };

/** Give a shared project the shape of one here, so that a list that shows both needs no second case. */
export function listedProject(shared: SharedProject): ListedProject {
  return {
    project_id: shared.project_id, owner_email: '', name: shared.name, description: null, instructions: null,
    default_workflow_id: null, avatar_image_id: null, avatar_url: null, metadata: {}, status: 'active', sources: [],
    workflow_ids: [], active_schedule_count: 0, grants: [], is_shared_with_me: true, shared_by_email: null,
    granted_permission: shared.role, caller_role: shared.role, is_readonly_for_caller: true, created_at: null,
    updated_at: shared.updated_at, elsewhere: shared,
  };
}

/**
 * The projects of other instances for a list of projects. Asks nobody while federation is not active, and
 * a failure leaves them out rather than the projects here.
 */
export async function loadSharedProjects(): Promise<ListedProject[]> {
  if (!get(workspaceHealth).health) await workspaceHealth.refresh();
  if (!get(federationAvailable)) return [];
  const found: SharedProject[] = [];
  try {
    let cursor: string | null = null;
    do {
      const page: SharedProjectPage<SharedProject> = await api.federation.projects(cursor);
      found.push(...page.items);
      cursor = page.next_cursor;
    } while (cursor);
  } catch { /* What was read so far is shown. */ }
  return found.map(listedProject);
}

/** What a project is called where there is room for one line. The instance always stands with a foreign name. */
export function projectLabel(project: ListedProject): string {
  return project.elsewhere ? `${project.name} · ${project.elsewhere.instance}` : project.name;
}

export interface SharedProjectChange {
  parts: SharedProjectPart[];
  chat_id: string | null;
  task_id: string | null;
  /** Set when nobody listens any more: the access may have ended, or the other instance is not reachable. */
  unavailable: boolean;
}

const EVERYTHING: SharedProjectChange = { parts: ['project', 'documents', 'chats', 'tasks'], chat_id: null, task_id: null, unavailable: false };

/** One project of another instance. The browser asks this instance only, which asks the other one. */
export class SharedProjectClient {
  private readonly base: string;
  constructor(readonly projectId: string) {
    this.base = `/api/v1/federation/projects/${encodeURIComponent(projectId)}`;
  }
  private page<T>(part: string, cursor?: string | null, signal?: AbortSignal): Promise<SharedProjectPage<T>> {
    const query = cursor ? `?${new URLSearchParams({ cursor })}` : '';
    return request(`${this.base}/${part}${query}`, { signal });
  }

  detail(): Promise<SharedProjectDetail> { return request(this.base); }
  documents(cursor?: string | null, signal?: AbortSignal): Promise<SharedProjectPage<SharedProjectDocument>> { return this.page('documents', cursor, signal); }
  chats(cursor?: string | null, signal?: AbortSignal): Promise<SharedProjectPage<SharedProjectChat>> { return this.page('chats', cursor, signal); }
  tasks(cursor?: string | null, signal?: AbortSignal): Promise<SharedProjectPage<SharedProjectTask>> { return this.page('tasks', cursor, signal); }
  chat(chatId: string, before?: string | null): Promise<SharedProjectChatView> {
    const query = before ? `?${new URLSearchParams({ before })}` : '';
    return request(`${this.base}/chats/${encodeURIComponent(chatId)}${query}`);
  }
  /** Personal state, which stays here. `seen` is the time of the last message on the screen. */
  markRead(chatId: string, seen: string): Promise<{ ok: boolean }> {
    return request(`${this.base}/chats/${encodeURIComponent(chatId)}/read`, { method: 'POST', body: JSON.stringify({ last_message_at: seen }) });
  }
  task(taskId: string): Promise<SharedProjectTaskView> { return request(`${this.base}/tasks/${encodeURIComponent(taskId)}`); }
  leave(makePrivate: boolean): Promise<{ ok: boolean }> {
    return request(`${this.base}/leave?${new URLSearchParams({ make_private: String(makePrivate) })}`, { method: 'POST' });
  }

  /** Hear what changes while the project is open. The first news comes at once and names every part. */
  watch(changed: (change: SharedProjectChange) => void): () => void {
    const viewId = crypto.randomUUID();
    const unsubscribe = wsClient.subscribe((event) => {
      if (event.type === 'project_changed' && event.view_id === viewId) changed(event);
      // Another window can have kept the project open meanwhile. Then nobody says what changed.
      if (event.type === 'reconnected') changed(EVERYTHING);
    });
    const unwatch = wsClient.watchSharedProject(viewId, this.projectId);
    return () => { unwatch(); unsubscribe(); };
  }
}

export type SharedProjectProblem = { kind: 'ended' | 'missing' | 'unavailable' | 'unusable'; message: string };

/** Why something of a shared project cannot be shown. */
export function sharedProjectProblem(error: unknown): SharedProjectProblem {
  const status = error instanceof ApiError ? error.status : 0;
  const kind = status === 410 || status === 409 ? 'ended' : status === 404 ? 'missing' : status === 502 ? 'unusable' : 'unavailable';
  return { kind, message: error instanceof Error ? error.message : '' };
}
