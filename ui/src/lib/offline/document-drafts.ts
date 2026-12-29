import { documentCoordination, type DocumentCoordination, type DocumentLease } from '$lib/document-coordination';
import { isEmptySubmissionInput, normalizeSubmissionInput, sameSubmissionInput, type SubmissionInput } from '$lib/chat-v2/submission-input';
import { snapshotPersistedMetadata } from '$lib/chat-v2/persisted-metadata';

export interface CompositeInput extends SubmissionInput { input_revision: string }
export interface CompositeDraft extends CompositeInput {
  version: 3; revision: string; consumed: boolean;
  /** The window that wrote this revision; absent in drafts saved before windows were recorded. */
  writer?: string;
  /** On a consumed draft: the input that follows the sent one (attachments the send left out),
   * written in the same revision so no reload can lose it. */
  next?: CompositeInput;
}
export interface CompositeSubmission extends CompositeDraft { key: string }
export function compositeDraftKey(key: string): string {
  return key.replace(/^cognis:chat-v2-draft:/, 'cognis-chat-draft:');
}

/** This window (document) as a composite draft writer. It stays the same across resumes and remounts. */
export const windowDraftWriter = crypto.randomUUID();

interface Draft { revision: string; value: string }
export interface SubmissionDraft { readonly key: string; readonly revision: string; readonly value: string }

/**
 * One instance per composer. v2 keys never read/overwrite unknown-owner legacy
 * strings. Every write is compare-and-swap under the cross-document lock.
 */
export class DocumentDrafts {
  private lease?: DocumentLease;
  private observed = new Map<string, string | null>();
  private pending = new Map<string, string | null>();
  private queue: Promise<void> = Promise.resolve();
  private compositeObserved = new Map<string, string | null>();
  /** Other windows' revisions this instance has read: storage returning to one is not news. */
  private compositeSeen = new Map<string, Set<string>>();

