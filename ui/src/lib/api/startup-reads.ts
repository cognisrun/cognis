import { apiUrl } from '$lib/config';
import { documentCoordination } from '$lib/document-coordination';
import { fetchWithTimeout, installGetAnswerer } from './fetch';
import { metadataReadFlights } from './read-flights';

/**
 * A cold start sends one request for the reads the previous start sent in its first seconds:
 * the dashboard's lists and what every restored window needed for its first paint. The server
 * runs each through its own route with this account's credentials (cognis/api/startup_reads.py,
 * which keeps the same prefix list), so an item answers exactly as its own GET would.
 *
 * An answer serves the same path until anything could have changed it: a write from this app, a
 * realtime hint, a reconnect, another account or login, or SERVE_MS. Reads after that, and items
 * that did not answer 200, are sent as usual.
 */
export const STARTUP_READ_PREFIXES = [
  'agents',
  'artifacts/upload/limits',
  'chat/v2/conversations',
  'conversations',
  'dashboard',
  'deliverables',
  'feedback/conversations',
  'inbox',
  'library/items',
  'notifications',
  'package-configurations',
  'projects',
  'provider-monitor',
  'schedules',
  'sessions',
  'tasks',
  'user-preferences',
  'work-items',
];

const BATCHABLE = new RegExp(
  `^/api/v1/(?:${STARTUP_READ_PREFIXES.map((prefix) => prefix.replace(/[.*+?^${}()|[\]\\/-]/g, '\\$&')).join('|')})(?:/[^?#]*)?(?:\\?[^#]*)?$`,
);
const BATCH_PATH = '/api/v1/dashboard/startup-reads';
const MAX_PATHS = 64;
const MAX_PATH_LENGTH = 1024;
/** How long a start records the reads the next start batches. */
const RECORD_MS = 8_000;
/** How long batched answers serve their paths at most. */
const SERVE_MS = 10_000;
const STORAGE_PREFIX = 'cognis.startup-reads.v1:';

export interface StartupReadItem {
  path: string;
  status: number;
  body?: unknown;
  /** The route's validators and own `x-` headers. */
  headers?: Record<string, string>;
}

/** Sends the batch and reports each item as it arrives; settles when the batch has ended. */
type Load = (paths: string[], onItem: (item: StartupReadItem) => void, signal: AbortSignal) => Promise<void>;

/** The app's loader: one POST whose NDJSON lines arrive as their reads end. */
export async function loadStartupReads(
  paths: string[], onItem: (item: StartupReadItem) => void, signal: AbortSignal,
): Promise<void> {
  const lease = documentCoordination().capture();
  await lease.validate();
  const response = await fetchWithTimeout(apiUrl(BATCH_PATH), {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ paths }),
    signal: AbortSignal.any([signal, lease.signal]),
  }, { timeoutMs: 0 });
  if (!response.ok || !response.body) {
    await response.body?.cancel();
    return;
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffered = '';
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buffered += value;
    const lines = buffered.split('\n');
    buffered = lines.pop() ?? '';
    for (const line of lines) if (line) onItem(JSON.parse(line) as StartupReadItem);
  }
}

function storageKey(owner: string): string {
  return STORAGE_PREFIX + encodeURIComponent(owner);
}

function learnedPaths(owner: string): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(storageKey(owner)) ?? '[]');
    return Array.isArray(value)
      ? value.filter((path): path is string => typeof path === 'string' && BATCHABLE.test(path)).slice(0, MAX_PATHS)
      : [];
  } catch {
    return [];
  }
}

function sealSignal(): { promise: Promise<null>; resolve: (value: null) => void } {
  let resolve!: (value: null) => void;
  const promise = new Promise<null>((done) => { resolve = done; });
  return { promise, resolve };
}

function untilAborted<T>(promise: Promise<T>, signal: AbortSignal | null | undefined): Promise<T> {
  if (!signal) return promise;
  return new Promise<T>((resolve, reject) => {
    const abort = () => reject(signal.reason);
    if (signal.aborted) return abort();
    signal.addEventListener('abort', abort, { once: true });
    promise.then(resolve, reject).finally(() => signal.removeEventListener('abort', abort));
  });
}

