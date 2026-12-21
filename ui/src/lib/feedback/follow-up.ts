import { documentCoordination } from '$lib/document-coordination';
import { feedbackApi } from './api';
import type { LoadFeedbackOutbox } from './context';
import { FeedbackDispatchJournal } from './dispatch-journal';
import { conversationFeedback } from './staging';
import type { FeedbackEntryVersion, ResolvedFeedbackSource, SubmissionReceipt } from './types';

/** Chat destinations alone prove only the viewing chat, not who produced the document. */
export async function followUpProducer(source: ResolvedFeedbackSource, revision: string) {
  const { capabilities: caps, context } = source;
  if (!revision.startsWith('dlv_') || source.source.kind !== 'document'
    || source.source.content_ref !== revision || source.latest_content_ref !== revision
    || source.availability !== 'available'
    || !source.permitted_locator_kinds.includes('whole')
    || !caps.read || !caps.comment || !caps.dispatch || !caps.disclose) return null;
  const { options } = await feedbackApi.destinations({ kind: 'standalone' }, [source.subject_id]);
  const producer = options.find(o => o.available && o.destination?.kind === 'producer_conversation')?.destination;
  if (producer?.kind !== 'producer_conversation'
    || (context.kind === 'chat' && context.conversation_id !== producer.conversation_id)) return null;
  return producer.conversation_id;
}

function prefix(source: ResolvedFeedbackSource) {
  if (source.source.kind !== 'document') throw new Error('Document required.');
  return `rich:${source.lineage_id || source.source.content_ref}:`;
}

type Outcome = SubmissionReceipt | { delivery: 'rejected' };

/** A retry retains even the original anchor token: thread creation hashes the entire request. */
export class FollowUpSend {
  private readonly lease = documentCoordination().capture();
  private readonly threadKey = `rich-follow-up:${crypto.randomUUID()}`;
  private creationKey: string;
  private readonly journal: FeedbackDispatchJournal | null;
  private entry?: FeedbackEntryVersion;
  private dispatch?: () => Promise<SubmissionReceipt>;
  private running?: Promise<Outcome>;
  private expiresAt?: string;
  private finishChat?: (accepted: boolean) => Promise<void>;

  constructor(private source: ResolvedFeedbackSource, private producer: string, readonly comment: string,
    private loadOutbox?: LoadFeedbackOutbox, readonly index = 0) {
    if (source.source.kind !== 'document') throw new Error('Document required.');
    const key = `${prefix(source)}${index}`;
    this.creationKey = `${key}:${crypto.randomUUID()}`;
    this.journal = source.context.kind === 'standalone' ? new FeedbackDispatchJournal([key]) : null;
  }

  /** Reuse the reader's frozen packet. Never create a comment to check a delivery. */
  static async recover(source: ResolvedFeedbackSource, producer: string, comments: string[],
    loadOutbox?: LoadFeedbackOutbox): Promise<FollowUpSend | null> {
    if (source.source.kind !== 'document') return null;
    const lease = documentCoordination().capture();
    const base = prefix(source);
    function restore(key: string) {
      if (!key.startsWith(base) || !/^[0-3]:/.test(key.slice(base.length))) return null;
      const index = Number(key[base.length]);
      lease.assertCurrent();
      const action = new FollowUpSend(source, producer, comments[index] ?? '', loadOutbox, index);
      action.creationKey = key;
      return action;
    }
    if (source.context.kind === 'standalone') {
      // Check all four schema slots, even if a revision removed a suggestion.
      const records = await Promise.all([0, 1, 2, 3].map(i => new FeedbackDispatchJournal([`${base}${i}`]).load()));
      const record = records.find(Boolean);
      if (!record) return null;
      const action = restore(record.creation_key);
      if (!action) return null;
      if (record.receipt?.delivery === 'accepted') {
        await action.journal!.clearAccepted(record.creation_key);
        return null;
      }
      action.expiresAt = record.preflight.expires_at;
      action.dispatch = () => feedbackApi.submit({ creation_key: record.creation_key,
        preflight_id: record.preflight.preflight_id, manifest_hash: record.preflight.manifest_hash,
        replaces_rejected_submission_id: null });
      return action;
    }
    if (!loadOutbox) throw new Error('Chat unavailable.');
    const { createIndexedDbChatV2Outbox, sendOutboxEntry } = await loadOutbox();
    lease.assertCurrent();
    const outbox = createIndexedDbChatV2Outbox();
    for (const row of await outbox.list(producer)) {
      if (row.owner !== lease.owner || !row.feedback || row.followUpResolved || row.admitted || row.status === 'acked') continue;
      const action = restore(row.feedback.creation_key);
      if (!action) continue;
      action.expiresAt = row.followUpExpiresAt;
      action.finishChat = accepted => outbox.update(row.client_txn_id, {
        followUpResolved: true, retryable: false, status: accepted ? 'acked' : 'failed',
      });
      action.dispatch = async () => {
        await sendOutboxEntry(outbox, row);
        lease.assertCurrent();
        return feedbackApi.receipt(action.creationKey);
      };
      return action;
    }
    return null;
  }

