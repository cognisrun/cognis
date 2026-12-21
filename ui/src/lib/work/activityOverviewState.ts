import type { ActivityOverviewResponse } from '$lib/chat-v2/types';
import { presentActivityLifecycle } from './activityLifecycle';

export function activityOverviewHasContent(overview: ActivityOverviewResponse): boolean {
  const summary = overview.summary;
  return Boolean(
    summary.changed_files
    || summary.commands
    || summary.mutations
    || summary.artifacts
    || summary.deliverables
    || overview.workstreams.length
    || Object.values(overview.recent).some((items) => (items?.length ?? 0) > 0)
    || (overview.recent_work && Object.values(overview.recent_work).some((items) => items.length > 0))
  );
}

export function classifyActivityOverviewPresentation(overview: ActivityOverviewResponse) {
  return {
    lifecycle: presentActivityLifecycle(overview.materialization),
    hasContent: activityOverviewHasContent(overview),
  };
}

