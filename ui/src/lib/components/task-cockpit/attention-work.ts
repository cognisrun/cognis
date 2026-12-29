import type { TaskWorkContext } from '$lib/types/api';

export interface AttentionWorkLine {
  title: string;
  href: string;
  origin: { label: string; href: string | null } | null;
}

const ORIGIN_NOUNS: Record<string, string> = {
  app: 'an app', schedule: 'a schedule', chat: 'a chat', document: 'a document', task: 'another task',
};

function originHref(type: string, id: string): string | null {
  const ref = encodeURIComponent(id);
  if (type === 'app') return `/apps/${ref}`;
  if (type === 'schedule') return `/schedules/${ref}`;
  if (type === 'chat') return `/chat/${ref}`;
  if (type === 'task') return `/tasks/${ref}`;
  if (type === 'document') return `/library/deliverable/${ref}`;
  return null;
}

/** Name the work a request belongs to: the task by title with a link, and where it came from. */
export function attentionWorkLine(work: TaskWorkContext): AttentionWorkLine {
  const origin = work.origin;
  const label = origin?.label?.trim() || (origin ? ORIGIN_NOUNS[origin.type] ?? null : null);
  return {
    title: work.title,
    href: `/tasks/${encodeURIComponent(work.task_id)}`,
    origin: origin && label
      ? { label, href: origin.id ? originHref(origin.type, origin.id) : null }
      : null,
  };
}
