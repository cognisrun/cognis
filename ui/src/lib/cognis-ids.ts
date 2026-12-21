/**
 * Bare Cognis IDs in text (`art_…`, `conv_…`, `mconv_…`), as the backend generators write them.
 *
 * Mirrors `_BARE_REFERENCES` in `cognis/core/link_previews.py`, which owns what each ID names
 * and what the reader may see of it. A token that only looks similar is not an ID.
 */

const ID_SOURCE = [
  '(?:art|att|img|doc|dlv|drf|conv|sess|sched|proj|sr|pcfg)_[0-9a-f]{32}',
  'task_(?:sched_)?[0-9a-f]{32}',
  'att_message_[0-9a-f]{24}',
  'mconv_[0-9a-f]{24}',
  'wf_[0-9a-f]{12}',
].join('|');

const WHOLE_ID = new RegExp(`^(?:${ID_SOURCE})$`);
// A whole token: not part of a word, a path, a file name or a longer ID. Sentence punctuation may follow.
const ID_IN_TEXT = new RegExp(
  `(?<![\\p{L}\\p{N}_/.\\-])(?:${ID_SOURCE})(?![\\p{L}\\p{N}_\\-/]|\\.[\\p{L}\\p{N}_])`,
  'gu',
);

/** Whether `text` is exactly one Cognis ID. */
export function isCognisId(text: string): boolean {
  return WHOLE_ID.test(text);
}

/** The Cognis IDs standing as whole tokens in plain text, with their positions. */
export function findCognisIds(text: string): Array<{ id: string; index: number }> {
  return Array.from(text.matchAll(ID_IN_TEXT), (match) => ({ id: match[0], index: match.index ?? 0 }));
}

/** A cheap check before walking rendered HTML: no `_`-joined hex run, no ID. */
export function mayContainCognisId(text: string): boolean {
  return /[a-z]_[0-9a-f]{12}/.test(text);
}
