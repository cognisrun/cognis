import { getContext, setContext } from 'svelte';
import { writable } from 'svelte/store';
import type { ActionFix } from '$lib/agent-fix';
import type { RichParameter } from '$lib/rich-deliverable';
import type { WorkOriginType } from '$lib/types/api';
import type { createActionsRuntime } from './actions-runtime';
import { cropRegion, type Crop } from './image-crop';

export interface RowAction { run: string; input: string }
export interface ChecklistTarget { id: string | number }
type RowCellValue = string | number | boolean;
/** Per-row icon action prefilled from row columns (`TableRowAction`). */
export interface TableRowAction {
  run: string;
  label?: string;
  icon?: 'pencil' | 'trash' | 'play' | 'check' | 'plus' | 'copy' | 'archive' | 'clock';
  /** Action input name -> row column whose value prefills it. */
  inputs?: Record<string, string>;
  when?: { column: string; equals?: RowCellValue; in?: RowCellValue[] };
}
/** Presentation-only eligibility; the action's workflow still decides what may change. */
export function rowActionVisible(action: TableRowAction, row: Record<string, unknown>): boolean {
  if (!action.when) return true;
  const value = row[action.when.column];
  return action.when.in ? action.when.in.some(item => item === value) : value === action.when.equals;
}
/**
 * Prefill values from mapped row columns. Cells are untrusted: only values that fit the
 * input's type are used, the rest fall back to declared defaults, and admission still
 * validates whatever the person submits.
 */
export function rowActionValues(
  definition: ActionDefinition | undefined, action: TableRowAction, row: Record<string, unknown>,
  /** Evaluated enum choices for bound options, keyed by input name. */
  choices: Record<string, unknown[]> = {},
): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  for (const [name, column] of Object.entries(action.inputs ?? {})) {
    const input = definition?.inputs?.[name];
    const cell = row[column];
    if (!input || cell === null || cell === undefined) continue;
    if (input.type === 'image_crop') {
      // The photo column itself; its crop column starts the editor.
      if (typeof cell === 'string' && /^art_[0-9a-f]{32}$/.test(cell)) {
        values[name] = { image: cell, crop: cropRegion(row[`${column}_crop`]) } satisfies ImageCropPrefill;
      }
      continue;
    }
    const value = rowCellValue(input, cell, choices[name]);
    if (value !== undefined) values[name] = value;
  }
  return values;
}
/** The cell as a value of the input's type, or undefined to keep the declared default. */
function rowCellValue(input: ActionInput, cell: unknown, choices: unknown[] | undefined): unknown {
  switch (input.type) {
    case 'number': {
      const number = typeof cell === 'number' ? cell : typeof cell === 'string' && cell.trim() ? Number(cell) : NaN;
      return Number.isFinite(number) ? number : undefined;
    }
    case 'text':
      return ['string', 'number', 'boolean'].includes(typeof cell) ? String(cell) : undefined;
    case 'boolean':
      return typeof cell === 'boolean' ? cell : undefined;
    case 'enum': {
      // Only offered choices prefill; the form could not show anything else.
      const offered = Array.isArray(input.options) ? input.options : choices ?? [];
      const items = input.multiple ? (Array.isArray(cell) ? cell : [cell]) : [cell];
      if (!input.multiple && Array.isArray(cell)) return undefined;
      if (!items.length || !items.every(item => offered.includes(item as never))) return undefined;
      return input.multiple ? items : cell;
    }
    default:
      // Authoring rejects mappings to any other input type.
      return undefined;
  }
}
/** Form presentation shared by every action input (`ActionInputPresentation`). */
export interface ActionInputPresentation { label?: string | null; description?: string | null; advanced?: boolean }
type Bound<T> = T | { bind: string };
export type ActionInput = ActionInputPresentation & (
  | Exclude<RichParameter, { type: 'number' | 'text' }>
  | {
    type: 'number'; min: number; max: number; default?: Bound<number> | null;
    required?: boolean; placeholder?: string | null; display?: 'stars' | null; integer?: boolean;
  }
  | { type: 'text'; max_length: number; default?: Bound<string>; required?: boolean; placeholder?: string | null }
  | { type: 'datetime'; default?: string } | FileActionInput | ImageCropActionInput | IntakeActionInput);
