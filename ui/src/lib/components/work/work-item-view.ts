/**
 * What a work item card says (docs/specs/work-items.md). The Cognis UI is English; only a
 * document inside an app package declares its own language.
 */
import type { WorkItem } from '$lib/types/api';
import type { ShownWorkItem } from '$lib/stores/workItems';

export type WorkLanguage = 'cs' | 'en';

const CS = {
  starting: 'Spouští se…', running: 'Běží', waiting: 'Čeká na tebe', paused: 'Pozastaveno', done: 'Hotovo',
  failed: 'Selhalo', cancelled: 'Zrušeno', step: 'Krok',
  open: 'Otevřít', answer: 'Odpovědět', approve: 'Schválit', deny: 'Zamítnout', retry: 'Zkusit znovu', cancel: 'Zrušit',
  send: 'Odeslat', answerPlaceholder: 'Napiš odpověď…', result: 'Výsledek', actionFailed: 'Nepodařilo se',
  doneLink: (count: number) => count === 1 ? 'Dokončeno · zobrazit' : `Dokončeno (${count}) · zobrazit`,
  hide: 'Skrýt', expand: 'Rozbalit', collapse: 'Sbalit', work: 'Práce',
  minutes: (n: number) => n < 1 ? 'teď' : n < 60 ? `${n} min` : `${Math.floor(n / 60)} h ${n % 60} min`,
};
const EN: typeof CS = {
  starting: 'Starting…', running: 'Running', waiting: 'Waiting for you', paused: 'Paused', done: 'Done',
  failed: 'Failed', cancelled: 'Cancelled', step: 'Step',
  open: 'Open', answer: 'Answer', approve: 'Approve', deny: 'Deny', retry: 'Retry', cancel: 'Cancel',
  send: 'Send', answerPlaceholder: 'Write an answer…', result: 'Result', actionFailed: 'Could not do that',
  doneLink: (count: number) => count === 1 ? 'Done · show' : `Done (${count}) · show`,
  hide: 'Hide', expand: 'Expand', collapse: 'Collapse', work: 'Work',
  minutes: (n: number) => n < 1 ? 'now' : n < 60 ? `${n} min` : `${Math.floor(n / 60)} h ${n % 60} min`,
};
export type WorkCopy = typeof CS;
export function workCopy(language: WorkLanguage): WorkCopy {
  return language === 'en' ? EN : CS;
}

export type WorkTone = 'pending' | 'active' | 'attention' | 'success' | 'danger' | 'neutral';

/** The state line: "Běží · 2 min", "Selhalo: důvod". */
export function workStateLabel(item: ShownWorkItem, copy: WorkCopy, now: number): { text: string; tone: WorkTone } {
  if (item.optimistic || item.state === 'queued') return { text: copy.starting, tone: 'pending' };
  switch (item.state) {
    case 'running': {
      const since = Date.parse(item.started_at ?? item.updated_at);
      const minutes = Number.isFinite(since) ? Math.max(0, Math.floor((now - since) / 60_000)) : 0;
      return { text: `${copy.running} · ${copy.minutes(minutes)}`, tone: 'active' };
    }
    case 'waiting_for_you': return { text: copy.waiting, tone: 'attention' };
    case 'paused': return { text: copy.paused, tone: 'neutral' };
    case 'done': return { text: copy.done, tone: 'success' };
    case 'failed': return { text: item.failure?.reason ? `${copy.failed}: ${item.failure.reason}` : copy.failed, tone: 'danger' };
    default: return { text: copy.cancelled, tone: 'neutral' };
  }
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

/** The anchor of work an action ran from a row: `action:<name>:<key>`. */
export function rowAnchorKey(anchor: string | null | undefined): string | null {
  if (!anchor?.startsWith('action:')) return null;
  const rest = anchor.slice('action:'.length);
  const split = rest.indexOf(':');
  return split < 0 ? null : rest.slice(split + 1);
}

export function isWaitingAnswer(item: WorkItem): boolean {
  return item.state === 'waiting_for_you' && item.actions.includes('answer');
}
