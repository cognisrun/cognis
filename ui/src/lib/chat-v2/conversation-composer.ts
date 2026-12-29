import {
  CoordinationUnavailableError, documentCoordination, StaleDocumentError, type DocumentLease,
} from '$lib/document-coordination';
import { DocumentDrafts, windowDraftWriter, type CompositeInput } from '$lib/offline/document-drafts';
import { emptyComposerInput, hydrateComposer, type ComposerHydration } from './composer-hydration';
import { isEmptySubmissionInput, sameSubmissionInput } from './submission-input';
import { snapshotPersistedMetadata } from './persisted-metadata';

/** Views get the input and whether another window changed its draft meanwhile. */
export type ComposerListener = (input: CompositeInput, conflict: boolean) => void;

interface Channel {
  hydration: ComposerHydration;
  dirty: boolean;
  /** A save or send of this input lost to another window's newer draft; the user picks one. */
  conflict: boolean;
  /** The stored revision the user was shown in the conflict, which keeping this input replaces. */
  replacing: string | null;
  listeners: Set<ComposerListener>;
}

/** One live input per conversation in this document. Persistence still uses
 * the existing cross-document CAS and outbox submission reservation.
 *
 * Its identity is the account, server and login epoch of its lease, not the lease
 * object. Lost storage ends every lease without proving a change: the input stays in
 * memory, unsaved, and the composer rebinds once the same identity is verified again.
 * A changed account or server retires it; views' later writes are then dropped quietly.
 *
 * It saves as this window, so only another window's newer draft is a conflict: the user keeps
 * this input or takes the other in one step, and an edit keeps this input. */
