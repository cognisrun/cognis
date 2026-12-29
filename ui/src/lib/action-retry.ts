/**
 * A document button's run that did not go through, away from the button: which run a notification
 * tells about, and trying it again with what the person entered. The server keeps the inputs and the
 * files and decides whether the run may be repeated (`retry_of` in `ActionRunRequest`).
 */
import { FAILED_RUN_STATUSES, type ActionRun, type ActionRuns } from '$lib/components/rich/actions';
import { request } from '$lib/feedback/transport';
import { ACTION_LINK } from '$lib/share-links';
import type { InboxItem, PackageConfigurationDetail } from '$lib/types/api';

export interface ActionRunRef { document_id: string; action: string; run_id: string }

const runsPath = (documentId: string) => `/api/v1/deliverables/${encodeURIComponent(documentId)}/action-runs`;

/** Whether a notification tells about a document button that did not go through. */
export function isFailedAction(item: Pick<InboxItem, 'kind' | 'href'>): boolean {
  return item.kind === 'task.failed' && ACTION_LINK.test(item.href);
}

/**
 * The run a failed button's notification tells about. Its link names the run; an entry from before
 * links did means the action's failure that ended nearest to it, in the document or the app's entry document.
 */
export async function actionRunOfNotification(item: Pick<InboxItem, 'href' | 'created_at'>): Promise<ActionRunRef | null> {
  const url = new URL(item.href, 'http://localhost');
  const [, kind, id] = url.pathname.split('/').map(decodeURIComponent);
  const action = url.searchParams.get('action') ?? '';
  const run = url.searchParams.get('run');
  // Not the app's API client: standalone documents ship this module and must not carry the session code.
  const document_id = kind === 'd' ? id
    : (await request<PackageConfigurationDetail>(`/api/v1/package-configurations/${encodeURIComponent(id)}`)).entry?.id;
  if (!document_id) return null;
  if (run) return { document_id, action, run_id: run };
  const query = new URLSearchParams({ limit: '50', action });
  const { items } = await request<ActionRuns>(`${runsPath(document_id)}?${query}`);
  const distance = (run: ActionRun) => Math.abs(Date.parse(run.completed_at ?? run.created_at) - Date.parse(item.created_at));
  // A refusal by the document's own check never made a notification.
  const found = items.filter((candidate) => FAILED_RUN_STATUSES.has(candidate.status) && candidate.error_source !== 'document'
    && Date.parse(candidate.created_at) <= Date.parse(item.created_at))
    .sort((left, right) => distance(left) - distance(right))[0];
  return found ? { document_id, action, run_id: found.run_id } : null;
}

/** The run as it is now, or the newest one that tried it again. */
export async function newestAttempt(documentId: string, runId: string): Promise<ActionRun> {
  let run = await request<ActionRun>(`${runsPath(documentId)}/${encodeURIComponent(runId)}`);
  while (run.retried_by) run = await request<ActionRun>(`${runsPath(documentId)}/${encodeURIComponent(run.retried_by)}`);
  return run;
}

/** Runs a failed run's data again; repeated calls answer with the one run that started. */
export function retryRun(documentId: string, run: ActionRun, confirmed: boolean): Promise<ActionRun> {
  return request<ActionRun>(`/api/v1/deliverables/${encodeURIComponent(documentId)}/actions/${encodeURIComponent(run.action)}/runs`, {
    method: 'POST',
    body: JSON.stringify({ idempotency_key: `retry:${run.run_id}`, retry_of: run.run_id, confirm_repeat: confirmed }),
  });
}
