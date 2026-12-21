/**
 * A deterministic Czech and English date/time phrase parser for quick capture.
 *
 * It finds phrases such as "zítra v 9", "v pátek", "za hodinu", "18. 12.",
 * "tomorrow at 9pm" or "next week", resolves them in the document time zone
 * at a given clock, and returns the title without them. It never guesses: text it
 * does not recognise stays in the title. The action validates the result again.
 */
import { atClock, daysUntil, zonedDay } from './clock';

export interface ParsedWhen {
  /** The text with the recognised phrases removed. */
  title: string;
  /** The resolved instant, or null when the text names no time. */
  at: number | null;
  /** Whether the text named a time of day (else the morning time was used). */
  timeGiven: boolean;
  /** Character ranges of the recognised phrases in the original text. */
  spans: Array<[number, number]>;
}

export interface ParseOptions {
  now: number;
  zone: string;
  /** Minutes after midnight used for a day without a time, and for "ráno"/"večer". */
  morning?: number;
  evening?: number;
}

const DAY_MS = 86_400_000;
const B = '(?<![\\p{L}\\d])';
const E = '(?![\\p{L}\\d])';

// Weekday stems (folded, without diacritics) mapped to JS weekdays.
const WEEKDAYS: Array<[RegExp, number]> = [
  [/^(pondeli|monday|mon)$/, 1], [/^(utery|tuesday|tue)$/, 2], [/^(streda|stredu|wednesday|wed)$/, 3],
  [/^(ctvrtek|thursday|thu)$/, 4], [/^(patek|friday|fri)$/, 5], [/^(sobota|sobotu|saturday|sat)$/, 6],
  [/^(nedele|nedeli|sunday|sun)$/, 0],
];
const WEEKDAY = '(pondeli|utery|stredu|streda|ctvrtek|patek|sobotu|sobota|nedeli|nedele|monday|tuesday|wednesday|thursday|friday|saturday|sunday)';

type Part =
  | { kind: 'day'; offset: number }
  | { kind: 'date'; month: number; day: number; year?: number }
  | { kind: 'time'; minutes: number }
  | { kind: 'daypart'; part: 'morning' | 'forenoon' | 'noon' | 'afternoon' | 'evening'; tonight?: boolean }
  | { kind: 'relative'; ms: number };

interface Rule { pattern: RegExp; read: (match: RegExpExecArray, ctx: Ctx) => Part | null }
interface Ctx { weekday: number }

const UNIT_MS: Record<string, number> = { m: 60_000, h: 3_600_000, d: DAY_MS, w: 7 * DAY_MS };
function unit(word: string): string | null {
  if (/^(min|mins|minut|minuty|minutu|minute|minutes)$/.test(word)) return 'm';
  if (/^(h|hod|hodin|hodiny|hodinu|hour|hours)$/.test(word)) return 'h';
  if (/^(den|dny|dni|day|days)$/.test(word)) return 'd';
  if (/^(tyden|tydny|tydnu|week|weeks)$/.test(word)) return 'w';
  return null;
}

function clock(hour: string, minute?: string, meridiem?: string): number | null {
  let h = Number(hour);
  const m = minute ? Number(minute) : 0;
  if (meridiem) {
    if (h < 1 || h > 12) return null;
    h = (h % 12) + (meridiem === 'pm' ? 12 : 0);
  }
  return h <= 23 && m <= 59 ? h * 60 + m : null;
}

const rule = (source: string, read: Rule['read']): Rule => ({ pattern: new RegExp(`${B}${source}${E}`, 'gu'), read });

// Order matters only for overlaps: earlier rules claim their text first.
const RULES: Rule[] = [
  rule('za pul hodiny|in half an hour', () => ({ kind: 'relative', ms: 30 * 60_000 })),
  rule('za hodinu|in an hour|in one hour', () => ({ kind: 'relative', ms: 3_600_000 })),
  rule('(?:za|in) (\\d{1,3}) ?(\\p{L}+)', (m) => {
    const u = unit(m[2]);
    if (!u) return null;
    return u === 'd' || u === 'w' ? { kind: 'day', offset: Number(m[1]) * (u === 'w' ? 7 : 1) } : { kind: 'relative', ms: Number(m[1]) * UNIT_MS[u] };
  }),
  rule('za tyden|in a week', () => ({ kind: 'day', offset: 7 })),
  rule('(?:pristi|next) (?:tyden|week)', (_m, ctx) => ({ kind: 'day', offset: daysUntil(ctx.weekday, 1) })),
  rule('pozitri|day after tomorrow', () => ({ kind: 'day', offset: 2 })),
  rule('dnes vecer|tonight', () => ({ kind: 'daypart', part: 'evening', tonight: true })),
  rule('dnes|today', () => ({ kind: 'day', offset: 0 })),
  rule('zitra|tomorrow', () => ({ kind: 'day', offset: 1 })),
  rule(`(?:(?:v|ve|on|next|pristi) )?${WEEKDAY}`, (m, ctx) => {
    const weekday = WEEKDAYS.find(([pattern]) => pattern.test(m[1]))?.[1];
    return weekday === undefined ? null : { kind: 'day', offset: daysUntil(ctx.weekday, weekday) };
  }),
  // Czech dates: "18. 12.", "18.12.2026".
  rule('(\\d{1,2})\\. ?(\\d{1,2})\\.(?: ?(\\d{4}))?', (m) => ({ kind: 'date', day: Number(m[1]), month: Number(m[2]), year: m[3] ? Number(m[3]) : undefined })),
  // English dates: "12/18", "12/18/2026".
  rule('(\\d{1,2})/(\\d{1,2})(?:/(\\d{4}))?', (m) => ({ kind: 'date', month: Number(m[1]), day: Number(m[2]), year: m[3] ? Number(m[3]) : undefined })),
  rule('(?:v|ve|o|at|by) (\\d{1,2})(?:[:.](\\d{2}))? ?(am|pm)?(?: ?(?:h|hod))?', (m) => {
    const minutes = clock(m[1], m[2], m[3]);
    return minutes === null ? null : { kind: 'time', minutes };
  }),
  rule('(\\d{1,2}):(\\d{2}) ?(am|pm)?', (m) => {
    const minutes = clock(m[1], m[2], m[3]);
    return minutes === null ? null : { kind: 'time', minutes };
  }),
  rule('(\\d{1,2}) ?(am|pm)', (m) => {
    const minutes = clock(m[1], undefined, m[2]);
    return minutes === null ? null : { kind: 'time', minutes };
  }),
  rule('(?:v )?poledne|at noon|noon', () => ({ kind: 'daypart', part: 'noon' })),
  rule('dopoledne', () => ({ kind: 'daypart', part: 'forenoon' })),
  rule('odpoledne|(?:in the )?afternoon', () => ({ kind: 'daypart', part: 'afternoon' })),
  rule('(?:rano|(?:in the )?morning)', () => ({ kind: 'daypart', part: 'morning' })),
  rule('(?:vecer|(?:in the )?evening)', () => ({ kind: 'daypart', part: 'evening' })),
];