export class ConversationComposer {
  readonly drafts = new DocumentDrafts(documentCoordination, () => localStorage, windowDraftWriter);
  private channels = new Map<string, Channel>();
  private latestSave?: Promise<void>;
  private droppedUnsaved = false;
  private retired = false;
  private readonly stopStorage: () => void;
  private readonly stopInvalidation: () => void;
  private readonly stopVerification: () => void;
  constructor(private lease: DocumentLease) {
    const changed = (event: StorageEvent) => {
      const lease = event.storageArea === localStorage ? this.authority() : null;
      if (!lease) return;
      for (const [id, channel] of this.channels) {
        if (event.key !== documentCoordination().storageName(`composer-v3:cognis-chat-draft:${id}`, lease)
          || channel.dirty) continue;
        // Never adopt another document's input over an unpersisted local edit.
        channel.hydration = hydrateComposer(this.drafts, id);
        this.notify(channel);
      }
    };
    window.addEventListener('storage', changed);
    this.stopStorage = () => window.removeEventListener('storage', changed);
    this.stopInvalidation = documentCoordination().onInvalidated((reason) => {
      if (reason === 'changed') this.retire();
    });
    // Input kept while storage was lost is saved as soon as the account is verified again.
    this.stopVerification = documentCoordination().onVerified(() => {
      if (this.lease.signal.aborted && this.authority()) this.saveDirty();
    });
  }
  /** Rebinds to a lease of the same account, server and login. Any other verified identity retires it. */
  adopt(lease: DocumentLease): boolean {
    if (this.retired) return false;
    if (lease.owner !== this.lease.owner || lease.epoch !== this.lease.epoch) {
      this.retire();
      return false;
    }
    if (this.lease.signal.aborted) this.lease = lease;
    return true;
  }
  get active(): boolean {
    return !this.retired;
  }
  /** The current lease, rebound if its identity was verified again; null while unverified or retired. */
  private authority(): DocumentLease | null {
    if (this.retired) return null;
    try {
      this.lease = documentCoordination().renew(this.lease);
      this.lease.assertCurrent();
      return this.lease;
    } catch (error) {
      if (error instanceof StaleDocumentError || error instanceof CoordinationUnavailableError) return null;
      throw error;
    }
  }
  private retire(): void {
    if (this.retired) return;
    this.retired = true;
    // Retirement drops this document's inputs; only one not yet persisted is lost.
    this.droppedUnsaved = [...this.channels.values()].some(channel => channel.dirty);
    this.stopStorage();
    this.stopInvalidation();
    this.stopVerification();
    this.channels.clear();
  }
  private channel(id: string): Channel {
    // Input already on screen stays editable while the account is verified again.
    const existing = this.channels.get(id);
    if (existing) return existing;
    if (!this.authority()) throw new StaleDocumentError();
    const channel: Channel = {
      hydration: hydrateComposer(this.drafts, id), dirty: false, conflict: false, replacing: null, listeners: new Set(),
    };
    this.channels.set(id, channel);
    return channel;
  }
  /** Opening an input needs current authority, also for one held in memory: views that open a
   * conversation go on to capture leases of their own. */
  hydrate(id: string): ComposerHydration {
    if (!this.authority()) throw new StaleDocumentError();
    return snapshotPersistedMetadata(this.channel(id).hydration);
  }
  subscribe(id: string, listener: ComposerListener): () => void {
    // Retirement already cleared these channels. A late view effect must not
    // reattach an observer or throw while the existing recovery UI is mounting.
    if (this.retired) return () => {};
    // A failed hydration must remain fail-closed in its view, not retry from a
    // subscription effect and bypass the recovery UI's error boundary.
    const channel = this.channels.get(id);
    if (!channel) return () => {};
    channel.listeners.add(listener);
    listener(snapshotPersistedMetadata(channel.hydration.input), channel.conflict);
    return () => { channel.listeners.delete(listener); };
  }
  private notify(channel: Channel): void {
    for (const listener of channel.listeners) {
      listener(snapshotPersistedMetadata(channel.hydration.input), channel.conflict);
    }
  }
  /** Views write from their effects: a retired or unverified composer drops a write it cannot hold. */
  private writable(id: string): boolean {
    return this.channels.has(id) || this.authority() !== null;
  }
  update(id: string, input: CompositeInput): void {
    if (!this.writable(id)) return;
    const channel = this.channel(id);
    const previous = channel.hydration.input;
    // Hydration, mounting and upload progress do not mint a new user intent.
    if (isEmptySubmissionInput(previous) && isEmptySubmissionInput(input)) return;
    if (previous.input_revision === input.input_revision && sameSubmissionInput(previous, input)) return;
    channel.hydration = { input: snapshotPersistedMetadata(input), legacy: [] };
    channel.dirty = true;
    this.notify(channel);
    // Editing after a conflict keeps this window's input over the draft it was shown.
    void this.save(id, channel, channel.conflict ? channel.replacing : undefined);
  }
  /** The user keeps this window's input over the other window's draft it was shown. */
  keepLocal(id: string): void {
    const channel = this.channels.get(id);
    if (!channel?.conflict || !this.authority()) return;
    channel.conflict = false;
    this.notify(channel);
    void this.save(id, channel, channel.replacing);
  }
  /** The user takes the other window's draft. Saves of this input still queued write nothing. */
  useOther(id: string): void {
    const channel = this.channels.get(id);
    if (!channel?.conflict || !this.authority()) return;
    channel.hydration = hydrateComposer(this.drafts, id);
    channel.dirty = false;
    channel.conflict = false;
    this.notify(channel);
  }
  /** A send of the input on screen was refused by the stored draft. */
  conflicted(id: string): void {
    const channel = this.channels.get(id);
    if (channel && this.authority()) this.refused(id, channel, channel.hydration.input);
  }
  /** The stored draft refused `input`: it is that input already sent (a view that went away kept
   * it on screen), or another window's draft the user decides about. */
  private refused(id: string, channel: Channel, input: CompositeInput): void {
    if (channel.hydration.input !== input) return;
    const stored = this.drafts.storedComposite(`cognis-chat-draft:${id}`);
    if (stored?.consumed && stored.input_revision === input.input_revision) {
      this.consumed(id, input.input_revision, stored.next ?? null);
      return;
    }
    channel.replacing = stored?.revision ?? null;
    if (channel.conflict) return;
    channel.conflict = true;
    this.notify(channel);
  }
  private save(id: string, channel: Channel, replacing?: string | null): Promise<void> {
    const input = channel.hydration.input;
    return this.latestSave = (async () => {
      // Unverified input stays dirty in memory until its account is verified again.
      const lease = this.authority();
      if (!lease) return;
      const saved = await this.drafts.writeComposite(`cognis-chat-draft:${id}`, input,
        { replacing, isCurrent: () => channel.hydration.input === input });
      lease.assertCurrent();
      if (!saved) { this.refused(id, channel, input); return; }
      if (channel.hydration.input !== input) return;
      channel.dirty = false;
      if (!channel.conflict) return;
      channel.conflict = false;
      this.notify(channel);
    })().catch(() => { /* Keep dirty input in memory so recovery can retry. */ });
  }
  private saveDirty(): void {
    for (const [id, channel] of this.channels) {
      if (channel.dirty) void this.save(id, channel);
    }
  }
  private async drain(): Promise<void> {
    let save: Promise<void> | undefined;
    do {
      save = this.latestSave;
      await save;
    } while (save !== this.latestSave);
  }
  async flush(): Promise<boolean> {
    await this.drain();
    if (this.retired) return !this.droppedUnsaved;
    this.saveDirty();
    await this.drain();
    if (this.retired) return !this.droppedUnsaved;
    return [...this.channels.values()].every(channel => !channel.dirty);
  }
  /** Whether `input` is still this conversation's input, whichever view shows it now. */
  holds(id: string, input: CompositeInput): boolean {
    const current = this.channels.get(id)?.hydration.input;
    return current?.input_revision === input.input_revision && sameSubmissionInput(current, input);
  }
  /** The input `revision` was sent and its draft consumed. `next` is the input the consumed draft
   * stored after it (attachments the send left out), whether or not a view still shows this chat. */
  consumed(id: string, revision: string, next: CompositeInput | null = null): void {
    if (!this.writable(id)) return;
    const channel = this.channel(id);
    if (channel.hydration.input.input_revision !== revision) return;
    channel.hydration = { input: next ? snapshotPersistedMetadata(next) : emptyComposerInput(), legacy: [] };
    channel.dirty = false;
    channel.conflict = false;
    this.notify(channel);
  }
}

let current: ConversationComposer | undefined;
export function conversationComposer(): ConversationComposer {
  let lease: DocumentLease;
  try {
    lease = documentCoordination().capture();
  } catch (error) {
    // While the account is verified again, views keep the live composer; it holds their input unsaved.
    if (error instanceof StaleDocumentError && current?.active) return current;
    throw error;
  }
  if (!current?.adopt(lease)) {
    current = new ConversationComposer(lease);
    (window as Window & { __cognisFlushComposerDrafts?: () => Promise<boolean> })
      .__cognisFlushComposerDrafts = () => current!.flush();
  }
  return current;
}
