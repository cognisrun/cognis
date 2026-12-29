import type { RichPage } from '$lib/rich-deliverable';

/**
 * A link to a document can name one of its actions (`?action=<name>`), for example from a failed
 * action's notification. The first control with that name claims it: the page scrolls to that button
 * and the address drops the parameter, so later controls (row buttons) and a reload leave it alone
 * and following the link again works again. A link that also names the run (`&run=<id>`) has its
 * detail opened by the document (`LinkedActionRun`), so the button only comes into view.
 */
export function claimActionFocus(name: string): 'scroll' | 'detail' | null {
  const url = new URL(window.location.href);
  if (url.searchParams.get('action') !== name) return null;
  const run = url.searchParams.has('run');
  url.searchParams.delete('action');
  url.searchParams.delete('run');
  history.replaceState(history.state, '', url);
  return run ? 'scroll' : 'detail';
}

function runs(value: unknown, name: string, buttonOnly: boolean): boolean {
  if (!value || typeof value !== 'object') return false;
  const node = value as Record<string, unknown>;
  if (node.run === name && (!buttonOnly || node.type === 'action')) return true;
  return Object.values(node).some((child) => runs(child, name, buttonOnly));
}

/** The run an address names, for the document to open its detail. */
export function linkedActionRun(): { action: string; runId: string } | null {
  if (typeof window === 'undefined') return null;
  const params = new URLSearchParams(window.location.search);
  const action = params.get('action'), runId = params.get('run');
  return action && runId ? { action, runId } : null;
}

/** The page an address's action is on: its own button before a row that also runs it. */
export function linkedActionPage(pages: readonly RichPage[]): string | undefined {
  const name = new URLSearchParams(window.location.search).get('action');
  if (!name) return undefined;
  return (pages.find((page) => runs(page.blocks, name, true)) ?? pages.find((page) => runs(page.blocks, name, false)))?.id;
}