/** Lower case without diacritics, one character per original character, so indexes stay valid. */
function fold(text: string): string {
  return Array.from(text.toLowerCase(), (char) => {
    const base = char.normalize('NFD').replace(/\p{M}/gu, '');
    return base.length === char.length ? base : char;
  }).join('');
}

export function parseWhen(text: string, options: ParseOptions): ParsedWhen {
  const { now, zone } = options;
  const morning = options.morning ?? 9 * 60;
  const evening = options.evening ?? 19 * 60;
  const folded = fold(text);
  const today = zonedDay(now, zone);
  const ctx: Ctx = { weekday: today.weekday };
  const taken: boolean[] = new Array(text.length).fill(false);
  const found: Array<{ part: Part; span: [number, number] }> = [];
  const kinds = new Set<string>();
  for (const { pattern, read } of RULES) {
    pattern.lastIndex = 0;
    for (let match = pattern.exec(folded); match; match = pattern.exec(folded)) {
      const span: [number, number] = [match.index, match.index + match[0].length];
      if (taken.slice(...span).some(Boolean)) continue;
      const part = read(match, ctx);
      // One phrase per kind of fact; a second date or time stays in the title.
      const kind = part?.kind === 'daypart' ? 'time' : part?.kind === 'date' ? 'day' : part?.kind;
      if (!part || !kind || kinds.has(kind) || (part.kind === 'relative' && (kinds.has('day') || kinds.has('time')))) continue;
      if ((kind === 'day' || kind === 'time') && kinds.has('relative')) continue;
      kinds.add(kind);
      found.push({ part, span });
      taken.fill(true, ...span);
    }
  }
  const spans = found.map((item) => item.span).sort((a, b) => a[0] - b[0]);
  let title = '';
  let last = 0;
  for (const [start, end] of spans) { title += `${text.slice(last, start)} `; last = end; }
  title = (title + text.slice(last)).replace(/\s+/g, ' ').replace(/\s+([,.;:!?])/g, '$1').replace(/[\s,;:–-]+$/u, '').trim();
  if (!found.length) return { title: text.trim(), at: null, timeGiven: false, spans: [] };

  const parts = found.map((item) => item.part);
  const relative = parts.find((part) => part.kind === 'relative');
  if (relative) return { title, at: now + relative.ms, timeGiven: true, spans };

  let minutes: number | null = null;
  let tonight = false;
  for (const part of parts) {
    if (part.kind === 'time') minutes = part.minutes;
    if (part.kind === 'daypart') {
      tonight = !!part.tonight;
      minutes = { morning, forenoon: 10 * 60, noon: 12 * 60, afternoon: 15 * 60, evening }[part.part];
    }
  }
  const timeGiven = minutes !== null;
  const dayPart = parts.find((part) => part.kind === 'day' || part.kind === 'date');
  let day: number;
  if (dayPart?.kind === 'day') {
    day = today.day + dayPart.offset * DAY_MS;
  } else if (dayPart?.kind === 'date') {
    const current = new Date(today.day).getUTCFullYear();
    const candidate = (year: number) => Date.UTC(year, dayPart.month - 1, dayPart.day);
    const valid = (value: number) => {
      const date = new Date(value);
      return date.getUTCMonth() === dayPart.month - 1 && date.getUTCDate() === dayPart.day;
    };
    day = candidate(dayPart.year ?? current);
    if (!valid(day)) return { title: text.trim(), at: null, timeGiven: false, spans: [] };
    if (dayPart.year === undefined && day < today.day) day = candidate(current + 1);
  } else {
    day = today.day;
    // A bare time that has already passed today means tomorrow.
    if (!tonight && minutes !== null && atClock(day, minutes, zone) <= now) day += DAY_MS;
  }
  return { title, at: atClock(day, minutes ?? morning, zone), timeGiven, spans };
}
