import {
  CoordinationUnavailableError, documentCoordination, StaleDocumentError, type DocumentLease,
} from '$lib/document-coordination';
import { DocumentDrafts, type CompositeInput } from '$lib/offline/document-drafts';
import { emptyComposerInput, hydrateComposer, type ComposerHydration } from './composer-hydration';
import { isEmptySubmissionInput, sameSubmissionInput } from './submission-input';
import { snapshotPersistedMetadata } from './persisted-metadata';

interface Channel {
  hydration: ComposerHydration;
  dirty: boolean;
  listeners: Set<(input: CompositeInput) => void>;
}

/** One live input per conversation in this document. Persistence still uses
 * the existing cross-document CAS and outbox submission reservation.
 *
 * Its identity is the account, server and login epoch of its lease, not the lease
 * object. Lost storage ends every lease without proving a change: the input stays in
 * memory, unsaved, and the composer rebinds once the same identity is verified again.
 * A changed account or server retires it; views' later writes are then dropped quietly. */
export class ConversationComposer {
  readonly drafts = new DocumentDrafts();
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
    const channel: Channel = { hydration: hydrateComposer(this.drafts, id), dirty: false, listeners: new Set() };
    this.channels.set(id, channel);
    return channel;
  }
  /** Opening an input needs current authority, also for one held in memory: views that open a
   * conversation go on to capture leases of their own. */
  hydrate(id: string): ComposerHydration {
    if (!this.authority()) throw new StaleDocumentError();
    return snapshotPersistedMetadata(this.channel(id).hydration);
  }
  subscribe(id: string, listener: (input: CompositeInput) => void): () => void {
    // Retirement already cleared these channels. A late view effect must not
    // reattach an observer or throw while the existing recovery UI is mounting.
    if (this.retired) return () => {};
    // A failed hydration must remain fail-closed in its view, not retry from a
    // subscription effect and bypass the recovery UI's error boundary.
    const channel = this.channels.get(id);
    if (!channel) return () => {};
    channel.listeners.add(listener);
    listener(snapshotPersistedMetadata(channel.hydration.input));
    return () => { channel.listeners.delete(listener); };
  }
  private notify(channel: Channel): void {
    for (const listener of channel.listeners) listener(snapshotPersistedMetadata(channel.hydration.input));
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
    void this.save(id, channel);
  }
  private save(id: string, channel: Channel): Promise<void> {
    const input = channel.hydration.input;
    return this.latestSave = (async () => {
      // Unverified input stays dirty in memory until its account is verified again.
      const lease = this.authority();
      if (!lease) return;
      const saved = await this.drafts.writeComposite(`cognis-chat-draft:${id}`, input);
      lease.assertCurrent();
      if (saved && channel.hydration.input === input) channel.dirty = false;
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
  consumed(id: string, revision: string): void {
    if (!this.writable(id)) return;
    const channel = this.channel(id);
    if (channel.hydration.input.input_revision !== revision) return;
    channel.hydration = { input: emptyComposerInput(), legacy: [] };
    channel.dirty = false;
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