/** Free-form intake: text, links, uploaded files, Library recordings and voice (`IntakeInput`). */
export interface IntakeActionInput {
  type: 'intake'; required?: boolean; placeholder?: string | null;
  accept?: string[]; max_files?: number; max_bytes?: number;
}
/** Submitted intake value; mirrors `intake_value` on the server. */
export interface IntakeValue { text?: string; links?: string[]; files?: string[]; recordings?: string[]; voice_text?: string }
/** What the intake form holds until submit: files upload then, recordings are Library references. */
export interface IntakeDraft {
  text: string; links: string[]; files: File[];
  recordings: { id: string; title: string }[]; voice_text: string;
}
/** A square crop of a row's photo, submitted as `[x1, y1, x2, y2]` in percent (`ImageCropInput`). */
export interface ImageCropActionInput { type: 'image_crop'; required?: boolean }
/** Row prefill of an `image_crop` input: the photo artifact and the row's current crop. */
export interface ImageCropPrefill { image: string; crop: Crop | null }
export const ACTION_IMAGE_PREVIEW = /^image\/(avif|bmp|gif|jpeg|png|webp|x-icon)$/;
export interface FileActionInput { type: 'file'; accept: string[]; max_bytes: number; max_files: number; required?: boolean }
/** Picker filter: the server stores HEIF photos (iPhone) as JPEG, so a JPEG input offers them too. */
export function actionFileAccept(accept: string[]): string {
  const extra = accept.includes('image/jpeg') || accept.includes('image/*')
    ? ['image/heic', 'image/heif', '.heic', '.heif'].filter(item => !accept.includes(item)) : [];
  return [...accept, ...extra].join(',');
}
/** Upload type; browsers without HEIF support report an empty type for it. */
export function actionFileType(file: File): string {
  return file.type || (/\.hei[cf]$/i.test(file.name) ? 'image/heic' : 'application/octet-stream');
}
export function actionInputLabel(name: string, input?: ActionInputPresentation): string {
  if (input?.label) return input.label;
  const label = name.replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/[_-]+/g, ' ').toLowerCase();
  return label.charAt(0).toUpperCase() + label.slice(1);
}
/** Whether an input counts as provided; mirrors `input_filled` on the server. */
export function actionInputFilled(value: unknown): boolean {
  if (typeof value === 'string') return value.trim() !== '';
  if (Array.isArray(value)) return value.length > 0;
  return value !== null && value !== undefined && !(typeof value === 'number' && Number.isNaN(value));
}
/** Client mirror of the server-side `require_any` rule; the server stays authoritative. */
export function unmetRequireAny(definition: ActionDefinition, values: Record<string, unknown>): string | null {
  for (const group of definition.require_any ?? []) {
    if (!group.some(name => actionInputFilled(values[name]))) {
      return `Provide at least one of: ${group.map(name => actionInputLabel(name, definition.inputs?.[name])).join(', ')}.`;
    }
  }
  return null;
}
export interface ActionFileRef { artifact_id: string; filename: string; mime_type: string; size_bytes: number }
export interface ActionDefinition {
  label: string; description?: string; confirm?: boolean;
  inputs?: Record<string, ActionInput>;
  /** At least one input of each group must be provided. */
  require_any?: string[][];
  /** Present when the action asks the publishing agent instead of running a workflow. */
  chat?: string;
  /** false: a custom block's request runs without the viewer's confirmation dialog. */
  confirm_in_view?: boolean;
  /** Opts a one-click workflow into reusing a matching completed run. */
  idempotent?: boolean;
  /** What an item list shows at once while the run is in flight (`ActionOptimistic`). */
  optimistic?: { hide: true } | { set: Record<string, string | number | boolean | null> };
  /** The declared inverse, run with the inputs the workflow returned as `outputs.undo`. */
  undo?: { run: string; inputs_from: 'result'; item_input?: string };
  /** Actions sharing a group are alternatives of one choice: a run of one decides it. */
  group?: string;
}
/** Whether the declared inverse of a completed run can still run (`ActionRunUndo`). */
export interface ActionRunUndo { run: string; available: boolean; reason: 'undone' | 'changed' | 'no_result' | 'other' | null }
export interface ActionRun {
  run_id: string; deliverable_id: string; action: string; triggered_by: string;
  surface: 'owner' | 'grant' | 'project' | 'link'; guest_label: string | null;
  status: string; outcome_summary: string | null; error: string | null;
  /** 'document' when error is the document's own error() text, shown as written. */
  error_source?: 'document' | 'revision' | null;
  task_id: string | null; submission_id: string | null; created_at: string; completed_at: string | null;
  conversation_id: string | null; share_id: string | null;
  inputs: Record<string, unknown>; params: Record<string, unknown>;
  steps: { name: string; type: string; status: string }[]; owner_attention: string | null;
  /** Only on a run request a one-click action answered with an earlier identical run. */
  joined?: 'in_flight' | 'debounced' | 'unchanged' | null;
  /** What the reader acted on, as they named it in the request. */
  item_label?: string | null;
  /** The run this one reverted. */
  undo_of?: string | null;
  /** Only in a history page (`limit`), on a completed run of an action that declares undo. */
  undo?: ActionRunUndo | null;
  /** On an unsuccessful run: whether the reader may try it again with what they entered, and the run that did. */
  can_retry?: boolean;
  retried_by?: string | null;
}
export interface ActionRuns {
  items: ActionRun[]; agent_name?: string | null; can_act: boolean; can_inspect: boolean;
  next_cursor?: string | null;
  /** Owner only: where this document's action runs file their work (docs/specs/work-items.md). */
  work_origin?: { type: WorkOriginType; id: string | null; anchor?: string | null } | null;
}
/** A page of runs; `mine` keeps the caller's own (their action history), `action` only those actions. */
export interface ActionRunsQuery { mine?: boolean; limit?: number; cursor?: string; action?: string[] }
/** Query-string pairs for an action-runs request; `action` repeats. */
export function actionRunsParams(query: ActionRunsQuery | undefined): [string, string][] {
  return Object.entries(query ?? {}).flatMap(([key, value]): [string, string][] =>
    Array.isArray(value) ? value.map((item) => [key, String(item)]) : value ? [[key, String(value)]] : []);
}
/** Run statuses that ended without doing what was asked. */
export const FAILED_RUN_STATUSES: ReadonlySet<string> = new Set(['failed', 'cancelled', 'rejected', 'denied', 'error']);
/** What to ask before a failed run is repeated although part of it may already be done; '' for any other error. */
export function repeatQuestion(error: unknown): string {
  return error instanceof Error && (error as { code?: string }).code === 'repeat_unconfirmed' ? error.message : '';
}
export function actionRunFinished(status: string): boolean {
  return status === 'completed' || FAILED_RUN_STATUSES.has(status);
}
function newestFirst(items: ActionRun[]): ActionRun[] {
  return [...items].sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at));
}
/** The newest recorded run of an action and how many runs it has, from the retained run records. */
export function actionRunHistory(items: ActionRun[], action: string): { latest: ActionRun; count: number } | null {
  const runs = newestFirst(items.filter(run => run.action === action));
  return runs.length ? { latest: runs[0], count: runs.length } : null;
}
/** The day an outcome happened, as a short date ("14. 12." / "14 Dec"). */
export function failedOn(at: string, cs: boolean): string {
  return new Date(at).toLocaleDateString(cs ? 'cs-CZ' : 'en-GB', { day: 'numeric', month: cs ? 'numeric' : 'short' });
}
/**
 * The alternative chosen in an action's `group`: the action of the group's newest run that did
 * not fail. A failed run decides nothing, so the choice stays open.
 */
