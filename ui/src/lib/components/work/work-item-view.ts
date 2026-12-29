/**
 * What a work item card says (docs/specs/work-items.md). The Cognis UI is English; only a
 * document inside an app package declares its own language.
 */
import type { WorkItem, WorkItemStageState } from '$lib/types/api';
import type { ShownWorkItem } from '$lib/stores/workItems';

export type WorkLanguage = 'cs' | 'en';

const CS = {
  progress: 'Probíhá', waiting: 'Čeká na tebe', paused: 'Pozastaveno', finished: 'Dokončeno', unread: 'nové',
  failed: 'Selhalo', stopped: 'Zastaveno', step: 'Krok', costEstimate: 'Odhad ceny podle ceníku',
  open: 'Otevřít', answer: 'Odpovědět', approve: 'Schválit', deny: 'Zamítnout', retry: 'Zkusit znovu', cancel: 'Zastavit',
  openConversation: 'Otevřít konverzaci', openTask: 'Otevřít úkol',
  gone: 'Konverzace už není k dispozici.', cut: 'Text je zkrácený.',
  send: 'Odeslat', answerPlaceholder: 'Napiš odpověď…', result: 'Výsledek', actionFailed: 'Nepodařilo se',
  finishedLink: (count: number) => count === 1 ? 'Dokončeno · zobrazit' : `Dokončeno (${count}) · zobrazit`,
  hide: 'Skrýt', expand: 'Rozbalit', collapse: 'Sbalit', work: 'Práce',
  draft: 'Koncept', editDraft: 'Upravit koncept', post: 'Odeslat', discard: 'Zahodit',
  resetDraft: 'Vrátit původní', draftEdited: 'Upraveno',
  showAll: 'Zobrazit vše', document: 'Dokument', file: 'Soubor',
  followUp: 'Navázat', followUpPlaceholder: 'Zeptat se dál…',
  earlier: (n: number) => `${n} dřívějších`, you: 'Ty', continueInChat: 'Pokračovat v chatu',
  kindTask: 'Úkol', kindScheduled: 'Naplánováno', kindConversation: 'Konverzace agenta',
  minutes: (n: number) => n < 60 ? `${n} min` : `${Math.floor(n / 60)} h ${n % 60} min`,
  stages: 'Fáze',
  stageState: {
    pending: 'Nezačala', running: 'Probíhá', waiting: 'Čeká', done: 'Dokončeno', failed: 'Selhala',
    skipped: 'Přeskočeno', cancelled: 'Zastaveno',
  } as Record<WorkItemStageState, string>,
};
const EN: typeof CS = {
  progress: 'In progress', waiting: 'Waiting for you', paused: 'Paused', finished: 'Finished', unread: 'new',
  failed: 'Failed', stopped: 'Stopped', step: 'Step', costEstimate: 'Estimated cost from the price list',
  open: 'Open', answer: 'Answer', approve: 'Approve', deny: 'Deny', retry: 'Retry', cancel: 'Stop',
  openConversation: 'Open conversation', openTask: 'Open task',
  gone: 'The conversation is no longer available.', cut: 'The text is shortened.',
  send: 'Send', answerPlaceholder: 'Write an answer…', result: 'Result', actionFailed: 'Could not do that',
  finishedLink: (count: number) => count === 1 ? 'Finished · show' : `Finished (${count}) · show`,
  hide: 'Hide', expand: 'Expand', collapse: 'Collapse', work: 'Work',
  draft: 'Draft', editDraft: 'Edit draft', post: 'Post', discard: 'Discard',
  resetDraft: 'Restore original', draftEdited: 'Edited',
  showAll: 'Show all', document: 'Document', file: 'File',
  followUp: 'Follow up', followUpPlaceholder: 'Ask a follow-up…',
  earlier: (n: number) => `${n} earlier`, you: 'You', continueInChat: 'Continue in chat',
  kindTask: 'Task', kindScheduled: 'Scheduled', kindConversation: 'Agent conversation',
  minutes: (n: number) => n < 60 ? `${n} min` : `${Math.floor(n / 60)} h ${n % 60} min`,
  stages: 'Stages',
  stageState: {
    pending: 'Not started', running: 'In progress', waiting: 'Waiting', done: 'Finished', failed: 'Failed',
    skipped: 'Skipped', cancelled: 'Stopped',
  },
};
export type WorkCopy = typeof CS;
/** `≈ $0.42`: an estimate, never a bill; null (some usage unpriced) shows nothing, never $0. */
export function workCostLabel(cost: number | null | undefined, language: WorkLanguage): string | null {
  if (typeof cost !== 'number') return null;
  const amount = new Intl.NumberFormat(language === 'en' ? 'en-US' : 'cs-CZ', {
    style: 'currency', currency: 'USD', minimumFractionDigits: 2, maximumFractionDigits: cost > 0 && cost < 0.01 ? 4 : 2,
  }).format(cost);
  return `≈ ${amount}`;
}

