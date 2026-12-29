/**
 * Intake action input (`IntakeInput` on the server): draft handling, submission and shared content.
 * Loaded only with an intake input, so documents without one (and the standalone viewer) carry none of it.
 */
import { takeShare, type SharedContent } from '$lib/share-inbox';
import type { ActionFileRef, IntakeActionInput, IntakeDraft, IntakeValue } from './actions';

export const INTAKE_TEXT_MAX_LENGTH = 8000;
export const INTAKE_MAX_LINKS = 20;
export const INTAKE_MAX_RECORDINGS = 3;
/** Query parameter naming the action whose intake takes the pending share (set by /share). */
export const SHARE_ACTION_PARAM = 'share';
/** The exact share the person chose an app for. */
export const SHARE_ID_PARAM = 'share_id';

const LINK = /\bhttps?:\/\/[^\s<>"']+/gi;

export function emptyIntakeDraft(): IntakeDraft {
  return { text: '', links: [], files: [], recordings: [], voice_text: '' };
}

/** Distinct http(s) links in pasted or shared text, trailing punctuation trimmed. */
export function intakeLinks(text: string): string[] {
  const found = (text.match(LINK) ?? []).map(link => link.replace(/[.,;:!?)\]]+$/, ''));
  return [...new Set(found)].filter(link => link.length <= 2048);
}

export function intakeFilled(draft: IntakeDraft | undefined): boolean {
  return !!draft && !!(draft.text.trim() || draft.links.length || draft.files.length || draft.recordings.length);
}

/** Upload the draft's files into the action's slots, then build the submitted value. */
export async function submitIntake(
  draft: IntakeDraft | '',
  input: IntakeActionInput,
  label: string,
  uploaded: ActionFileRef[],
  upload: (index: number, file: File) => Promise<ActionFileRef>,
): Promise<IntakeValue> {
  if (!draft || !intakeFilled(draft)) {
    if (input.required !== false) throw new Error(`${label} is empty.`);
    return {};
  }
  for (let index = uploaded.length; index < draft.files.length; index++) uploaded.push(await upload(index, draft.files[index]));
  const value: IntakeValue = {};
  if (draft.text.trim()) value.text = draft.text.trim();
  if (draft.links.length) value.links = draft.links;
  if (uploaded.length) value.files = uploaded.map(file => file.artifact_id);
  if (draft.recordings.length) value.recordings = draft.recordings.map(recording => recording.id);
  if (draft.voice_text.trim()) value.voice_text = draft.voice_text.trim();
  return value;
}

/** A share as a draft: its URL and links become chips, its title and text the message, its files files. */
export function sharedDraft(shared: SharedContent, input: IntakeActionInput): IntakeDraft {
  const links = intakeLinks([shared.url, shared.text].join(' ')).slice(0, INTAKE_MAX_LINKS);
  let text = [shared.title, shared.text].filter(Boolean).join('\n\n');
  for (const link of links) text = text.split(link).join('');
  return {
    ...emptyIntakeDraft(),
    text: text.replace(/[ \t]+\n/g, '\n').trim().slice(0, INTAKE_TEXT_MAX_LENGTH),
    links,
    files: shared.files.filter((file: File) => file.size <= (input.max_bytes ?? Infinity)).slice(0, input.max_files ?? 10),
  };
}

/** The share /share sent to this action, as a draft, taken once; null when this page was not opened for it. */
export async function takeSharedDraft(action: string, input: IntakeActionInput, email: string | undefined): Promise<IntakeDraft | null> {
  const params = new URLSearchParams(location.search);
  const id = params.get(SHARE_ID_PARAM);
  if (params.get(SHARE_ACTION_PARAM) !== action || !id || !email) return null;
  const shared = await takeShare(id, email);
  return shared && sharedDraft(shared, input);
}