export function actionChoice(
  definitions: Record<string, ActionDefinition>, items: ActionRun[], action: string,
): { action: string; label: string } | null {
  const group = definitions[action]?.group;
  if (!group) return null;
  const chosen = newestFirst(items).find(run => definitions[run.action]?.group === group && !FAILED_RUN_STATUSES.has(run.status));
  return chosen ? { action: chosen.action, label: definitions[chosen.action].label } : null;
}
function clock(value: string, locale: string, now: Date): string {
  const date = new Date(value);
  const time = date.toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit' });
  return date.toDateString() === now.toDateString() ? time
    : `${date.toLocaleDateString(locale, { day: 'numeric', month: 'numeric' })} ${time}`;
}
/** What a run button says about its recorded run: "Done · 09:05", "Started · 09:04" or "Failed". */
export function actionRunCaption(run: ActionRun, cs: boolean, now = new Date()): { state: 'running' | 'done' | 'failed'; text: string } {
  const locale = cs ? 'cs-CZ' : 'en-GB';
  if (FAILED_RUN_STATUSES.has(run.status)) return { state: 'failed', text: cs ? 'Selhalo' : 'Failed' };
  if (run.status === 'completed') {
    return { state: 'done', text: `${cs ? 'Hotovo' : 'Done'} · ${clock(run.completed_at ?? run.created_at, locale, now)}` };
  }
  return { state: 'running', text: `${cs ? 'Spuštěno' : 'Started'} · ${clock(run.created_at, locale, now)}` };
}
export function chatActionSubtitle(agentName: string | null): string {
  return `Asks ${agentName || 'the agent'} · answer appears in a conversation`;
}
export function conversationHref(conversationId: string): string {
  return `/chat/${encodeURIComponent(conversationId)}`;
}
export interface DocumentActionClient {
  list(id: string, query?: ActionRunsQuery): Promise<ActionRuns>;
  upload(id: string, action: string, input: string, key: string, slot: number, file: File, progress: (value: number) => void): Promise<ActionFileRef>;
  file(id: string, run: string, artifact: string): Promise<{ url: string }>;
  run(id: string, action: string, input: {
    inputs: Record<string, unknown>; params: Record<string, unknown>; idempotency_key: string;
    item_label?: string; undo_of?: string; retry_of?: string; confirm_repeat?: boolean;
  }): Promise<ActionRun>;
  fix?: DocumentFixClient;
}
/** Asking for a fix of a failed run, where it does not go through this instance's own document routes. */
export interface DocumentFixClient {
  load(run: string): Promise<ActionFix>;
  send(run: string, body: string): Promise<ActionFix>;
}
export const DOCUMENT_ACTION_CLIENT = Symbol('document-actions-client');
export const ACTION_OVERLAY_TARGET = Symbol('rich-action-overlay-target');
const key = Symbol('rich-actions');
/**
 * One submitted action whose result is not yet on screen. The runtime owns every transition:
 * submitting -> running -> syncing (run completed, waiting for the next data load) -> saved,
 * or failed. Nothing about it is persisted; a reload shows server state.
 */