  private compositeContext(key: string) { return this.context(`composer-v3:${compositeDraftKey(key)}`); }
  private compositeRecord(key: string): CompositeDraft | null {
    const raw = this.storage().getItem(key);
    if (!raw) return null;
    const value = JSON.parse(raw) as CompositeDraft;
    if (value.version !== 3 || typeof value.revision !== 'string'
      || typeof value.input_revision !== 'string' || typeof value.text !== 'string'
      || !Array.isArray(value.attachments) || typeof value.consumed !== 'boolean'
      || (value.next !== undefined && (typeof value.next?.input_revision !== 'string'
        || typeof value.next.text !== 'string' || !Array.isArray(value.next.attachments)))) {
      throw new Error('Invalid composite draft');
    }
    return value;
  }
  readComposite(key: string): CompositeDraft | null {
    const context = this.compositeContext(key), record = this.compositeRecord(context.key);
    this.compositeObserved.set(context.key, record?.revision ?? null);
    if (record && record.writer !== this.writer) {
      const seen = this.compositeSeen.get(context.key) ?? new Set<string>();
      this.compositeSeen.set(context.key, seen.add(record.revision));
    }
    return record;
  }
  /** The stored draft, without taking it as seen. */
  storedComposite(key: string): CompositeDraft | null {
    return this.compositeRecord(this.compositeContext(key).key);
  }
  /**
   * `replacing` is a stored revision the user chose to replace with this input; another window's
   * input in it is retained. A save whose input `isCurrent` no longer returns writes nothing.
   */
  writeComposite(key: string, input: CompositeInput,
    options: { replacing?: string | null; isCurrent?: () => boolean } = {}): Promise<CompositeDraft | null> {
    return this.saveComposite(key, input, false, options);
  }
  private saveComposite(key: string, input: CompositeInput, pin: boolean,
    { replacing, isCurrent }: { replacing?: string | null; isCurrent?: () => boolean } = {},
  ): Promise<CompositeDraft | null> {
    const context = this.compositeContext(key);
    const captured = snapshotPersistedMetadata({ input_revision: input.input_revision, ...normalizeSubmissionInput(input) });
    if (!this.compositeObserved.has(context.key)) this.readComposite(key);
    const expectedRevision = this.compositeObserved.get(context.key);
    const operation = this.queue.then(() => context.owner.run(`draft:${context.key}`, context.lease, async () => {
      if (isCurrent && !isCurrent()) return null;
      const record = this.compositeRecord(context.key);
      if (record?.consumed && record.input_revision === captured.input_revision) return null;
      const observed = this.compositeObserved.get(context.key);
      const replaces = replacing !== undefined && (record?.revision ?? null) === replacing;
      // Only another window's draft this one has not seen conflicts. This window's own older
      // revision, one it saw before, or none at all (drafts are never removed) means storage lost
      // writes: a suspended iOS app's storage process can come back with localStorage as last
      // flushed. The input in memory is newer.
      const staleObservation = !replaces && record !== null && record.revision !== observed
        && record.writer !== this.writer && !this.compositeSeen.get(context.key)?.has(record.revision);
      // Empty initialization from another document has no input to protect.
      // Keep local queued clears and all consumed tombstones behind the CAS.
      const replacesEmpty = staleObservation && !record.consumed
        && isEmptySubmissionInput(record) && !isEmptySubmissionInput(captured);
      if ((staleObservation && !replacesEmpty)
        || (pin && record?.input_revision !== captured.input_revision
          && observed !== expectedRevision && !replacesEmpty)) {
        this.storage().setItem(`${context.key}:retained:${captured.input_revision}`, JSON.stringify(captured));
        return null;
      }
      if (record?.input_revision === captured.input_revision) {
        if (!sameSubmissionInput(record, captured)) throw new Error('Composite input revision mismatch');
        return record;
      }
      if (replaces && record && record.writer !== this.writer && !record.consumed && !isEmptySubmissionInput(record)) {
        this.storage().setItem(`${context.key}:retained:${record.input_revision}`, JSON.stringify(record));
      }
      const next: CompositeDraft = {
        ...captured, version: 3, revision: crypto.randomUUID(), consumed: false, writer: this.writer,
      };
      this.storage().setItem(context.key, JSON.stringify(next));
      this.compositeObserved.set(context.key, next.revision);
      return next;
    }));
    this.queue = operation.then(() => undefined, () => undefined);
    return operation;
  }
  async persistComposite(key: string, input: CompositeInput): Promise<CompositeSubmission | null> {
    // Pinning is not a new edit. A prior queued save of a different intent
    // must not be overwritten merely because it updated our observed CAS token.
    const record = await this.saveComposite(key, input, true);
    return record ? { ...record, key } : null;
  }
  /** Tombstone the submitted input; `next` becomes the draft's input in the same write. */
  async consumeComposite(submitted: CompositeSubmission, isCurrent: () => boolean,
    next: CompositeInput | null = null): Promise<boolean> {
    const context = this.compositeContext(submitted.key);
    const following = next && snapshotPersistedMetadata({ input_revision: next.input_revision, ...normalizeSubmissionInput(next) });
    // Linearize with saves, rather than invalidating them before they drain.
    // A newer preceding save wins the CAS; a later same-intent save sees the
    // tombstone and cannot resurrect consumed input.
    const operation = this.queue.then(() => context.owner.run(`draft:${context.key}`, context.lease, async () => {
      const record = this.compositeRecord(context.key);
      if (!isCurrent() || record?.revision !== submitted.revision
        || record.input_revision !== submitted.input_revision || !sameSubmissionInput(record, submitted)) return false;
      const tombstone: CompositeDraft = {
        ...record, consumed: true, revision: crypto.randomUUID(), writer: this.writer, ...(following ? { next: following } : {}),
      };
      this.storage().setItem(context.key, JSON.stringify(tombstone));
      this.compositeObserved.set(context.key, tombstone.revision);
      return true;
    }));
    this.queue = operation.then(() => undefined, () => undefined);
    return operation;
  }

  /** `writer` is the window this instance saves composite drafts as; by default one of its own. */
  constructor(private readonly owner: () => DocumentCoordination = documentCoordination,
    private readonly storage: () => Storage = () => localStorage,
    private readonly writer: string = crypto.randomUUID()) {}

