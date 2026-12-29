/**
 * Where a work card's "open" goes: a window when the dashboard workspace hosts the
 * page, otherwise the item's route. The dashboard registers itself while mounted.
 */
export interface WorkOpenTarget { kind: 'task' | 'conversation'; id: string }
export type WorkItemOpener = (target: WorkOpenTarget) => boolean;

let opener: WorkItemOpener | null = null;

export function setWorkItemOpener(next: WorkItemOpener): () => void {
  opener = next;
  return () => { if (opener === next) opener = null; };
}

/** The entity behind an item's route: `/tasks/<id>` or `/chat/<id>`. */
export function workOpenTarget(openUrl: string): WorkOpenTarget | null {
  const match = /^\/(tasks|chat)\/([^/?#]+)/.exec(openUrl);
  if (!match) return null;
  return { kind: match[1] === 'tasks' ? 'task' : 'conversation', id: decodeURIComponent(match[2]) };
}

/** Whether the row's default open goes somewhere other than its full page (a dashboard window or modal). */
export function opensInWorkspace(openUrl: string): boolean {
  return !!opener && workOpenTarget(openUrl) !== null;
}

/** Opens in a dashboard window when one is available; false means follow the route. */
export function openWorkInWorkspace(openUrl: string): boolean {
  const target = workOpenTarget(openUrl);
  return !!target && !!opener && opener(target);
}