export class StartupReads {
  private owner: string | null = null;
  private epoch: string | null = null;
  private answers = new Map<string, Promise<StartupReadItem | null>>();
  private recorded: Set<string> | null = null;
  private timers: ReturnType<typeof setTimeout>[] = [];
  private batch: AbortController | null = null;
  /** Resolves when the current answers stop being current; replaced on every seal. */
  private sealed = sealSignal();

  constructor(
    private readonly current: () => { owner: string | null; epoch: string } | null,
    private readonly base: () => string,
  ) {}

  /** Start of this account's device session: batch what the last start read, record this one. */
  start(owner: string | null, epoch: string, load: Load): void {
    this.stop();
    if (!owner) return;
    this.owner = owner;
    this.epoch = epoch;
    const recorded = new Set<string>();
    this.recorded = recorded;
    this.timers.push(setTimeout(() => {
      if (this.recorded !== recorded) return;
      this.recorded = null;
      try {
        localStorage.setItem(storageKey(owner), JSON.stringify([...recorded]));
      } catch { /* Only a hint for the next start. */ }
    }, RECORD_MS));
    const paths = learnedPaths(owner);
    if (!paths.length) return;
    const pending = new Map<string, (item: StartupReadItem | null) => void>();
    for (const path of paths) {
      this.answers.set(path, new Promise((resolve) => pending.set(path, resolve)));
    }
    const settle = (path: string, item: StartupReadItem | null) => {
      pending.get(path)?.(item);
      pending.delete(path);
    };
    // Items that never arrived (a failed batch, a cut or stalled stream, a sign-out) are read on their own.
    const finish = () => { for (const path of [...pending.keys()]) settle(path, null); };
    const batch = new AbortController();
    this.batch = batch;
    batch.signal.addEventListener('abort', finish);
    void load(paths, (item) => settle(item.path, item), batch.signal).then(finish, finish);
    this.timers.push(setTimeout(() => { this.seal(); batch.abort(); }, SERVE_MS));
  }

  /** Answers are no longer current: every read, also one already waiting for its answer, is sent itself. */
  seal(): void {
    this.answers.clear();
    this.sealed.resolve(null);
    this.sealed = sealSignal();
  }

  /** The account or login ended. */
  stop(): void {
    this.seal();
    this.batch?.abort();
    this.batch = null;
    for (const timer of this.timers) clearTimeout(timer);
    this.timers = [];
    this.recorded = null;
    this.owner = this.epoch = null;
  }

  /** A batched answer for this GET, or null to send it. Any write ends the answers first. */
  answer(url: string, method: string, signal: AbortSignal | null | undefined): Promise<Response | null> | null {
    const base = this.base();
    if (base && !url.startsWith(base)) return null;
    const path = url.slice(base.length);
    if (method !== 'GET' && method !== 'HEAD') {
      if (path !== BATCH_PATH) this.seal();
      return null;
    }
    if (method !== 'GET') return null;
    if (!path.startsWith('/api/v1/') || !BATCHABLE.test(path) || path.length > MAX_PATH_LENGTH) return null;
    const current = this.current();
    if (!current || current.owner !== this.owner || current.epoch !== this.epoch) return null;
    if (this.recorded && this.recorded.size < MAX_PATHS) this.recorded.add(path);
    const answer = this.answers.get(path);
    if (!answer) return null;
    const { owner, epoch, sealed } = this;
    return untilAborted(Promise.race([answer, sealed.promise]), signal).then((item) => {
      // A write, hint or reconnect while waiting, or a newer login or account, ends this answer.
      const now = this.current();
      if (!item || item.status !== 200 || this.sealed !== sealed || !now || now.owner !== owner || now.epoch !== epoch) {
        return null;
      }
      return new Response(JSON.stringify(item.body), {
        status: 200, headers: { ...item.headers, 'content-type': 'application/json' },
      });
    });
  }
}

function currentLease(): { owner: string | null; epoch: string } | null {
  try {
    const lease = documentCoordination().capture(false);
    return { owner: lease.owner, epoch: lease.epoch };
  } catch {
    return null;
  }
}

export const startupReads = new StartupReads(currentLease, () => apiUrl(''));

let installed = false;

/** Route the app's GETs through startup reads. Embedded viewers never call this. */
export function installStartupReads(): void {
  if (installed) return;
  installed = true;
  installGetAnswerer((url, method, signal) => startupReads.answer(url, method, signal));
  metadataReadFlights.onChange(() => startupReads.seal());
}
