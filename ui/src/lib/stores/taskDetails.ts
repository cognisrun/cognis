import { writable } from 'svelte/store';

/** The task whose log a surface asked to see in place; the host in the app layout shows it. */
export interface TaskDetailsTarget {
  taskId: string;
  /** What the person pressed (an action label), for the panel's heading before the task loads. */
  title?: string;
  /** The short failure reason the opening surface already shows. */
  reason?: string | null;
  /** Where to draw the panel when the opener sits above the page (a document's full view); else the page. */
  portalTarget?: HTMLElement | null;
}

export const taskDetailsTarget = writable<TaskDetailsTarget | null>(null);

export function openTaskDetails(target: TaskDetailsTarget): void {
  taskDetailsTarget.set(target);
}

export function closeTaskDetails(): void {
  taskDetailsTarget.set(null);
}