export interface PendingAction {
  id: string; action: string;
  /** Inputs fixed by the trigger, such as a row key. */
  fixed: Record<string, unknown>;
  /** Submitted editable values, shown optimistically while the phase is active. */
  inputs: Record<string, unknown>;
  phase: 'submitting' | 'running' | 'syncing' | 'saved' | 'failed';
  runId: string | null;
  /** Data-load counter when the run was seen completed; a later applied load confirms it. */
  mark: number;
  error: string;
  /** Failed only to show its result: the run itself completed, so running it again would repeat it. */
  committed?: boolean;
  verb: 'Saving…' | 'Running…';
  done: 'Saved' | 'Done';
}
export const ACTIVE_PENDING_PHASES: readonly PendingAction['phase'][] = ['submitting', 'running', 'syncing'];
export interface ActionState {
  definitions: Record<string, ActionDefinition>; items: ActionRun[]; pending: PendingAction[];
  canAct: boolean; canInspect: boolean; interactive: boolean; open: boolean;
  selected: string | null; error: string; agentName: string | null;
  /** A failed run whose data the action's form opens with; its button takes it. */
  edit?: { run: ActionRun; reason: string } | null;
  /** Owner only: the work-items origin of this document's action runs. */
  workOrigin: { type: WorkOriginType; id: string } | null;
}
export function createActionsContext(overlayTarget?: () => HTMLElement | null) {
  const state = writable<ActionState>({
    definitions: {}, items: [], pending: [], canAct: false, canInspect: false,
    interactive: false, open: false, selected: null, error: '', agentName: null, workOrigin: null,
  });
  const context = {
    state,
    runtime: null as ReturnType<typeof createActionsRuntime> | null,
  };
  setContext(key, context);
  if (overlayTarget) setContext(ACTION_OVERLAY_TARGET, overlayTarget);
  return context;
}
export function getActionsContext(): ReturnType<typeof createActionsContext> | undefined { return getContext(key); }