  private context(key: string) {
    const owner = this.owner();
    // Observed revisions stay valid for the same account, server and login after storage was lost.
    this.lease = this.lease ? owner.renew(this.lease) : owner.capture();
    this.lease.assertCurrent();
    return { owner, lease: this.lease, key: owner.storageName(key, this.lease) };
  }
  private record(key: string): Draft | null {
    const raw = this.storage().getItem(key);
    if (!raw) return null;
    const value = JSON.parse(raw) as Draft;
    if (typeof value.revision !== 'string' || typeof value.value !== 'string') throw new Error('Invalid draft');
    return value;
  }
  read(key: string): string | null {
    const context = this.context(key);
    if (this.pending.has(context.key)) return this.pending.get(context.key)!;
    const record = this.record(context.key);
    this.observed.set(context.key, record?.revision ?? null);
    return record?.value || null;
  }
  write(key: string, value: string | null): Promise<void> {
    const context = this.context(key);
    if (!this.observed.has(context.key)) this.read(key);
    this.pending.set(context.key, value);
    const operation = this.queue.then(() => context.owner.run(`draft:${context.key}`, context.lease, async () => {
      const record = this.record(context.key);
      if ((record?.revision ?? null) !== this.observed.get(context.key)) {
        // Preserve stale nonempty edits without overwriting the newer draft.
        // Conflict data stays scoped and unavailable to automatic restore.
        if (value) this.storage().setItem(`${context.key}:retained:${crypto.randomUUID()}`, value);
        return;
      }
      // Tombstones prevent ABA (another document clears/rewrites this draft).
      const next = { revision: crypto.randomUUID(), value: value ?? '' };
      this.storage().setItem(context.key, JSON.stringify(next));
      this.observed.set(context.key, next.revision);
    }));
    this.queue = operation.catch(() => undefined);
    void operation.finally(() => {
      if (this.pending.get(context.key) === value) this.pending.delete(context.key);
    }).catch(() => undefined);
    return operation;
  }
  /** Cleanup compares exact submitted text; never clears input typed meanwhile. */
  async removeIfValue(key: string, expected: string): Promise<void> {
    const context = this.context(key);
    await this.queue;
    await context.owner.run(`draft:${context.key}`, context.lease, async () => {
      const record = this.record(context.key);
      if (record?.value !== expected || record.revision !== this.observed.get(context.key)) return;
      const next = { revision: crypto.randomUUID(), value: '' };
      this.storage().setItem(context.key, JSON.stringify(next));
      this.observed.set(context.key, next.revision);
    });
  }
  settled(): Promise<void> { return this.queue; }

  /** Pin the submitted revision, not the mutable observation used by autosave. */
  persistSubmission(key: string, value: string): Promise<SubmissionDraft | null> {
    const context = this.context(key);
    if (!this.observed.has(context.key)) this.read(key);
    const operation = this.queue.then(() => {
      // Preceding local autosaves own their new revisions. Snapshot only after
      // they settle, but before waiting on the cross-document lock.
      const expected = this.observed.get(context.key);
      return context.owner.run(`draft:${context.key}`, context.lease, async () => {
      const record = this.record(context.key);
      if ((record?.revision ?? null) !== expected) {
        if (value) this.storage().setItem(`${context.key}:retained:${crypto.randomUUID()}`, value);
        return null;
      }
      const next = { revision: crypto.randomUUID(), value };
      this.storage().setItem(context.key, JSON.stringify(next));
      this.observed.set(context.key, next.revision);
      return Object.freeze({ key, ...next });
      });
    });
    this.queue = operation.then(() => undefined, () => undefined);
    return operation;
  }

  async consumeSubmission(submitted: SubmissionDraft, isCurrent: () => boolean): Promise<boolean> {
    const context = this.context(submitted.key);
    await this.queue;
    return context.owner.run(`draft:${context.key}`, context.lease, async () => {
      const record = this.record(context.key);
      if (!isCurrent() || record?.revision !== submitted.revision || record.value !== submitted.value) return false;
      const next = { revision: crypto.randomUUID(), value: '' };
      this.storage().setItem(context.key, JSON.stringify(next));
      this.observed.set(context.key, next.revision);
      return true;
    });
  }
}