export function workCopy(language: WorkLanguage): WorkCopy {
  return language === 'en' ? EN : CS;
}

export type WorkTone = 'active' | 'attention' | 'success' | 'danger' | 'neutral';

/** The state of agent work, never of the item it is about: a finished run does not close the item. */
export interface WorkStatus {
  id: 'progress' | 'waiting' | 'paused' | 'unread' | 'finished' | 'failed' | 'stopped';
  /** The state in words, for a task with how long it runs. */
  text: string;
  /** Why it failed; '' otherwise. */
  reason: string;
  tone: WorkTone;
}

/** The one reading of a work item's state: every list and card says it with these words. */
export function workStatus(item: ShownWorkItem, copy: WorkCopy, now: number, unread = false): WorkStatus {
  const status = (id: WorkStatus['id'], text: string, tone: WorkTone, reason = ''): WorkStatus => ({ id, text, tone, reason });
  // Nobody has to act: it starts, its agent handles a failure, or it waits for its controller or a watch.
  if (item.optimistic || item.state === 'queued' || (item.state === 'failed' && item.agent_on_it)
    || (item.state === 'paused' && (item.kind === 'conversation' || item.waiting?.kind === 'watch'))) return status('progress', copy.progress, 'active');
  switch (item.state) {
    case 'running': {
      // A conversation runs again with every message, so its own start says nothing about this turn.
      const minutes = item.kind === 'task' ? Math.floor((now - Date.parse(item.started_at ?? '')) / 60_000) : 0;
      return status('progress', minutes >= 1 ? `${copy.progress} · ${copy.minutes(minutes)}` : copy.progress, 'active');
    }
    case 'waiting_for_you': return status('waiting', copy.waiting, 'attention');
    case 'paused': return status('paused', copy.paused, 'neutral');
    case 'done': return unread ? status('unread', `${copy.finished} · ${copy.unread}`, 'success') : status('finished', copy.finished, 'neutral');
    case 'failed': return status('failed', copy.failed, 'danger', item.failure?.reason ?? '');
    default: return status('stopped', copy.stopped, 'neutral');
  }
}

/** What kind of work it is: a task, a task a schedule started, or a managed agent conversation. */
export function workKindLabel(item: WorkItem, copy: WorkCopy): string {
  if (item.kind === 'conversation') return copy.kindConversation;
  return item.origin?.type === 'schedule' ? copy.kindScheduled : copy.kindTask;
}

export const DONE_VISIBLE_MS = 24 * 60 * 60_000;

/** Finished work stays under its origin for a day, then collapses behind a link. */
export function splitFinished(items: ShownWorkItem[], now: number): { shown: ShownWorkItem[]; folded: ShownWorkItem[] } {
  const shown: ShownWorkItem[] = [];
  const folded: ShownWorkItem[] = [];
  for (const item of items) {
    const finished = item.state === 'done' || item.state === 'cancelled';
    const at = Date.parse(item.last_result?.at ?? item.updated_at);
    (finished && Number.isFinite(at) && now - at > DONE_VISIBLE_MS ? folded : shown).push(item);
  }
  return { shown, folded };
}

/**
 * The row key in the anchor of work started from a row: an action it ran (`action:<name>:<key>`)
 * or work started on it (`work:<verb>:<key>`). The key may itself contain colons.
 */
export function rowAnchorKey(anchor: string | null | undefined): string | null {
  const prefix = anchor?.startsWith('action:') ? 'action:' : anchor?.startsWith('work:') ? 'work:' : null;
  if (!anchor || !prefix) return null;
  const rest = anchor.slice(prefix.length);
  const split = rest.indexOf(':');
  return split < 0 ? null : rest.slice(split + 1);
}