  get saved() { return !!this.entry; }
  /** The comment thread the follow-up opened; work it starts is anchored to it. */
  get threadId(): string | null { return this.entry?.thread_id ?? null; }
  get checking() { return !!this.dispatch; }

  send(): Promise<Outcome> {
    return this.running ??= this.run().finally(() => { this.running = undefined; });
  }

  private async run(): Promise<Outcome> {
    const { source, lease, journal, creationKey } = this;
    await lease.validate();
    if (this.dispatch) {
      let receipt: SubmissionReceipt;
      try {
        receipt = await feedbackApi.receipt(creationKey);
      } catch (error) {
        if ((error as { status?: number }).status !== 404) throw error;
        await lease.validate();
        if (this.expiresAt && Date.parse(this.expiresAt) <= Date.now()) return this.failed();
        try {
          return await this.settle(await this.dispatch());
        } catch (failure) {
          if ((failure as { code?: string }).code !== 'preflight_expired') throw failure;
          return this.failed();
        }
      }
      lease.assertCurrent();
      if (receipt.check_delivery_available) receipt = await feedbackApi.check(receipt.submission_id);
      return this.settle(receipt);
    }
    if (journal && await journal.load()) throw new Error('Review the previous feedback delivery in Comments.');
    lease.assertCurrent();
    const { context } = source;
    if (!this.entry) {
      const thread = await feedbackApi.createThread({
        creation_key: this.threadKey, context, audience: 'internal', body: this.comment,
        anchor: { schema_version: 1, source_token: source.source_token,
          content_digest: source.content_digest, locator: { kind: 'whole' } },
      });
      lease.assertCurrent();
      const [entry] = thread.entries;
      if (!entry || entry.version !== 1 || entry.body !== this.comment || entry.delivery.length) {
        throw new Error('Review the changed comment in Comments.');
      }
      this.entry = entry;
    }
    const entry = this.entry;
    if (context.kind === 'chat') {
      if (!this.loadOutbox) throw new Error('Chat unavailable.');
      const { createIndexedDbChatV2Outbox, sendOutboxEntry } = await this.loadOutbox();
      lease.assertCurrent();
      const outbox = createIndexedDbChatV2Outbox();
      const review = await conversationFeedback(this.producer).prepareFollowUp(entry);
      this.expiresAt = review.expires_at;
      lease.assertCurrent();
      const now = new Date().toISOString();
      const row = {
        client_txn_id: crypto.randomUUID(), client_message_id: crypto.randomUUID(),
        conversation_id: this.producer, content: '', attachments: [], status: 'pending' as const,
        feedback: { creation_key: creationKey, preflight_id: review.preflight_id, manifest_hash: review.manifest_hash },
        created_at: now, updated_at: now, followUpExpiresAt: this.expiresAt,
      };
      await outbox.put(row);
      this.finishChat = accepted => outbox.update(row.client_txn_id, {
        followUpResolved: true, retryable: false, status: accepted ? 'acked' : 'failed',
      });
      this.dispatch = async () => {
        await sendOutboxEntry(outbox, row);
        lease.assertCurrent();
        return feedbackApi.receipt(creationKey);
      };
      return this.settle(await this.dispatch());
    }
    const review = await feedbackApi.preflight({
      context, destination: { kind: 'producer_conversation', conversation_id: this.producer },
      selection: [{ entry_version_id: entry.entry_version_id, expected_entry_version: entry.version }],
      reviewed_guest_entry_version_ids: [], overall_message: null, update_mode: 'follow_request',
    });
    await lease.validate();
    this.expiresAt = review.expires_at;
    await journal!.freeze(review, creationKey);
    lease.assertCurrent();
    this.dispatch = () => feedbackApi.submit({ creation_key: creationKey,
      preflight_id: review.preflight_id, manifest_hash: review.manifest_hash, replaces_rejected_submission_id: null });
    return this.settle(await this.dispatch());
  }

  private async failed(): Promise<Outcome> {
    this.lease.assertCurrent();
    await this.journal?.clearFailedFollowUp(this.creationKey);
    await this.finishChat?.(false);
    return { delivery: 'rejected' };
  }

  private async settle(receipt: SubmissionReceipt) {
    this.lease.assertCurrent();
    if (this.journal) {
      await this.journal.record(receipt);
      if (receipt.delivery === 'accepted') await this.journal.clearAccepted(this.creationKey);
    }
    if (receipt.delivery === 'rejected') return this.failed();
    if (receipt.delivery === 'accepted') await this.finishChat?.(true);
    window.dispatchEvent(new Event('feedback-changed'));
    return receipt;
  }
}