/** The `status.ts` vocabulary entry for a stage state (icon and tone). */
const STAGE_STATUS: Record<WorkItemStageState, string> = {
  pending: 'queued', running: 'running', waiting: 'waiting', done: 'completed', failed: 'failed',
  skipped: 'skipped', cancelled: 'cancelled',
};
export function stageStatus(state: WorkItemStageState): string {
  return STAGE_STATUS[state];
}

/** The person's own words in the brief the server wrote for work on a row (`compose_brief`); null without any. */
export function workRequestText(brief: string): string | null {
  if (!/^.+\nItem: /.test(brief.trim())) return null;
  return /^Request from [^\n:]+: ([\s\S]+)$/m.exec(brief)?.[1].trim() || null;
}

/** The verb of work started on a row (`work:<verb>:<key>`). */
export function workAnchorVerb(anchor: string | null | undefined): string | null {
  if (!anchor?.startsWith('work:')) return null;
  const rest = anchor.slice('work:'.length);
  const split = rest.indexOf(':');
  return split < 0 ? null : rest.slice(0, split);
}

const ACTIVE_STATES = new Set(['queued', 'running', 'waiting_for_you', 'paused']);

/** Work still going: a second start or message on it would run in parallel. */
export function workIsBusy(item: ShownWorkItem): boolean {
  return !!item.optimistic || item.state === 'queued' || item.state === 'running' || item.state === 'paused';
}

export interface VerbState { phase: 'busy' | 'followup'; item: ShownWorkItem }

/**
 * What each verb of a row can do now, from the row's work (`work:<verb>:<key>` anchors of this
 * origin): `busy` while its newest run is going (the button is disabled until the run is terminal),
 * `followup` while that run waits for the person or is done and takes messages. A failed or
 * cancelled run, or one that takes no message, leaves the verb as it was.
 */
export function verbStatesByRow(
  items: ShownWorkItem[], origin: { type: string; id: string },
): Record<string, Record<string, VerbState>> {
  const newest = new Map<string, ShownWorkItem>();
  for (const item of items) {
    if (item.origin?.type !== origin.type || item.origin.id !== origin.id) continue;
    const verb = workAnchorVerb(item.origin.anchor);
    const key = rowAnchorKey(item.origin.anchor);
    if (!verb || key === null) continue;
    const slot = `${key}\u0000${verb}`;
    const best = newest.get(slot);
    if (!best || item.updated_at > best.updated_at || (workIsBusy(item) && !workIsBusy(best))) newest.set(slot, item);
  }
  const rows: Record<string, Record<string, VerbState>> = {};
  for (const [slot, item] of newest) {
    const [key, verb] = slot.split('\u0000');
    // A wait that takes no message (an approval, a gate) has its own controls on the card.
    const phase = workIsBusy(item) ? 'busy'
      : (item.state === 'waiting_for_you' || item.state === 'done') && item.actions.includes('send') ? 'followup' : null;
    if (phase) (rows[key] ??= {})[verb] = { phase, item };
  }
  return rows;
}

/**
 * The work a row shows: work started from the row itself (its anchor) first, otherwise work about
 * the row's external item started anywhere else (a chat). Of several, the newest active one; with
 * nothing active, the newest finished one, so a failure keeps its Retry.
 */
export function rowWork(
  items: ShownWorkItem[], origin: { type: string; id: string }, key: string, externalKey: string | null,
): ShownWorkItem[] {
  // Row keys are local to a list: only this list's own work matches by its anchor.
  const anchored = items.filter((item) => item.origin?.type === origin.type && item.origin.id === origin.id
    && rowAnchorKey(item.origin.anchor) === key);
  const candidates = anchored.length || !externalKey
    ? anchored
    : items.filter((item) => item.external?.key === externalKey);
  if (!candidates.length) return [];
  const newest = (list: ShownWorkItem[]) => list.reduce((best, item) => (item.updated_at > best.updated_at ? item : best));
  const active = candidates.filter((item) => item.optimistic || ACTIVE_STATES.has(item.state));
  return [newest(active.length ? active : candidates)];
}

export function isWaitingAnswer(item: WorkItem): boolean {
  return item.state === 'waiting_for_you' && item.actions.includes('answer');
}
